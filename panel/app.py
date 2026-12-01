#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""llama.cpp 控制台 —— 本地 Web 面板（仅用 Python 标准库）。

功能:
  * 查看 llama-server 运行状态 / 已加载模型 / 显存占用
  * 在 4 个本地模型之间切换（写入 [models] active 后重启）
  * 调节 -ngl / -c / 线程 / 并发 / KV cache 类型 / flash-attn / mmproj
  * 一键重启、停止、跑一次对话测速（tok/s），日志实时查看

用法:
    python app.py                # http://127.0.0.1:8090
    python app.py --port 8095

环境变量:
    LLAMA_CPP_ROOT    默认取 panel/app.py 的上两级目录（安装根目录）
    LLAMA_PANEL_CONF  覆盖 ini 路径（测试用）
"""

from __future__ import annotations

import argparse
import ctypes
import base64
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import tools as local_tools

# --------------------------------------------------------------------------
# 路径与常量
# --------------------------------------------------------------------------
ROOT = Path(os.environ.get("LLAMA_CPP_ROOT", str(Path(__file__).resolve().parent.parent)))
CONF = Path(os.environ.get("LLAMA_PANEL_CONF", str(ROOT / "scripts" / "llama.conf.ini")))
SCRIPTS = ROOT / "scripts"
LOGS = ROOT / "logs"
PID_FILE = LOGS / "llama-server.pid"
IS_WIN = os.name == "nt"
LAUNCHER = SCRIPTS / ("start-llama.ps1" if IS_WIN else "start-llama.sh")
PANEL_DIR = Path(__file__).resolve().parent
UI_FILE = PANEL_DIR / "ui.html"
BACKUP_DIR = PANEL_DIR / "backups"

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
JOB_TIMEOUT = 300          # start-llama.ps1 自身最多等 240s 就绪
MAX_BODY = 1 << 20                 # 普通接口 1 MB
MAX_BODY_SESSIONS = 64 << 20       # 会话接口单独放宽（图片以 data URL 存在消息里）
BIND_HOST = "127.0.0.1"            # main() 里按 --host 覆盖

# --------------------------------------------------------------------------
# 与会话 / 目录浏览（供 web/chat.html 使用）
# --------------------------------------------------------------------------
DATA_DIR = Path(os.environ.get("LLAMA_PANEL_DATA", str(PANEL_DIR / "data")))
SESS_FILE = DATA_DIR / "chat-sessions.json"
FS_LIMIT = 400
APP_EXE = ROOT / "chat-app" / "llama-chat.exe"
SKIN_DIR = ROOT / "web" / "skins"
VENDOR_DIR = ROOT / "web" / "vendor"
VENDOR_MIME = {
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".woff2": "font/woff2",
    ".woff": "font/woff",
    ".ttf": "font/ttf",
    ".svg": "image/svg+xml",
    ".map": "application/json",
}
SKIN_MIME = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
             ".webp": "image/webp", ".svg": "image/svg+xml", ".json": "application/json",
             ".css": "text/css"}
SAMPLING_KEYS = (
    "temp", "top_p", "top_k", "min_p",
    "presence_penalty", "frequency_penalty",
    "repeat_penalty", "repeat_last_n", "dry_multiplier",
)
TOOL_LEVELS = ("off", "read", "write", "full")

def load_sessions():
    try:
        return json.loads(SESS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None

SESS_BACKUP_DIR = DATA_DIR / "backups"
BACKUP_KEEP = 30


def backup_sessions() -> None:
    """每次写盘前留一份快照，最多保留 BACKUP_KEEP 份。"""
    if not SESS_FILE.exists():
        return
    try:
        SESS_BACKUP_DIR.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        target = SESS_BACKUP_DIR / f"chat-sessions-{stamp}.json"
        if not target.exists():
            shutil.copy2(SESS_FILE, target)
        files = sorted(SESS_BACKUP_DIR.glob("chat-sessions-*.json"))
        for old in files[:-BACKUP_KEEP]:
            old.unlink(missing_ok=True)
    except Exception as exc:  # noqa: BLE001
        log(f"备份会话失败：{exc}")


_SESS_LOCK = threading.Lock()


def save_sessions(payload) -> int:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    body = json.dumps(payload, ensure_ascii=False, indent=1)
    with _SESS_LOCK:                      # 多标签页并发保存会互相截断临时文件
        backup_sessions()
        tmp = SESS_FILE.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_text(body, encoding="utf-8")
        os.replace(tmp, SESS_FILE)
    return SESS_FILE.stat().st_size

def vendor_file(rel: str) -> Path:
    """静态第三方资源（KaTeX 等）只允许落在 web/vendor 下。"""
    base = VENDOR_DIR.resolve()
    target = (base / rel.replace("/", os.sep)).resolve()
    try:
        target.relative_to(base)
    except ValueError:
        raise PermissionError("静态资源路径越界") from None
    return target


def skin_file(rel: str) -> Path:
    """皮肤资源只允许落在 web/skins 下。"""
    base = SKIN_DIR.resolve()
    target = (base / rel.replace("/", os.sep)).resolve()
    try:
        target.relative_to(base)
    except ValueError:
        raise PermissionError("皮肤路径越界") from None
    return target


ATTACH_MAX = 12 * 1024 * 1024   # 12 MB
CAPTURE_MIME = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
                ".webp": "image/webp", ".gif": "image/gif", ".bmp": "image/bmp"}


def fs_attach(path_value: str) -> dict:
    """把磁盘上的图片读成 data URL。

    浏览器出于安全不允许 JS 读 file://，而独立窗口里用户常直接粘贴一个本地路径，
    所以由面板代读（只允许图片，且限制在家目录/工作区内）。
    """
    raw = str(path_value or "").strip()
    if raw.startswith("file://"):
        raw = raw[len("file://"):]
    raw = urllib.parse.unquote(raw)
    p = Path(raw).expanduser()
    if not p.is_absolute():
        raise ValueError("必须是绝对路径")
    if not p.is_file():
        raise FileNotFoundError(f"文件不存在: {p}")
    if p.stat().st_size > ATTACH_MAX:
        raise ValueError(f"图片太大（上限 {ATTACH_MAX // (1024 * 1024)} MB）")
    mime = CAPTURE_MIME.get(p.suffix.lower(), "")
    if not mime:
        raise ValueError("不是支持的图片格式（png/jpg/webp/gif/bmp）")
    allowed = [Path.home().resolve()]
    try:
        ws = tools_state().get("workspace")
        if ws:
            allowed.append(Path(ws).resolve())
    except Exception:  # noqa: BLE001
        pass
    rp = p.resolve()
    def _within(p: Path, root: Path) -> bool:
        try:
            p.relative_to(root)
            return True
        except ValueError:
            return False

    if not any(_within(rp, a) for a in allowed):
        raise PermissionError(f"只允许读取家目录或工作区内的图片: {rp}")
    data = base64.b64encode(rp.read_bytes()).decode("ascii")
    return {"name": rp.name, "mime": mime, "size": rp.stat().st_size,
            "url": f"data:{mime};base64,{data}"}


def fs_list(path_value: str) -> dict:
    """只读列目录：工作区选路径、把目录清单塞进上下文都走这里。"""
    if not path_value:
        roots = []
        if IS_WIN:
            try:
                roots = [d + "\\" for d in os.listdrives()]
            except AttributeError:
                roots = [f"{c}:\\" for c in "CDEFGH" if os.path.exists(f"{c}:\\")]
        else:
            roots = ["/"]
            try:
                for line in Path("/proc/mounts").read_text().splitlines():
                    parts = line.split()
                    if len(parts) < 3:
                        continue
                    mp = parts[1]
                    if parts[2] in ("ext4", "btrfs", "xfs", "ntfs3", "vfat", "zfs", "fuseblk") \
                       and mp not in roots and not mp.startswith(("/proc", "/sys", "/dev", "/run")):
                        roots.append(mp)
            except Exception:
                pass
            home = str(Path.home())
            if home not in roots:
                roots.append(home)
        return {"path": "", "parent": "", "roots": roots, "entries": []}

    raw = str(path_value or "").strip()
    p = Path(raw).expanduser() if raw else Path.home()
    if not p.is_absolute():
        raise ValueError("必须是绝对路径")
    fell_back = False
    if not p.exists() or not p.is_dir():
        # 常见情况：配置里还留着 Windows 路径（D:\...）或已被删除
        # 与其报错，不如回到 home，让用户自己点进去选
        fell_back = True
        p = Path.home()

    entries = []
    try:
        with os.scandir(p) as it:
            for i, e in enumerate(it):
                if i >= FS_LIMIT:
                    break
                try:
                    is_dir = e.is_dir()
                except OSError:
                    is_dir = False
                try:
                    size = 0 if is_dir else e.stat().st_size
                except OSError:
                    size = 0
                entries.append({"name": e.name, "dir": is_dir, "size": size})
    except PermissionError as exc:
        raise PermissionError(f"没有权限读取: {p}") from exc

    entries.sort(key=lambda x: (not x["dir"], x["name"].lower()))
    parent = str(p.parent) if p.parent != p else ""
    return {
        "path": str(p),
        "parent": parent,
        "roots": [],
        "entries": entries,
        # 请求的路径不可用时回落到 home，前端可以据此提示用户
        "fell_back": fell_back,
        "requested": raw,
    }

# 只有一个固定槽位：base。它同时是「兜底」（active 无效时回退到它），
# 其余模型全部由用户用「新建模型卡」创建（配置文件里表现为额外的 [model] 键）。
ROLES = [
    ("base", "Qwen3.5 9B", "-Base"),
]
ROLE_FILE_KEY = {
    "base": "model",
}
ROLE_ALIAS_KEY = {
    "base": "alias",
}
ROLE_KEY_RE = re.compile(r"^[a-z0-9_]{2,32}$")
# 这些是全局段名，不能被自建卡占用（否则新建/删除会写坏或整段删掉全局配置）
RESERVED_SECTIONS = {
    "server", "models", "model", "gpu", "vision", "sampling", "chat",
    "web", "tools", "extra", "global", "mmproj",
}


def _norm_name(t: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(t or "").lower())


def family_of(name: str) -> str:
    """展示用家族（决定皮肤/图标）：文件名同时含两家时优先 deepseek，
    保持 DeepSeek-R1-* 这类蒸馏模型仍用 deepseek 皮肤。"""
    low = str(name or "").lower()
    if "deepseek" in low:
        return "deepseek"
    if "qwen" in low:
        return "qwen"
    return "other"


def base_family_of(name: str) -> str:
    """底模家族：蒸馏模型形如 DeepSeek-V4-Pro-Qwen3.5-9B-…，
    底模是更靠后出现的那个名字（这里应为 qwen）。仅作技术信息展示。"""
    low = str(name or "").lower()
    pq, pd = low.find("qwen"), low.find("deepseek")
    if pq >= 0 and (pd < 0 or pq > pd):
        return "qwen"
    if pd >= 0:
        return "deepseek"
    return "other"


QUANT_RE = re.compile(r"[._\-]?(I?Q\d[\w]*|F16|F32|BF16|F8|MXFP4)$", re.I)


def strip_quant(stem: str) -> str:
    return QUANT_RE.sub("", str(stem or ""))


def model_base_name(filename: str) -> str:
    """从文件名里去掉量化段，得到「模型名+版本」：
    Qwen3.5-9B-Q4_K_M.gguf -> Qwen3.5-9B
    DeepSeek-V4-Pro-Qwen3.5-9B-UNCENSORED-heretic.Q4_K_M.gguf
        -> DeepSeek-V4-Pro-Qwen3.5-9B-UNCENSORED-heretic
    """
    return strip_quant(Path(str(filename or "")).stem)


def mmproj_matches(model_file: str, mmproj_file: str) -> bool:
    """视觉投影是否「就是」这个模型的投影。

    判定用名字+版本相等，或只差一个很短的尾巴（如 -UD / -INSTRUCT）。
    不能用「互相包含」：Qwen3.5-9B 的投影会被
    DeepSeek-V4-Pro-Qwen3.5-9B-...mmproj 误判为匹配（那其实是微调版的投影）。
    """
    base = _norm_name(model_base_name(model_file))
    if not base:
        return False
    mm_stem = re.sub(r"mmproj|projector", "", Path(str(mmproj_file or "")).stem, flags=re.I)
    mm = _norm_name(strip_quant(mm_stem))
    if not mm:
        return False
    if base == mm:
        return True
    if mm.startswith(base):                      # 投影名多带了后缀
        return True
    if base.startswith(mm) and len(base) - len(mm) <= 6:   # 模型名多带了 -UD 之类
        return True
    return False


def conf_delete(section_keys: dict, drop_sections=()) -> None:
    """删掉配置里的若干键 / 整段。"""
    raw = CONF.read_bytes()
    bom = raw.startswith(b"\xef\xbb\xbf")
    text = raw.decode("utf-8-sig")
    newline = "\r\n" if "\r\n" in text else "\n"
    drops = {str(x).strip().lower() for x in (drop_sections or ())}
    targets = {str(k).strip().lower(): {str(x).strip().lower() for x in v}
               for k, v in (section_keys or {}).items()}
    out, cur = [], "global"
    for line in text.splitlines():
        h = HEADER_RE.match(line)
        if h:
            cur = h.group(1).strip().lower()
            if cur in drops:
                continue          # 整段删除：段头也一起删掉，别留空段
            out.append(line)
            continue
        if cur in drops:
            continue
        m = KV_RE.match(line)
        if m and cur in targets and m.group(2).strip().lower() in targets[cur]:
            continue
        out.append(line)
    body = newline.join(out)
    if not body.endswith(newline):
        body += newline
    CONF.write_bytes((b"\xef\xbb\xbf" if bom else b"") + body.encode("utf-8"))


def all_roles(values: dict) -> dict:
    """全部模型槽位：内置三个 + 配置里额外的 [model] 键（用户自建的模型卡）。

    返回 {role: {label, switch, file_key, alias_key, builtin}}
    """
    roles = {}
    for r, label, sw in ROLES:
        roles[r] = {"label": label, "switch": sw, "file_key": ROLE_FILE_KEY[r],
                    "alias_key": ROLE_ALIAS_KEY[r], "builtin": True}
    model_sec = values.get("model") or {}
    # [model] 段里既有 base 的 model=...，也有 qwen36/deepseek/自建卡的条目，
    # 所以要把「内置键名」和「内置值名」都排除，否则会多出一个叫 model 的假槽位
    builtin_keys = set(ROLE_FILE_KEY) | set(ROLE_FILE_KEY.values())
    for key, rel in model_sec.items():
        k = str(key).strip().lower()
        if not rel or k in builtin_keys or k in RESERVED_SECTIONS or k in roles:
            continue
        if not ROLE_KEY_RE.match(k):
            continue
        alias = cfg_get(values, "server", "alias_" + k, "") or ""
        stem = Path(str(rel).replace("\\", "/").split("/")[-1]).stem
        nice = strip_quant(stem) or k
        # alias 通常是模型 id（全小写带横线），不是给人看的名字；
        # 只有用户手动改过（含空格/大写）才当作显示名
        label = alias if (alias and ((" " in alias) or alias != alias.lower())) else nice
        roles[k] = {"label": label, "switch": k, "file_key": k,
                    "alias_key": "alias_" + k, "builtin": False}
    return roles


CACHE_TYPES = {"f16", "bf16", "q8_0", "q5_1", "q5_0", "q4_1", "q4_0", "iq4_nl"}

_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

# --------------------------------------------------------------------------
# 小工具
# --------------------------------------------------------------------------
LOG_FILE = PANEL_DIR / "panel.log"

def log(msg: str) -> None:
    """控制台（可能是 pythonw 的 None）与日志文件双写。"""
    try:
        print(f"[panel] {msg}", flush=True)
    except Exception:  # pythonw 下 sys.stdout 为 None
        pass
    try:
        if LOG_FILE.exists() and LOG_FILE.stat().st_size > 2_000_000:
            LOG_FILE.unlink()
        with open(LOG_FILE, "a", encoding="utf-8") as fh:
            fh.write(f"{datetime.now():%Y-%m-%d %H:%M:%S}  {msg}\n")
    except OSError:
        pass

def fatal(message: str) -> int:
    """启动失败时留下日志并弹窗，避免 pythonw 下静默退出。"""
    log("错误: " + message.replace("\n", " | "))
    try:
        import tkinter.messagebox as messagebox
        messagebox.showerror("llama.cpp 控制台", message)
    except Exception:  # noqa: BLE001
        pass
    return 1

def panel_running(host: str, port: int) -> bool:
    try:
        data = http_json(f"http://127.0.0.1:{port}/api/state", 1.5)
        return isinstance(data, dict) and "models" in data and "server" in data
    except Exception:  # noqa: BLE001
        return False

def open_browser(url: str) -> None:
    try:
        import webbrowser
        webbrowser.open(url)
        log(f"已请求浏览器打开: {url}")
    except Exception as exc:  # noqa: BLE001
        log(f"打开浏览器失败: {exc}")

def decode_bytes(b: bytes) -> str:
    for enc in ("utf-8", "gbk"):
        try:
            return b.decode(enc)
        except UnicodeDecodeError:
            continue
    return b.decode("utf-8", "replace")

def http_json(url: str, timeout: float = 2.0, payload=None):
    data = None
    headers = {}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers)
    with _OPENER.open(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", "replace"))

def pid_alive(pid: int) -> bool:
    if not pid:
        return False
    if not IS_WIN:
        try:
            os.kill(int(pid), 0)
            return True
        except OSError:
            return False
        except Exception:
            return False
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    STILL_ACTIVE = 259
    handle = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not handle:
        return False
    try:
        code = ctypes.c_ulong()
        ok = ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
        return bool(ok) and code.value == STILL_ACTIVE
    finally:
        ctypes.windll.kernel32.CloseHandle(handle)

ROLE_ARG_MAP = {"-base": "base", "--base": "base",
                "-qwen36": "qwen36", "--qwen36": "qwen36",
                "-deepseek": "deepseek", "--deepseek": "deepseek"}


def conf_set_active(role: str) -> None:
    """把 [models] active 写成指定角色。

    校验用 all_roles()，不再是写死的三个名字——否则自建槽位会被静默忽略，
    启动脚本读到的还是旧 active，于是永远启动成 base。
    """
    role = (role or "").strip().lower()
    if role not in all_roles(parse_conf()):
        return
    update_conf({"models": {"active": role}})


_SYSTEMD_SCOPE = {"value": "", "at": 0.0}


def systemd_scope() -> str:
    """返回 "user" 或 "system"。

    setup-linux.sh 安装的是用户级单元（systemctl --user），而早期步骤脚本装的
    是系统级单元（需要 sudoers）。这里先探测用户级，探测不到再回落到系统级。
    """
    now = time.time()
    cached = _SYSTEMD_SCOPE.get("value")
    if cached and now - float(_SYSTEMD_SCOPE.get("at") or 0) < 60:
        return str(cached)
    scope = "system"
    if not IS_WIN:
        env = dict(os.environ)
        env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
        try:
            done = subprocess.run(["systemctl", "--user", "is-enabled", "llama-server"],
                                  capture_output=True, text=True, timeout=5, env=env)
            state = (done.stdout or "").strip()
            if state and "not-found" not in state:
                scope = "user"
        except Exception:  # noqa: BLE001
            scope = "system"
    _SYSTEMD_SCOPE["value"] = scope
    _SYSTEMD_SCOPE["at"] = now
    return scope


POOL_PORT_BASE = 8081          # 多模型常驻：实例端口从这里开始分配
POOL_PORT_MAX = 8087


def pool_cfg(values: dict) -> dict:
    """[pool] 段：多模型常驻的开关、常驻集合、端口起点与固定端口映射。"""
    models = [x.strip().lower() for x in
              cfg_get(values, "pool", "models", "").split(",") if x.strip()]
    known = all_roles(values)
    clean = []
    for role in models:
        if role in known and role not in clean:   # 去重保序：重复项会让端口错位
            clean.append(role)
    base = as_int(cfg_get(values, "pool", "port_base", str(POOL_PORT_BASE)), POOL_PORT_BASE)
    base = max(1024, min(base, 65000))
    ports = {}
    for item in cfg_get(values, "pool", "ports", "").split(","):
        role, _, port = item.partition(":")
        role = role.strip().lower()
        port = port.strip()
        if role and port.isdigit():
            ports[role] = int(port)
    # 只保留还在集合里的角色：删掉的槽位不能继续占端口
    ports = {r: p for r, p in ports.items() if r in clean}
    return {
        "enabled": cfg_get(values, "pool", "enabled", "false").strip().lower() in ("true", "1", "yes", "on"),
        "models": clean,
        "port_base": base,
        "ports": ports,
    }


def pool_port_map(values: dict) -> dict:
    """常驻实例的端口：优先用 [pool] ports 里记下的固定映射。

    没有映射的角色（老配置 / 刚开常驻）按 port_base 顺序补，跳过已映射的、
    单实例的、以及比上限还大的端口。分配只在改配置时落盘（plan_pool_ports），
    这里的兜底保证「配置没写 ports」也能跑，且不会因为集合增删就漂移。
    """
    cfg = pool_cfg(values)
    out = dict(cfg["ports"])
    used = set(out.values()) | {server_port(values)}
    next_port = cfg["port_base"]
    for role in cfg["models"]:
        if role in out:
            continue
        while next_port in used and next_port < 65000:
            next_port += 1
        out[role] = next_port
        used.add(next_port)
        next_port += 1
    return out


def plan_pool_ports(values: dict, models: list[str], port_base: int | None = None,
                    reassign: bool = False) -> dict:
    """算出新集合的端口映射（只在改 [pool] 配置时调用）。

    默认保住幸存角色的老端口，只给新角色找空位；``reassign=True``（改了
    port_base）时全部按新起点重排。会 bind 探测排除被别的程序占着的端口。
    """
    cfg = pool_cfg(values)
    base = cfg["port_base"] if port_base is None else max(1024, min(int(port_base), 65000))
    keep = {} if reassign else pool_port_map(values)
    out: dict[str, int] = {}
    used = {server_port(values)}
    for role in models:
        port = keep.get(role)
        if port and port not in used:
            out[role] = port
            used.add(port)
    next_port = base
    for role in models:
        if role in out:
            continue
        while next_port in used or port_in_use(next_port):
            next_port += 1
        out[role] = next_port
        used.add(next_port)
        next_port += 1
    return {role: out[role] for role in models}


def pool_ports_text(ports: dict) -> str:
    """端口映射写回 [pool] ports 的格式：role:port,role:port"""
    return ",".join(f"{role}:{port}" for role, port in ports.items())


def port_in_use(port: int, host: str = "127.0.0.1") -> bool:
    """端口是否已被占用（能 bind 成功就算空闲）。"""
    import socket as _socket
    sock = _socket.socket(_socket.AF_INET, _socket.SOCK_STREAM)
    try:
        sock.bind((host, port))
        return False
    except OSError:
        return True
    finally:
        try:
            sock.close()
        except OSError:
            pass


def port_owner_hint(port: int) -> str:
    """尽力找出占用端口的进程名/PID（找不到就返回空串）。"""
    if IS_WIN:
        try:
            out = subprocess.run(["netstat", "-ano", "-p", "tcp"], capture_output=True,
                                 timeout=8, creationflags=CREATE_NO_WINDOW)
            text = decode_bytes(out.stdout)
            for line in text.splitlines():
                if f":{port} " in line and "LISTENING" in line.upper():
                    pid = line.split()[-1]
                    if pid.isdigit():
                        name = ""
                        try:
                            p = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"],
                                               capture_output=True, timeout=8,
                                               creationflags=CREATE_NO_WINDOW)
                            parts = decode_bytes(p.stdout).split()
                            name = parts[0] if parts else ""
                        except Exception:  # noqa: BLE001
                            pass
                        return f"{name} (PID {pid})".strip()
        except Exception:  # noqa: BLE001
            return ""
        return ""
    try:
        out = subprocess.run(["ss", "-ltnp"], capture_output=True, timeout=8)
        text = decode_bytes(out.stdout)
        for line in text.splitlines():
            if f":{port} " in line or line.rstrip().endswith(f":{port}"):
                m = __import__("re").search(r'\("([^"]+)",pid=(\d+)', line)
                if m:
                    return f"{m.group(1)} (PID {m.group(2)})"
    except Exception:  # noqa: BLE001
        pass
    return ""


VRAM_CACHE = PANEL_DIR / "data" / "pool-vram.json"


def _cpu_moe(values: dict, role: str) -> bool:
    section = "gpu" if role == "base" else role
    extra = cfg_get(values, section, "extra_args", "")
    return "--cpu-moe" in extra or "--override-tensor" in extra


def estimate_vram_mb(values: dict, role: str, info: dict) -> int:
    """粗估某个实例占多少显存。

    q4_0 KV 的经验系数是 0.45 MiB /（1024 ctx × 1 层）——用本机 9B
    ctx 65536 / ngl 35 实测约 1.0 GB 反推出来的。
    ``--cpu-moe``（或 override-tensor 把专家放 CPU）时权重不在显存里，
    只算 KV；否则权重按文件大小算（保守）。
    """
    ctx = float(info.get("ctx") or 0)
    ngl = float(info.get("ngl") or 0)
    kv_mb = (ctx / 1024.0) * ngl * 0.45
    size_mb = (info.get("size") or 0) / (1024 * 1024)
    if _cpu_moe(values, role):
        # --cpu-moe 只把「专家」放内存；注意力/输出层仍在显存，
        # 实测约占文件体积的 5%（20.6 GB 的 3.6 实测约 1.1 GB）
        weights_mb = size_mb * 0.05
    else:
        weights_mb = size_mb
    return int(weights_mb + kv_mb)


def estimate_ram_mb(values: dict, role: str, info: dict) -> int:
    """粗估某个实例占多少系统内存。

    - ``--cpu-moe``：专家权重整块放在内存里，约占文件 90%
    - 普通模型：权重走 mmap（页面缓存，可回收），只按 10% 计工作集
    - 两层 KV：cpu-moe 时没上显存的那部分层 KV 也在内存里（按 48 层估）
    """
    size_mb = (info.get("size") or 0) / (1024 * 1024)
    ctx = float(info.get("ctx") or 0)
    ngl = float(info.get("ngl") or 0)
    if _cpu_moe(values, role):
        weights = size_mb * 0.9
        kv = (ctx / 1024.0) * max(0.0, 48.0 - ngl) * 0.45
    else:
        weights = size_mb * 0.1
        kv = 0.0
    return int(weights + kv)


def load_vram_cache() -> dict:
    try:
        return json.loads(VRAM_CACHE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_vram_cache(data: dict) -> None:
    try:
        VRAM_CACHE.parent.mkdir(parents=True, exist_ok=True)
        VRAM_CACHE.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    except OSError:
        pass


def gpu_process_mem(force: bool = False) -> dict:
    """每个 PID 的显存占用（MiB）。取不到就返回空字典。同样缓存，避免轮询时反复拉 nvidia-smi。"""
    now = time.time()
    if not force and _GPUP_CACHE["at"] and (now - _GPUP_CACHE["at"]) < GPU_TTL:
        return _GPUP_CACHE["data"]
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-compute-apps=pid,used_memory", "--format=csv,noheader,nounits"],
            capture_output=True, timeout=6, creationflags=CREATE_NO_WINDOW)
    except Exception:  # noqa: BLE001
        out = None
    mem = {}
    if out is not None:
        for line in decode_bytes(out.stdout).splitlines():
            parts = [x.strip() for x in line.split(",")]
            if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit():
                mem[int(parts[0])] = int(parts[1])
    _GPUP_CACHE["at"] = now
    _GPUP_CACHE["data"] = mem
    return mem


def pool_instance_info(values: dict) -> dict:
    cfg = pool_cfg(values)
    enabled = bool(cfg["enabled"])
    ports = pool_port_map(values)
    models = build_models(values)
    # 常驻关着就不做任何端口探测：以前每次 /api/state 都会对 8081 这类没监听的端口
    # 做连接尝试，白等几百毫秒。仍返回条目（running=False），前端显示逻辑不变。
    mem = gpu_process_mem() if enabled else {}
    out = {}
    for role, port in ports.items():
        info = models.get(role) or {}
        alive = health(port) if enabled else False
        pid = 0
        try:
            raw = (PANEL_DIR.parent / "logs" / f"llama-server-{port}.pid")
            pid = int(raw.read_text(encoding="utf-8-sig").strip())
        except (OSError, ValueError):
            pid = 0
        out[role] = {
            "role": role,
            "port": port,
            "base": f"http://127.0.0.1:{port}",
            "running": bool(alive),
            "pid": pid,
            "vram_mb": mem.get(pid, 0),
            "vram_est_mb": estimate_vram_mb(values, role, info),
            "vram_measured_mb": int((load_vram_cache().get(str(port)) or {}).get("vram") or 0),
            "ram_est_mb": estimate_ram_mb(values, role, info),
            "ram_measured_mb": int((load_vram_cache().get(str(port)) or {}).get("ram") or 0),
            "port_busy": bool(enabled and (not alive) and port_in_use(port)),
            "port_owner": "" if (alive or not enabled) else (port_owner_hint(port) if port_in_use(port) else ""),
            "label": info.get("label") or role,
            "alias": info.get("alias") or role,
            "size": info.get("size") or 0,
            "ctx": info.get("ctx") or 0,
            "ngl": info.get("ngl") or 0,
        }
    return out


def stop_instance_cmd(port: int) -> list:
    """按端口停一个常驻实例。

    角色被从常驻集合里删掉之后，pool_port_map 里已经没有它了，但进程还在
    （旧端口上的孤儿），所以删除流程必须先按旧端口停掉，而不是靠角色名找。
    """
    if IS_WIN:
        return launcher_cmd(["-StopInstance", str(port)])
    return ["bash", str(LAUNCHER), "--stop-instance", str(port)]


def stop_pool_instance(port: int, timeout: int = 90) -> bool:
    """按端口停实例，失败不抛异常（调用方只关心停掉没）。"""
    try:
        done = subprocess.run(stop_instance_cmd(port), cwd=str(SCRIPTS),
                              capture_output=True, timeout=timeout,
                              creationflags=CREATE_NO_WINDOW)
        return done.returncode == 0
    except Exception:  # noqa: BLE001
        return False


def pool_running(values: dict) -> list:
    """当前活着的常驻实例（按集合顺序）。"""
    ports = pool_port_map(values)
    return [role for role in pool_cfg(values)["models"]
            if ports.get(role) and health(ports[role])]


def pool_instance_cmd(role: str, action: str) -> list:
    """返回启动/停止某个常驻实例的命令。"""
    values = parse_conf()
    ports = pool_port_map(values)
    port = ports.get(role)
    if not port:
        raise ValueError(f"「{role}」不在常驻集合里")
    if action == "start":
        if IS_WIN:
            return launcher_cmd(["-InstanceRole", role, "-InstancePort", str(port)])
        return ["bash", str(LAUNCHER), "--instance-role", role, "--instance-port", str(port)]
    return stop_instance_cmd(port)


def control_cmd(action: str, role: str = "") -> list:
    """返回「启动/停止/重启/切换」要执行的命令。

    Windows：交给 start-llama.ps1（行为与以前完全一致）。
    Linux：服务由 systemd 管理，这里只调用 systemctl；
           切换模型先改配置里的 [models] active，再 restart。
           需要在 /etc/sudoers.d 里给这几个 systemctl 动词放行（20 脚本会装）。
    """
    if IS_WIN:
        if action == "switch" and role:
            # 先写 [models] active，再无参数启动：脚本会先停旧实例、按 active
            # 读 [model] 与 [<role>] 段，自建槽位也能用
            conf_set_active(role)
            return launcher_cmd([])
        if action == "restart":
            return launcher_cmd([])
        if action == "stop":
            return launcher_cmd(["-Stop"])
        if action == "start":
            return launcher_cmd(["-EnsureRunning"])
        return launcher_cmd([])

    verb = {"switch": "restart", "restart": "restart", "start": "start", "stop": "stop"}[action]
    if action == "switch" and role:
        conf_set_active(role)
    if systemd_scope() == "user":
        return ["systemctl", "--user", verb, "llama-server"]
    return ["sudo", "-n", "systemctl", verb, "llama-server"]


def ensure_ps1_bom(path: Path) -> None:
    """PS 5.1 只有看到 UTF-8 BOM 才把脚本当 UTF-8 读；编辑/同步可能把 BOM 吃掉。

    BOM 一丢，脚本里的中文行就会被按 GBK 解析，直接报 ParserError（表现为
    「应用并重启」1 秒失败）。这里在每次调用启动脚本前兜底补一次。
    """
    try:
        data = path.read_bytes()
    except OSError:
        return
    if data[:3] == b"\xef\xbb\xbf" or not any(b > 127 for b in data):
        return
    try:
        path.write_bytes(b"\xef\xbb\xbf" + data)
        log(f"已补 UTF-8 BOM：{path}")
    except OSError as exc:  # noqa: BLE001
        log(f"补 BOM 失败 {path}: {exc}")


def launcher_cmd(args) -> list:
    """跨平台调用启动脚本：Windows 走 PowerShell，Linux 走 bash。"""
    if IS_WIN:
        ensure_ps1_bom(LAUNCHER)
        return ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
                "-File", str(LAUNCHER), *args]
    return ["bash", str(LAUNCHER), *args]


def tail_text(path: Path, max_bytes: int = 262144) -> str:
    try:
        size = path.stat().st_size
        with open(path, "rb") as fh:
            if size > max_bytes:
                fh.seek(size - max_bytes)
            return decode_bytes(fh.read())
    except OSError:
        return ""

def as_int(value, default: int) -> int:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default

def image_size(path: Path):
    try:
        return path.stat().st_size
    except OSError:
        return 0

# --------------------------------------------------------------------------
# ini 读写（保注释、保 BOM、保换行风格）
# --------------------------------------------------------------------------
HEADER_RE = re.compile(r"^\s*\[([^\]]+)\]\s*$")
KV_RE = re.compile(r"^(\s*)([A-Za-z0-9_.\-]+)(\s*=\s*)(.*)$")

def parse_conf(path: Path = CONF) -> dict:
    values: dict[str, dict[str, str]] = {}
    if not path.exists():
        return values
    section = "global"
    for line in path.read_text(encoding="utf-8-sig", errors="replace").splitlines():
        text = line.strip()
        if not text or text[0] in "#;":
            continue
        header = HEADER_RE.match(text)
        if header:
            section = header.group(1).strip().lower()
            continue
        if "=" in text:
            key, val = text.split("=", 1)
            val = val.split("#", 1)[0].strip()
            values.setdefault(section, {})[key.strip().lower()] = val
    return values

def cfg_get(values: dict, section: str, key: str, default=""):
    section_values = values.get(section)
    if not section_values:
        return default
    value = section_values.get(key)
    return default if value in (None, "") else value

def backup_conf() -> None:
    if not CONF.exists():
        return
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    shutil.copy2(CONF, BACKUP_DIR / f"llama.conf.{stamp}.ini")
    for old in sorted(BACKUP_DIR.glob("llama.conf.*.ini"))[:-20]:
        try:
            old.unlink()
        except OSError:
            pass

def update_conf(updates: dict[str, dict[str, str]]) -> None:
    """按 section/key 就地改值，保留缩进、行内注释、BOM 与换行符。"""
    raw = CONF.read_bytes()
    bom = raw.startswith(b"\xef\xbb\xbf")
    text = raw.decode("utf-8-sig")
    newline = "\r\n" if "\r\n" in text else "\n"

    for section, items in updates.items():
        for key, value in items.items():
            text_v = str(value)
            if any(ch in text_v for ch in ("\n", "\r")):
                raise ValueError(f"配置值不能包含换行：{section}.{key}")
    pending = {section: dict(items) for section, items in updates.items()}
    out: list[str] = []
    section = "global"

    def flush(name: str) -> None:
        items = pending.pop(name, None)
        if items:
            for key, value in items.items():
                out.append(f"{key} = {value}")

    for line in text.splitlines():
        header = HEADER_RE.match(line)
        if header:
            flush(section)
            section = header.group(1).strip().lower()
            out.append(line)
            continue
        match = KV_RE.match(line)
        if match and section in pending:
            key = match.group(2).strip().lower()
            if key in pending[section]:
                value = pending[section].pop(key)
                rest = match.group(4)
                hash_at = rest.find("#")
                if hash_at >= 0:
                    body = rest[:hash_at]
                    tail = rest[len(body.rstrip()):]
                else:
                    body, tail = rest, ""
                if not body.strip():
                    tail = rest
                out.append(f"{match.group(1)}{match.group(2)}{match.group(3)}{value}{tail}")
                if not pending[section]:
                    del pending[section]
                continue
        out.append(line)

    flush(section)
    for name, items in pending.items():
        out.append("")
        out.append(f"[{name}]")
        for key, value in items.items():
            out.append(f"{key} = {value}")

    body = newline.join(out)
    if text.endswith(("\n", "\r\n")):
        body += newline
    encoded = body.encode("utf-8")
    CONF.write_bytes((b"\xef\xbb\xbf" + encoded) if bom else encoded)

def resolve_path(value: str) -> Path:
    path = Path(value)
    return path if path.is_absolute() else ROOT / path

# --------------------------------------------------------------------------
# 状态采集
# --------------------------------------------------------------------------
def server_port(values: dict) -> int:
    return as_int(cfg_get(values, "server", "port", "8080"), 8080)

def health(port: int) -> bool:
    try:
        return http_json(f"http://127.0.0.1:{port}/health", 0.9).get("status") == "ok"
    except Exception:
        return False

def loaded_model(port: int):
    """当前服务端的模型信息。router 模式下会有多个，用 router 标记。"""
    try:
        data = http_json(f"http://127.0.0.1:{port}/v1/models", 2.0)
        items = data.get("data") or []
        if not items:
            return None
        router = any(isinstance(m.get("status"), dict) for m in items)
        if router:
            models = []
            ctx_max = 0
            for m in items:
                st = (m.get("status") or {}).get("value") or ""
                ctx = int(m.get("context_length") or 0)
                ctx_max = max(ctx_max, ctx)
                models.append({"id": m.get("id") or "", "status": st, "ctx": ctx})
            return {"router": True, "id": "router", "n_ctx": ctx_max or None, "models": models}
        first = items[0]
        meta = first.get("meta") or {}
        return {
            "id": first.get("id") or "",
            "n_ctx": meta.get("n_ctx"),
            "n_params": meta.get("n_params"),
            "size": meta.get("size"),
            "ftype": meta.get("ftype"),
            "n_ctx_train": meta.get("n_ctx_train"),
        }
    except Exception:
        return None

def memory_info(pid: int = 0):
    """系统内存占用（GB）+ llama-server 进程工作集，用于面板的内存条。"""
    info = {"total_gb": 0.0, "used_gb": 0.0, "percent": 0, "proc_gb": 0.0}
    gb = 1024.0 ** 3
    if not IS_WIN:
        try:
            vals = {}
            for line in Path("/proc/meminfo").read_text().splitlines():
                k, _, rest = line.partition(":")
                vals[k.strip()] = int(rest.strip().split()[0]) * 1024
            total = vals.get("MemTotal", 0)
            avail = vals.get("MemAvailable", vals.get("MemFree", 0))
            if total:
                info["total_gb"] = round(total / gb, 1)
                info["used_gb"] = round((total - avail) / gb, 1)
                info["percent"] = int(round((total - avail) * 100.0 / total))
            if pid:
                for line in Path(f"/proc/{int(pid)}/status").read_text().splitlines():
                    if line.startswith("VmRSS:"):
                        info["proc_gb"] = round(int(line.split()[1]) * 1024 / gb, 1)
                        break
        except Exception:
            pass
        return info
    try:
        class MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]

        st = MEMORYSTATUSEX()
        st.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)):
            info["total_gb"] = round(st.ullTotalPhys / gb, 1)
            info["used_gb"] = round((st.ullTotalPhys - st.ullAvailPhys) / gb, 1)
            info["percent"] = int(st.dwMemoryLoad)
    except Exception:
        pass

    if pid:
        try:
            class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
                _fields_ = [
                    ("cb", ctypes.c_ulong),
                    ("PageFaultCount", ctypes.c_ulong),
                    ("PeakWorkingSetSize", ctypes.c_size_t),
                    ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t),
                    ("PeakPagefileUsage", ctypes.c_size_t),
                ]

            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            handle = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
            if handle:
                try:
                    counters = PROCESS_MEMORY_COUNTERS()
                    counters.cb = ctypes.sizeof(PROCESS_MEMORY_COUNTERS)
                    if ctypes.windll.psapi.GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb):
                        info["proc_gb"] = round(counters.WorkingSetSize / gb, 2)
                finally:
                    ctypes.windll.kernel32.CloseHandle(handle)
        except Exception:
            pass
    return info

def gpu_info(force: bool = False):
    """GPU 名称/总显存/已用显存。缓存 2.5s：面板每 2.5s 轮询，不缓存等于一直拉 nvidia-smi。

    需要精确读数的地方（测显存增量、一键推荐）传 force=True。
    """
    now = time.time()
    if not force and _GPU_CACHE["at"] and (now - _GPU_CACHE["at"]) < GPU_TTL:
        return _GPU_CACHE["data"]
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,memory.total,memory.used", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=4, creationflags=CREATE_NO_WINDOW,
        )
        line = out.stdout.strip().splitlines()[0]
        parts = [p.strip() for p in line.split(",")]
        data = {"name": parts[0], "total_mb": int(float(parts[1])), "used_mb": int(float(parts[2]))}
    except Exception:
        data = None
    _GPU_CACHE["at"] = now
    _GPU_CACHE["data"] = data
    return data

_GPU_CACHE = {"at": 0.0, "data": None}
_GPUP_CACHE = {"at": 0.0, "data": {}}
GPU_TTL = 2.5

KEEPALIVE_TASK = "llama-keepalive"
_KA_CACHE = {"at": 0.0, "data": None, "busy": False}
KA_TTL = 30.0


def _keepalive_query() -> dict:
    """真正去查一次计划任务（PowerShell 冷启动实测 2s 左右，别放在轮询路径上）。"""
    if not IS_WIN:
        data = keepalive_state_linux()
        # Linux 下服务是系统级 systemd 单元，面板无权切换，界面据此置灰
        data["readonly"] = True
        data.setdefault("note", "Linux 下由 systemd 管理：sudo systemctl enable/disable llama-server")
        return data

    script = r"""
$ErrorActionPreference = 'SilentlyContinue'
$t = Get-ScheduledTask -TaskName 'llama-keepalive'
if (-not $t) { '{"exists":false}'; exit 0 }
$i = Get-ScheduledTaskInfo -TaskName 'llama-keepalive'
$last = ''
$next = ''
if ($i.LastRunTime -and $i.LastRunTime.Year -gt 2000) { $last = $i.LastRunTime.ToString('yyyy-MM-dd HH:mm:ss') }
if ($i.NextRunTime -and $i.NextRunTime.Year -gt 2000) { $next = $i.NextRunTime.ToString('yyyy-MM-dd HH:mm:ss') }
[pscustomobject]@{
  exists = $true
  enabled = ($t.State -ne 'Disabled')
  state = [string]$t.State
  lastRun = $last
  nextRun = $next
  lastResult = [int]$i.LastTaskResult
} | ConvertTo-Json -Compress
"""
    data = {"exists": None, "enabled": None, "error": "查询失败"}
    try:
        done = subprocess.run(
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script],
            capture_output=True, timeout=10, creationflags=CREATE_NO_WINDOW,
        )
        lines = decode_bytes(done.stdout).strip().splitlines()
        parsed = json.loads(lines[-1]) if lines else {}
        if isinstance(parsed, dict):
            data = parsed
    except Exception as exc:  # noqa: BLE001
        data = {"exists": None, "enabled": None, "error": str(exc)}
    return data


def _keepalive_refresh_async() -> None:
    if _KA_CACHE.get("busy"):
        return
    _KA_CACHE["busy"] = True

    def work():
        try:
            data = _keepalive_query()
            _KA_CACHE["data"] = data
            _KA_CACHE["at"] = time.time()
        except Exception:  # noqa: BLE001
            pass
        finally:
            _KA_CACHE["busy"] = False

    threading.Thread(target=work, daemon=True).start()


def keepalive_state(force: bool = False) -> dict:
    """查询计划任务 llama-keepalive（每 3 分钟 ensure-running）。

    缓存过期后返回旧值、后台刷新：PowerShell 查询要 2s，直接放在 /api/state 里
    会让面板轮询每隔几十秒卡一次。切换开关时用 force=True 同步拿最新值。
    """
    now = time.time()
    cached = _KA_CACHE["data"]
    if not force and cached is not None and (now - _KA_CACHE["at"]) < KA_TTL:
        return cached
    if not force and cached is not None:
        _keepalive_refresh_async()
        return cached
    data = _keepalive_query()
    _KA_CACHE["at"] = now
    _KA_CACHE["data"] = data
    return data

def keepalive_state_linux() -> dict:
    prefix = ["systemctl", "--user"] if systemd_scope() == "user" else ["systemctl"]
    try:
        en = subprocess.run([*prefix, "is-enabled", "llama-server"],
                            capture_output=True, timeout=8)
        ac = subprocess.run([*prefix, "is-active", "llama-server"],
                            capture_output=True, timeout=8)
        return {
            "exists": True,
            "enabled": decode_bytes(en.stdout).strip() == "enabled",
            "state": decode_bytes(ac.stdout).strip() or "unknown",
            "lastRun": "", "nextRun": "", "lastResult": 0,
        }
    except Exception as exc:  # noqa: BLE001
        return {"exists": False, "enabled": False, "error": str(exc)}


def set_keepalive(enabled: bool) -> dict:
    if not IS_WIN:
        # 服务是系统级 systemd 单元（/etc/systemd/system），普通用户改不了，
        # 也不该由面板去改，这里只回报只读状态，界面上把开关置灰。
        st = keepalive_state_linux()
        return {
            "exists": True,
            "enabled": bool(st.get("enabled")),
            "readonly": True,
            "note": "Linux 下由 systemd 管理：sudo systemctl enable/disable llama-server",
        }

    action = "/ENABLE" if enabled else "/DISABLE"
    ok = False
    output = ""
    try:
        done = subprocess.run(
            ["schtasks.exe", "/Change", "/TN", KEEPALIVE_TASK, action],
            capture_output=True, timeout=20, creationflags=CREATE_NO_WINDOW,
        )
        output = (decode_bytes(done.stdout) + decode_bytes(done.stderr)).strip()
        ok = done.returncode == 0
    except Exception as exc:  # noqa: BLE001
        output = str(exc)

    state = keepalive_state(force=True)
    if ok and state.get("enabled") != enabled:
        ok = False
        output = (output + "\n任务状态未按预期变化").strip()
    return {"ok": ok, "output": output, "state": state}


def last_eval():
    text = tail_text(LOGS / "llama-server.err.log")
    if not text:
        return None
    # (?<!prompt ) 避免把 "prompt eval time" 也当成生成速度
    items = re.findall(
        r"(?<!prompt )eval time\s*=\s*([\d.]+) ms /\s*(\d+) tokens.*?([\d.]+) tokens per second", text
    )
    prompt = re.findall(
        r"prompt eval time\s*=\s*([\d.]+) ms /\s*(\d+) tokens.*?([\d.]+) tokens per second", text
    )
    if not items:
        return None
    ms, tokens, tps = items[-1]
    result = {"ms": float(ms), "tokens": int(tokens), "tps": float(tps)}
    if prompt:
        result["prompt_tps"] = float(prompt[-1][2])
        result["prompt_tokens"] = int(prompt[-1][1])
    return result

def quant_of(name: str) -> str:
    """从文件名里猜量化格式，例如 Q4_K_M / Q5_K_S / IQ4_XS / F16。"""
    m = re.search(r"(IQ\d[A-Z_]*|Q\d[_A-Z0-9]*|F16|F32|BF16)", name, re.I)
    return m.group(1).upper() if m else ""


def scan_models(values: dict) -> dict:
    """扫描 models/ 目录（含子目录），列出所有 gguf 及它们是否已配置。"""
    models_dir = ROOT / "models"
    configured = {}
    for role, info in build_models(values).items():
        if info.get("path"):
            configured[str(Path(info["path"]).resolve()).lower()] = role
        # 投影只认「明确配置在本模型段里」的，避免 [model] mmproj 的默认值被所有角色认领
        mm_rel = ""
        if role == "base":
            mm_rel = cfg_get(values, "model", "mmproj", "")
        else:
            mm_rel = cfg_get(values, "gpu" if role == "base" else role, "mmproj", "")
        if mm_rel:
            try:
                configured[str(resolve_path(mm_rel).resolve()).lower()] = role + ":mmproj"
            except Exception:  # noqa: BLE001
                pass
    # 除了 ROOT/models，还要扫「配置里引用的模型所在目录」
    # Linux 上模型常常放在 Windows 盘的挂载点里，不在 ROOT 下
    scan_dirs = []
    if models_dir.is_dir():
        scan_dirs.append(models_dir)
    for _role, _info in all_roles(values).items():
        _rel = cfg_get(values, "model", _info["file_key"], "")
        if not _rel:
            continue
        try:
            _p = resolve_path(_rel)
        except Exception:  # noqa: BLE001
            continue
        if _p.parent.is_dir() and _p.parent not in scan_dirs:
            scan_dirs.append(_p.parent)

    files = []
    seen_paths = set()
    for scan_dir in scan_dirs:
        for item in sorted(scan_dir.rglob("*.gguf"), key=lambda x: str(x).lower()):
            _key = str(item.resolve()).lower()
            if _key in seen_paths:
                continue
            seen_paths.add(_key)
            try:
                rel = str(item.relative_to(ROOT)).replace("\\", "/")
            except ValueError:
                rel = str(item)
            low = item.name.lower()
            is_mm = ("mmproj" in low) or ("projector" in low) or (".mmproj." in low)
            files.append({
                "name": item.name,
                "rel": rel,
                "size": image_size(item),
                "mmproj": is_mm,
                "quant": quant_of(item.name),
                "family": family_of(item.name),
                "base_family": base_family_of(item.name),
                "configured_as": configured.get(str(item.resolve()).lower(), ""),
                "role_label": (all_roles(values).get(configured.get(str(item.resolve()).lower(), "").split(":")[0], {}) or {}).get("label", ""),
            })
    return {
        "root": str(models_dir),
        "files": files,
        "slots": [{"role": r, "label": i["label"]} for r, i in all_roles(values).items()],
    }


def build_models(values: dict) -> dict:
    gpu_defaults = {
        "ngl": as_int(cfg_get(values, "gpu", "n_gpu_layers", "99"), 99),
        "ctx": as_int(cfg_get(values, "gpu", "ctx_size", "8192"), 8192),
        "ctk": cfg_get(values, "gpu", "cache_type_k", "q8_0"),
        "ctv": cfg_get(values, "gpu", "cache_type_v", "q8_0"),
    }
    prompts = load_prompts()
    names = load_names()
    vision_wanted = load_vision()

    # 视觉投影（mmproj）只对支持多模态的模型有意义，且必须真的存在投影文件

    models = {}
    for role, _info in all_roles(values).items():
        label = _info["label"]
        section = "gpu" if role == "base" else role
        rel = cfg_get(values, "model", _info["file_key"], "")
        path = resolve_path(rel) if rel else None
        low = rel.lower()
        # 注意顺序：DeepSeek-R1 的权重是 Qwen3 蒸馏，文件名里同时含 qwen，必须先判 deepseek
        family = family_of(rel)
        mmproj_rel = cfg_get(values, section, "mmproj", cfg_get(values, "model", "mmproj", ""))
        mmproj_path = resolve_path(mmproj_rel) if mmproj_rel else None
        mmproj_ok = bool(mmproj_path and mmproj_path.exists())
        # 不再按「家族」一刀切：只要该槽位配了 mmproj 且文件存在，就允许开启。
        # （用户可能给非 Qwen 模型强行配投影；能不能真的看图由模型本身决定，
        #   这里只负责不挡路，并在提示里说明风险）
        if not mmproj_rel:
            vision_ok, vision_reason = False, "没有与模型匹配的投影文件（新建卡时会自动配对）"
        elif not mmproj_ok:
            vision_ok, vision_reason = False, "投影文件不存在：" + mmproj_rel
        elif not mmproj_matches(rel, mmproj_rel):
            # 交叉配置一律禁用：投影的隐层维度对不上，启动必失败
            vision_ok, vision_reason = False, ("投影与模型名不匹配，已禁用："
                                               + os.path.basename(mmproj_rel))
        else:
            vision_ok = True
            vision_reason = "视觉可用（" + os.path.basename(mmproj_rel) + "）"
        # ---- 按卡策略（卡段没写就回落全局，老配置行为不变）----
        vflag = cfg_get(values, section, "vision", "").strip().lower()
        vision_on = (vflag in ("true", "1", "yes", "on") if vflag
                     else cfg_get(values, "vision", "enabled", "false").strip().lower() == "true")
        wflag = cfg_get(values, section, "web", "").strip().lower()
        web_on = (wflag in ("true", "1", "yes", "on") if wflag
                  else cfg_get(values, "web", "enabled", "false").strip().lower() == "true")
        tlevel = cfg_get(values, section, "tools_level", "").strip().lower()
        if tlevel not in TOOL_LEVELS:
            # 卡上没写上限时，用「本机允许的上限」而不是「默认权限」：
            # 默认权限（level=read）只决定新会话从哪一档起步，不该把菜单夹死
            tlevel = cfg_get(values, "tools", "ceiling", "full").strip().lower()
        if tlevel not in TOOL_LEVELS:
            tlevel = "full"
        par_card = max(1, min(16, as_int(
            cfg_get(values, section, "parallel", cfg_get(values, "server", "parallel", "1")), 1)))
        fa_card = cfg_get(values, section, "flash_attn",
                          cfg_get(values, "gpu", "flash_attn", "on")).strip().lower()
        tp = trust_policy(values, role)
        models[role] = {
            "role": role,
            "builtin": bool(_info.get("builtin", True)),
            "base_family": base_family_of(rel),
            "family": family,
            "system_prompt": prompts.get(role, ""),
            "display_name": names.get(role, ""),
            "vision_wanted": bool(vision_wanted.get(role, False)),
            "label": label,
            "file": rel,
            "path": str(path) if path else "",
            "exists": bool(path and path.exists()),
            "empty": not str(rel or "").strip(),
            "size": image_size(path) if (path and path.exists()) else 0,
            "alias": cfg_get(values, "server", _info["alias_key"], "") or role,
            "section": section,
            "ngl": as_int(cfg_get(values, section, "n_gpu_layers", gpu_defaults["ngl"]), gpu_defaults["ngl"]),
            "ctx": as_int(cfg_get(values, section, "ctx_size", gpu_defaults["ctx"]), gpu_defaults["ctx"]),
            "ctk": cfg_get(values, section, "cache_type_k", gpu_defaults["ctk"]),
            "ctv": cfg_get(values, section, "cache_type_v", gpu_defaults["ctv"]),
            "sampling": {k: cfg_get(values, section, k, cfg_get(values, "sampling", k, "")) for k in SAMPLING_KEYS},
            "max_tokens": as_int(cfg_get(values, section, "max_tokens", "4096"), 4096),
            "vision_ok": vision_ok,
            "vision_reason": vision_reason,
            "mmproj": mmproj_rel,
            # 按卡策略：视觉/联网/工具上限/并发/FA（回落全局）
            "vision": bool(vision_on and vision_ok),
            "web": bool(web_on),
            "tools_level": tlevel,
            "parallel": par_card,
            "flash_attn": fa_card in ("on", "true", "1", "yes"),
            "extra_args": cfg_get(values, section, "extra_args", ""),
            # 信任等级：问不问 / 问多细 / 能连用几步
            "trust": tp["level"],
            "trust_ask": tp["ask"],
            "trust_steps": tp["steps"],
            "trust_explicit": tp["explicit"],
        }
    return models

PROMPTS_FILE = DATA_DIR / "model-prompts.json"
NAMES_FILE = DATA_DIR / "model-names.json"
VISION_FILE = DATA_DIR / "model-vision.json"


def load_prompts() -> dict:
    try:
        data = json.loads(PROMPTS_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def load_names() -> dict:
    try:
        data = json.loads(NAMES_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def load_vision() -> dict:
    try:
        data = json.loads(VISION_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def save_vision(role: str, on: bool) -> dict:
    roles = set(all_roles(parse_conf()))
    if role not in roles:
        raise ValueError(f"未知模型：{role}")
    data = load_vision()
    data[role] = bool(on)
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = VISION_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(VISION_FILE)
    return data


def save_name(role: str, name: str) -> dict:
    roles = set(all_roles(parse_conf()))
    if role not in roles:
        raise ValueError(f"未知模型：{role}")
    data = load_names()
    name = (name or "").strip()
    if len(name) > 40:
        raise ValueError("显示名最多 40 个字符")
    if name:
        data[role] = name
    else:
        data.pop(role, None)
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = NAMES_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(NAMES_FILE)
    return data


def save_prompt(role: str, text: str) -> dict:
    roles = set(all_roles(parse_conf()))
    if role not in roles:
        raise ValueError(f"未知模型：{role}")
    data = load_prompts()
    text = (text or "").strip()
    if text:
        data[role] = text
    else:
        data.pop(role, None)
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = PROMPTS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(PROMPTS_FILE)
    return data


def web_cfg(values: dict) -> dict:
    return {
        "enabled": cfg_get(values, "web", "enabled", "false").strip().lower() in ("true", "1", "yes", "on"),
        "engine": cfg_get(values, "web", "engine", "bing").strip().lower() or "bing",
        "fallback": cfg_get(values, "web", "fallback", "360").strip().lower(),
        "max_results": as_int(cfg_get(values, "web", "max_results", "5"), 5),
        "scan_pages": as_int(cfg_get(values, "web", "scan_pages", "3"), 3),
        "fetch_pages": as_int(cfg_get(values, "web", "fetch_pages", "2"), 2),
        "fetch_chars": as_int(cfg_get(values, "web", "fetch_chars", "1600"), 1600),
        "max_chars": as_int(cfg_get(values, "web", "max_chars", "8000"), 8000),
        "timeout": as_int(cfg_get(values, "web", "timeout", "15"), 15),
        "block_private": cfg_get(values, "web", "block_private", "true").strip().lower() in ("true", "1", "yes", "on"),
        "render": (cfg_get(values, "web", "render", "auto").strip().lower() or "auto"),
        "render_timeout": as_int(cfg_get(values, "web", "render_timeout", "45"), 45),
        "render_max_kb": as_int(cfg_get(values, "web", "render_max_kb", "4096"), 4096),
        "site_api": cfg_get(values, "web", "site_api", "true").strip().lower() in ("true", "1", "yes", "on"),
        "search_fallback": cfg_get(values, "web", "search_fallback", "true").strip().lower() in ("true", "1", "yes", "on"),
        "use_system_proxy": cfg_get(values, "web", "use_system_proxy", "false").strip().lower() in ("true", "1", "yes", "on"),
        "engine_fail_limit": as_int(cfg_get(values, "web", "engine_fail_limit", "2"), 2),
        "engine_cooldown": as_int(cfg_get(values, "web", "engine_cooldown", "300"), 300),
        "jina": cfg_get(values, "web", "jina", "true").strip().lower() in ("true", "1", "yes", "on"),
        "jina_base": cfg_get(values, "web", "jina_base", "https://r.jina.ai/"),
    }


def chat_cfg(values: dict) -> dict:
    threshold = cfg_get(values, "chat", "sum_threshold", "0.5")
    try:
        th = float(threshold)
    except ValueError:
        th = 0.5
    th = min(0.95, max(0.1, th))
    return {
        "summarize": cfg_get(values, "chat", "summarize", "true").strip().lower() in ("true", "1", "yes", "on"),
        "sum_threshold": th,
        "sum_keep": max(1, min(50, as_int(cfg_get(values, "chat", "sum_keep", "4"), 4))),
    }


def normalize_workspace(raw: str) -> tuple[str, str]:
    """把 [tools] workspace 规范成绝对路径，并返回一句人类可读的问题说明。

    Linux 上最常见的事故：配置是从 Windows 抄过来的，workspace 还是 `D:\\llama工作区`。
    这种路径在 Linux 上会被当成相对路径，文件工具全落到奇怪的地方，模型会一直试错。
    """
    text = str(raw or "").strip()
    if not text:
        return str(ROOT / "workspace"), ""
    note = ""
    if not IS_WIN and re.match(r"^[A-Za-z]:[\\/]", text):
        note = f"配置里的工作区是 Windows 路径（{text}），当前系统是 Linux，文件工具会找不到它"
    p = Path(text).expanduser()
    if not p.is_absolute():
        p = ROOT / p
    try:
        p = p.resolve()
    except OSError:
        pass
    if not note and not p.is_dir():
        note = f"工作区目录不存在或不可访问：{p}"
    return str(p), note


def tools_state() -> dict:
    values = parse_conf()
    local_tools.set_web_config(web_cfg(values))
    level = cfg_get(values, "tools", "level", "off").strip().lower()
    if level not in local_tools.LEVELS:
        level = "off"
    workspace = cfg_get(values, "tools", "workspace", "") or str(ROOT / "workspace")
    workspace, workspace_note = normalize_workspace(workspace)
    rounds = as_int(cfg_get(values, "tools", "max_rounds", "8"), 8)
    ceiling = cfg_get(values, "tools", "ceiling", "full").strip().lower()
    if ceiling not in local_tools.LEVELS:
        ceiling = "full"
    return {
        "level": level,
        "web": web_cfg(parse_conf()),
        "ceiling": ceiling,
        "levels": [
            {"id": "off", "label": "关闭"},
            {"id": "read", "label": "只读"},
            {"id": "write", "label": "工作区可写"},
            {"id": "full", "label": "完全访问"},
        ],
        "workspace": workspace,
        "workspace_note": workspace_note,
        "max_rounds": rounds,
        "tools": local_tools.catalog(level),
    }


def apply_tool_config(payload: dict) -> dict:
    level = str(payload.get("level") or "off").strip().lower()
    if level not in local_tools.LEVELS:
        raise ValueError("level 只能是 off / read / write / full")
    updates = {"tools": {"level": level}}
    ws = str(payload.get("workspace") or "").strip()
    if ws:
        target = Path(ws).expanduser()
        if not target.is_absolute():
            raise ValueError(f"工作区必须是绝对路径：{ws}")
        if not target.is_dir():
            # 工作区本来就是「用来放文件的目录」，不存在就建出来，别为难用户
            try:
                target.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise ValueError(f"无法创建工作区目录 {target}：{exc}") from exc
        updates["tools"]["workspace"] = str(target)
    update_conf(updates)
    return tools_state()


def exec_tool(payload: dict) -> dict:
    name = str(payload.get("name") or "")
    args = payload.get("args") or {}
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except Exception:
            raise ValueError("args 不是合法 JSON")
    st = tools_state()
    values = parse_conf()
    local_tools.set_web_config(web_cfg(values))
    level = str(payload.get("level") or st["level"]).strip().lower()
    if level not in local_tools.LEVELS:
        raise ValueError("level 非法")
    role = str(payload.get("role") or "").strip().lower()
    web_ok = None
    if role and role in all_roles(values):
        # 按卡上限：会话里选得再高，也不能越过这张卡自己的上限
        card = card_settings(values, role)
        card_ceiling = card.get("tools_level") or "off"
        web_ok = bool(card.get("web"))
        if local_tools.LEVELS[level] > local_tools.LEVELS.get(card_ceiling, 0):
            raise ValueError(f"「{role}」这张卡的工具上限是 {card_ceiling}，不能按 {level} 执行")
        if name in ("web_search", "web_fetch") and not card.get("web"):
            return {"ok": False, "tool": name, "error": f"「{role}」这张卡没有开联网",
                    "hint": "在这张卡的一键配置里打开联网，或换一张允许联网的卡"}
    if local_tools.LEVELS[level] > local_tools.LEVELS[st["ceiling"]]:
        raise ValueError(f"超出本机允许的上限（{st['ceiling']}）")
    # 会话按自己的工作区文件夹指定沙箱根；没传才用 [tools] workspace 的默认值。
    # 只接受绝对、存在、是目录的路径，避免相对路径在面板进程 cwd 下解析出歧义。
    workspace = st["workspace"]
    ws_param = str(payload.get("workspace") or "").strip()
    if ws_param:
        p = Path(ws_param).expanduser()
        if not p.is_absolute():
            return {"ok": False, "tool": name, "error": "工作区必须是绝对路径",
                    "hint": "点聊天顶栏的文件夹重新选一个目录"}
        try:
            p = p.resolve()
        except OSError as exc:  # noqa: BLE001
            return {"ok": False, "tool": name, "error": f"工作区路径无法解析：{exc}",
                    "hint": "点聊天顶栏的文件夹重新选一个目录"}
        if not p.is_dir():
            return {"ok": False, "tool": name, "error": f"工作区目录不存在：{p}",
                    "hint": "点聊天顶栏的文件夹重新选一个存在的目录"}
        workspace = str(p)
    result = local_tools.run(name, args, level, workspace, web_ok=web_ok)
    log(f"tool {name} level={level} role={role or '-'} ceiling={st['ceiling']} ok={result.get('ok')}")
    return result


# --------------------------------------------------------------------------
# 一键推荐：读 GGUF 头 + 按卡设置 + 硬件预算
# --------------------------------------------------------------------------
GGUF_TYPES = {0: "B", 1: "b", 2: "H", 3: "h", 4: "I", 5: "i",
              6: "f", 7: "?", 10: "Q", 11: "q", 12: "d"}
KV_BYTES = {"f16": 2.0, "bf16": 2.0, "q8_0": 1.0625, "q5_1": 0.75, "q5_0": 0.6875,
            "q4_1": 0.625, "q4_0": 0.5625, "iq4_nl": 0.5625}
QUANT_BPP = (("q2", 0.36), ("q3", 0.45), ("q4", 0.58), ("q5", 0.72),
             ("q6", 0.85), ("q8", 1.10), ("f16", 2.0), ("bf16", 2.0))
BENCH_FILE = DATA_DIR / "bench.json"
_GGUF_CACHE: dict = {}


def gguf_meta(path_str: str) -> dict:
    """只读 GGUF 头部的 KV 段：层数 / Q 头数 / KV 头数 / 隐层 / 训练上下文 / 专家数。

    词表这类字符串数组只跳过不解析（15 万条会把启动拖死），只对需要的键取标量。
    读失败返回空结构，调用方退回经验公式。
    """
    empty = {"ok": False, "arch": "", "layers": 0, "heads": 0, "heads_kv": 0,
             "embd": 0, "ctx_train": 0, "experts": 0, "file_type": 0, "has_tools": False}
    try:
        path = Path(path_str)
        st = path.stat()
        cache_key = (str(path), int(st.st_mtime), int(st.st_size))
        if cache_key in _GGUF_CACHE:
            return _GGUF_CACHE[cache_key]
    except OSError:
        return empty

    out = dict(empty)
    wanted = ("general.architecture", "general.file_type", "tokenizer.chat_template")
    wanted_suffix = (".block_count", ".head_count_kv", ".head_count",
                     ".embedding_length", ".context_length", ".expert_count")

    def is_wanted(name: str) -> bool:
        return name in wanted or name.endswith(wanted_suffix)

    def read_str(fh) -> str:
        n, = struct.unpack("<Q", fh.read(8))
        if int(n) > 64 * 1024 * 1024:
            raise ValueError("string too large")
        return fh.read(int(n)).decode("utf-8", "replace")

    def skip_val(fh, vtype) -> None:
        if vtype == 8:
            n, = struct.unpack("<Q", fh.read(8))
            fh.seek(int(n), 1)
            return
        if vtype == 9:
            atype, = struct.unpack("<I", fh.read(4))
            n, = struct.unpack("<Q", fh.read(8))
            if int(n) > 2_000_000:
                raise ValueError("array too big")
            for _ in range(int(n)):
                skip_val(fh, atype)
            return
        fmt = GGUF_TYPES.get(vtype)
        if not fmt:
            raise ValueError("bad value type")
        fh.seek(struct.calcsize("<" + fmt), 1)

    def read_val(fh, vtype):
        if vtype == 8:
            return read_str(fh)
        if vtype == 9:
            atype, = struct.unpack("<I", fh.read(4))
            n, = struct.unpack("<Q", fh.read(8))
            if int(n) > 2_000_000:
                raise ValueError("array too big")
            first = None
            for i in range(int(n)):
                if i == 0:
                    first = read_val(fh, atype)
                else:
                    skip_val(fh, atype)
            return first
        fmt = GGUF_TYPES.get(vtype)
        if not fmt:
            raise ValueError("bad value type")
        size = struct.calcsize("<" + fmt)
        return struct.unpack("<" + fmt, fh.read(size))[0]

    try:
        with open(path_str, "rb") as fh:
            if fh.read(4) != b"GGUF":
                return empty
            fh.seek(8)                       # 跳过 magic(4) + version(4)
            n_tensors, n_kv = struct.unpack("<QQ", fh.read(16))
            for _ in range(int(n_kv)):
                name = read_str(fh)
                vtype, = struct.unpack("<I", fh.read(4))
                if not is_wanted(name):
                    skip_val(fh, vtype)
                    continue
                val = read_val(fh, vtype)
                if name == "general.architecture" and isinstance(val, str):
                    out["arch"] = val
                elif name == "general.file_type":
                    out["file_type"] = int(val or 0)
                elif name == "tokenizer.chat_template" and isinstance(val, str):
                    low = val.lower()
                    out["has_tools"] = ("tools" in low) or ("tool_call" in low) or ("tool-call" in low)
                elif name.endswith(".block_count"):
                    out["layers"] = int(val or 0)
                elif name.endswith(".head_count_kv"):
                    out["heads_kv"] = int(val or 0)
                elif name.endswith(".head_count"):
                    out["heads"] = int(val or 0)
                elif name.endswith(".embedding_length"):
                    out["embd"] = int(val or 0)
                elif name.endswith(".context_length"):
                    out["ctx_train"] = int(val or 0)
                elif name.endswith(".expert_count"):
                    out["experts"] = int(val or 0)
        out["ok"] = out["layers"] > 0
    except Exception:  # noqa: BLE001
        out = dict(empty)
    _GGUF_CACHE[cache_key] = out
    return out


# --------------------------------------------------------------------------
# 模型信任等级：问不问 / 问多细 / 能连用几步（和工具权限是两回事）
# --------------------------------------------------------------------------
TRUST_LEVELS = ("conservative", "standard", "lenient", "custom")
TRUST_ASK_MODES = ("always", "kind", "risk", "never")
TRUST_PRESETS = {
    "conservative": {"ask": "always", "steps": 3},
    "standard": {"ask": "kind", "steps": 8},
    "lenient": {"ask": "risk", "steps": 15},
}
TRUST_LABELS = {"conservative": "保守", "standard": "标准", "lenient": "宽松", "custom": "自定义"}
TRUST_ASK_LABELS = {"always": "每次都问", "kind": "同类问一次", "risk": "只问高危", "never": "从不询问"}
# 已知工具调用比较稳的家族（只用于「自动判定」，不参与安全边界）
KNOWN_TOOL_FAMILIES = ("qwen", "llama", "deepseek", "mistral", "glm", "gemma",
                       "granite", "phi", "minicpm", "internlm")


def trust_policy(values: dict, role: str) -> dict:
    """读这张卡的信任等级；没写默认「标准」。"""
    section = "gpu" if role == "base" else role
    raw = cfg_get(values, section, "trust", "").strip().lower()
    level = raw if raw in TRUST_LEVELS else "standard"
    if level == "custom":
        ask = cfg_get(values, section, "trust_ask", "kind").strip().lower()
        if ask not in TRUST_ASK_MODES:
            ask = "kind"
        steps = max(1, min(50, as_int(cfg_get(values, section, "trust_steps", "8"), 8)))
    else:
        ask, steps = TRUST_PRESETS[level]["ask"], TRUST_PRESETS[level]["steps"]
    return {"level": level, "ask": ask, "steps": steps,
            "label": TRUST_LABELS[level], "ask_label": TRUST_ASK_LABELS[ask],
            "explicit": bool(raw)}


def _trust_judge(meta: dict, size_bytes: int, quant: str, family: str, rel: str) -> dict:
    """按模型能力给「自动判定」：模板支持工具 + 参数量 + 家族。

    自动判定最多给到「标准」；宽松只能用户自己选（lenient_ok 只用来提示）。
    """
    has_tools = bool(meta.get("has_tools"))
    bpp = 0.58
    for pref, v in QUANT_BPP:
        if pref in str(quant or "").lower():
            bpp = v
            break
    params_b = (size_bytes / (bpp * 1e9)) if size_bytes else 0.0
    name = ((family or "") + " " + (rel or "")).lower()
    known = any(k in name for k in KNOWN_TOOL_FAMILIES)
    reasons = []
    if not has_tools:
        level = "conservative"
        reasons.append("模型模板里没找到工具调用支持")
    elif params_b and params_b < 4:
        level = "conservative"
        reasons.append("模板支持工具，但只有约 %.1fB，工具调用容易跑偏" % params_b)
    else:
        level = "standard"
        reasons.append("模板支持工具调用")
        if known:
            reasons.append("主流家族，工具调用相对稳定")
        if params_b:
            reasons.append("约 %.1fB" % params_b)
    return {
        "level": level,
        "label": TRUST_LABELS[level],
        "lenient_ok": bool(has_tools and known and params_b >= 10),
        "has_tools": has_tools,
        "params_b": round(params_b, 1),
        "reasons": reasons,
    }


def trust_suggestion(values: dict, role: str) -> dict:
    info = build_models(values).get(role) or {}
    rel = info.get("file") or ""
    return _trust_judge(gguf_meta(info.get("path") or ""), info.get("size") or 0,
                        quant_of(rel), info.get("family") or "", rel)


def trust_from_file(rel: str) -> dict:
    """建卡时还没写配置，直接按文件判。"""
    try:
        path = resolve_path(rel)
        size = path.stat().st_size
    except OSError:
        size = 0
    return _trust_judge(gguf_meta(str(resolve_path(rel)) if rel else ""), size,
                        quant_of(rel), family_of(rel), rel)


def set_trust(payload: dict) -> dict:
    values = parse_conf()
    role = str(payload.get("model") or "").strip().lower()
    roles = all_roles(values)
    if role not in roles:
        raise ValueError(f"未知模型：{role}")
    level = str(payload.get("trust") or "").strip().lower()
    if level not in TRUST_LEVELS:
        raise ValueError("信任等级只能是 conservative / standard / lenient / custom")
    section = "gpu" if role == "base" else role
    update = {"trust": level}
    if level == "custom":
        ask = str(payload.get("ask") or "kind").strip().lower()
        if ask not in TRUST_ASK_MODES:
            raise ValueError("询问策略只能是 always / kind / risk / never")
        steps = max(1, min(50, as_int(payload.get("steps"), 8)))
        update["trust_ask"] = ask
        update["trust_steps"] = str(steps)
    backup_conf()
    update_conf({section: update})
    log(f"trust set: {role} -> {level}"
        + (f" ask={update.get('trust_ask')} steps={update.get('trust_steps')}" if level == "custom" else ""))
    return {"ok": True, "role": role, **trust_policy(parse_conf(), role)}


def kv_cache_mb(meta: dict, ctx: int, ctk: str, ctv: str) -> float:
    """KV cache 显存：ctx × 层数 × KV头 × 头维 × (K字节 + V字节)。"""
    layers = int(meta.get("layers") or 0)
    heads = int(meta.get("heads") or 0)
    embd = int(meta.get("embd") or 0)
    hkv = int(meta.get("heads_kv") or heads)
    if not (layers and heads and embd):
        # 退回经验公式：0.45 MiB /（1024 ctx × 1 层）
        return (ctx / 1024.0) * max(1, layers or 32) * 0.45
    head_dim = embd / heads
    per_token = hkv * head_dim * (KV_BYTES.get(ctk, 1.0) + KV_BYTES.get(ctv, 1.0))
    return ctx * layers * per_token / (1024 * 1024)


def compute_buffer_mb(ctx: int) -> float:
    """计算缓冲（batch/ubatch/graph）：ctx 越大留得越多，经验值。"""
    return 320.0 + (ctx / 1024.0) * 6.0


def card_settings(values: dict, role: str) -> dict:
    """这张卡的「策略类」设置：视觉 / 联网 / 工具上限 / 并发 / FA。

    统一从 build_models 取（卡段没写就回落全局），避免两处各算一套。
    """
    info = build_models(values).get(role) or {}
    return {
        "role": role,
        "section": info.get("section") or ("gpu" if role == "base" else role),
        "vision": bool(info.get("vision")),
        "vision_ok": bool(info.get("vision_ok")),
        "vision_reason": info.get("vision_reason") or "",
        "web": bool(info.get("web")),
        "tools_level": info.get("tools_level") or "off",
        "parallel": int(info.get("parallel") or 1),
        "flash_attn": bool(info.get("flash_attn")),
        "extra_args": info.get("extra_args") or "",
    }


def hardware_snapshot(exclude_role: str = "") -> dict:
    """探测硬件 + 算「这张卡能用多少显存」。

    常驻模式下要把其它实例已经占的显存扣掉，否则推荐会按满显存算、一开就 OOM。
    """
    values = parse_conf()
    gpu = gpu_info(force=True) or {}
    mem = memory_info(0) or {}
    total = int(gpu.get("total_mb") or 0)
    others = 0
    if pool_cfg(values)["enabled"]:
        for role, inst in pool_instance_info(values).items():
            if role == exclude_role or not inst.get("running"):
                continue
            others += int(inst.get("vram_measured_mb") or inst.get("vram_mb")
                          or inst.get("vram_est_mb") or 0)
    try:
        free_disk = shutil.disk_usage(str(ROOT)).free / (1024 ** 3)
    except OSError:
        free_disk = 0.0
    return {
        "gpu_name": gpu.get("name") or "",
        "vram_total_mb": total,
        "vram_used_mb": int(gpu.get("used_mb") or 0),
        "vram_others_mb": others,
        "vram_free_mb": max(0, total - others - 400),   # 留 400MB 余量给桌面/其它
        "ram_total_gb": float(mem.get("total_gb") or 0),
        "ram_used_gb": float(mem.get("used_gb") or 0),
        "cpu_threads": os.cpu_count() or 0,
        "disk_free_gb": round(free_disk, 1),
    }


PURPOSE_PROFILES = {
    "chat": {
        "max_tokens": 4096,
        "sampling": {"temp": "0.80", "top_p": "0.95", "top_k": "40", "min_p": "0.0",
                     "presence_penalty": "0.0", "frequency_penalty": "0.0",
                     "repeat_penalty": "1.05", "repeat_last_n": "64"},
    },
    "code": {
        "max_tokens": 8192,
        "sampling": {"temp": "0.25", "top_p": "0.90", "top_k": "20", "min_p": "0.0",
                     "presence_penalty": "0.0", "frequency_penalty": "0.0",
                     "repeat_penalty": "1.03", "repeat_last_n": "64"},
    },
    "longtext": {
        "max_tokens": 8192,
        "sampling": {"temp": "0.60", "top_p": "0.90", "top_k": "30", "min_p": "0.0",
                     "presence_penalty": "0.0", "frequency_penalty": "0.0",
                     "repeat_penalty": "1.05", "repeat_last_n": "128"},
    },
    "translate": {
        "max_tokens": 4096,
        "sampling": {"temp": "0.20", "top_p": "0.90", "top_k": "20", "min_p": "0.0",
                     "presence_penalty": "0.0", "frequency_penalty": "0.0",
                     "repeat_penalty": "1.03", "repeat_last_n": "64"},
    },
    "rp": {
        "max_tokens": 4096,
        "sampling": {"temp": "1.00", "top_p": "0.98", "top_k": "60", "min_p": "0.02",
                     "presence_penalty": "0.30", "frequency_penalty": "0.10",
                     "repeat_penalty": "1.08", "repeat_last_n": "128"},
    },
}
PURPOSE_ORDER = ("code", "translate", "longtext", "rp", "chat")


def load_bench() -> dict:
    try:
        data = json.loads(BENCH_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_bench(role: str, entry: dict) -> None:
    data = load_bench()
    data[role] = entry
    try:
        BENCH_FILE.parent.mkdir(parents=True, exist_ok=True)
        BENCH_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    except OSError:
        pass


def _extra_without_nmoe(text: str) -> str:
    return " ".join(t for t in str(text or "").split()
                    if not t.startswith("--n-cpu-moe") and not t.startswith("--cpu-moe"))


def recommend_card(payload: dict) -> dict:
    """根据硬件 + 问卷，给这张卡一套建议值（只算不写）。"""
    values = parse_conf()
    role = str(payload.get("model") or "").strip().lower() or cfg_get(values, "models", "active", "base")
    roles = all_roles(values)
    if role not in roles:
        raise ValueError(f"未知模型：{role}")
    info = build_models(values).get(role) or {}
    meta = gguf_meta(info.get("path") or "")
    cur = card_settings(values, role)
    ans = payload.get("answers") or {}

    purposes = [p for p in (ans.get("purposes") or ["chat"]) if p in PURPOSE_PROFILES] or ["chat"]
    purpose = next((p for p in PURPOSE_ORDER if p in purposes), "chat")
    profile = PURPOSE_PROFILES[purpose]
    quality = max(0, min(100, as_int(ans.get("quality"), 60)))
    ctx_per = max(2048, min(as_int(ans.get("ctx_per"), 32768), 262144))
    sessions = max(1, min(as_int(ans.get("sessions"), 1), 8))
    offload_ok = bool(ans.get("offload"))
    want_vision = bool(ans.get("vision"))
    want_web = bool(ans.get("web"))
    tools_level = str(ans.get("tools_level") or "read").strip().lower()
    if tools_level not in TOOL_LEVELS:
        tools_level = "read"

    notes = []
    ctx_train = int(meta.get("ctx_train") or 0)
    if ctx_train and ctx_per * sessions > ctx_train:
        ctx_per = max(2048, ctx_train // sessions)
        notes.append(f"模型训练上下文只有 {ctx_train}，每会话上下文收到 {ctx_per}")
    # llama.cpp 的 -c 是总量：每会话 × 并发
    ctx = ctx_per * sessions

    if quality >= 66:
        ctk, ctv = "q8_0", "q8_0"
    elif quality >= 33:
        ctk, ctv = "q8_0", "q4_0"
    else:
        ctk, ctv = "q4_0", "q4_0"

    hw = hardware_snapshot(exclude_role=role)
    if hw["vram_total_mb"] <= 0:
        # 探测不到 NVIDIA 显存（没独显 / 驱动没装 / nvidia-smi 不在 PATH）：
        # 不要瞎给一套更差的参数（以前会一路缩到 ngl=0、ctx=2048），保留当前值并说明
        keep = {
            "n_gpu_layers": str(info.get("ngl", "")),
            "ctx_size": str(info.get("ctx", "")),
            "parallel": str(cur["parallel"]),
            "cache_type_k": info.get("ctk") or "q8_0",
            "cache_type_v": info.get("ctv") or "q8_0",
            "flash_attn": "on" if cur["flash_attn"] else "off",
            "max_tokens": str(info.get("max_tokens", "")),
            "extra_args": cur.get("extra_args") or "",
            "vision": "true" if cur["vision"] else "false",
            "web": "true" if cur["web"] else "false",
            "tools_level": cur["tools_level"],
        }
        return {
            "role": role,
            "label": info.get("label") or role,
            "answers": {"purposes": purposes, "quality": quality, "ctx_per": ctx_per,
                        "sessions": sessions, "offload": offload_ok,
                        "vision": want_vision, "web": want_web, "tools_level": tools_level},
            "hardware": hw,
            "gguf": meta,
            "current": dict(keep),
            "proposed": keep,
            "budget": {"vram_total_mb": 0, "vram_others_mb": 0, "reserve_mb": 400,
                       "available_mb": 0, "weights_mb": 0, "weights_gpu_mb": 0,
                       "kv_mb": 0, "kv_gpu_mb": 0, "buffer_mb": 0, "mmproj_mb": 0,
                       "peak_mb": 0, "gpu_share": 1, "fits": False, "vram_fits": False},
            "estimate": {"tps": 0, "tps_src": "探测不到显存", "params_b": 0, "quality_tier": "未知"},
            "reasons": [],
            "notes": ["探测不到 NVIDIA 显存（nvidia-smi 不可用 / 没有可用的独显驱动），算不出预算。"
                      "已保留当前参数、不做改动；装好驱动后重试，或手动调 CPU 参数。"],
            "gpu_missing": True,
        }
    avail = hw["vram_free_mb"]
    weights_mb = (info.get("size") or 0) / (1024 * 1024)
    layers = int(meta.get("layers") or 0) or 99
    experts = int(meta.get("experts") or 0)

    mmproj_mb = 0.0
    vision = False
    if want_vision:
        if info.get("vision_ok") and info.get("mmproj"):
            p = resolve_path(info["mmproj"])
            mmproj_mb = image_size(p) / (1024 * 1024) if p.exists() else 0
            vision = True
            notes.append(f"视觉投影约占 {mmproj_mb:.0f} MiB 显存（{os.path.basename(info['mmproj'])}）")
        else:
            notes.append("这张卡没有可用的 mmproj，视觉已关闭：" + (info.get("vision_reason") or "未配置投影"))

    kv_total = kv_cache_mb(meta, ctx, ctk, ctv)

    def need_mb(ngl: int, nmoe: int) -> float:
        """GPU 侧占用：权重（按上卡比例）+ 对应层 KV + 计算缓冲 + 投影。"""
        share = 1.0
        if experts and nmoe:
            share = max(0.05, 1.0 - 0.9 * (nmoe / max(1, layers)))
        elif ngl < layers:
            share = max(0.02, ngl / layers)
        return weights_mb * share + kv_total * share + compute_buffer_mb(ctx) + mmproj_mb

    config: dict = {}
    while True:
        # MoE 优先「专家放 CPU」：注意力层全留 GPU 比砍 ngl 快得多
        if experts and offload_ok:
            for nmoe_try in range(1, layers + 1):
                if need_mb(layers, nmoe_try) <= avail:
                    config = {"ngl": layers, "nmoe": nmoe_try}
                    break
        if not config:
            for ngl_try in range(layers, -1, -1):
                if need_mb(ngl_try, 0) <= avail:
                    config = {"ngl": ngl_try, "nmoe": 0}
                    break
        if config:
            break
        if ctx_per > 2048:
            ctx_per //= 2
            ctx = ctx_per * sessions
            kv_total = kv_cache_mb(meta, ctx, ctk, ctv)
            notes.append(f"显存放不下，每会话上下文缩到 {ctx_per}")
            continue
        config = {"ngl": 0, "nmoe": 0}
        break

    ngl, nmoe = config["ngl"], config["nmoe"]
    # GPU 份额：砍 ngl 时按层数比例；MoE 下把专家放 CPU 后只剩注意力/输出层
    if experts and nmoe:
        gpu_share = max(0.05, 1.0 - 0.9 * (nmoe / max(1, layers)))
    elif ngl < layers:
        gpu_share = max(0.02, ngl / layers)
    else:
        gpu_share = 1.0
    if nmoe and experts:
        notes.append(f"专家层放 CPU（--n-cpu-moe {nmoe}/{layers}）：显存换速度，注意力层仍全在 GPU")
    if ngl < layers and not nmoe:
        notes.append(f"显存只够 {ngl}/{layers} 层上 GPU，其余走 CPU")
    if not offload_ok and ngl < layers:
        notes.append("按「必须全上显存」放不下：最多只能 %d/%d 层。建议允许溢出到内存，或换更小的量化"
                     % (ngl, layers))

    if want_web and not web_cfg(values)["enabled"]:
        notes.append("全局联网默认是关的；这张卡会单独打开（全局只是默认值，卡上写了就按卡走）")

    extra = _extra_without_nmoe(cur.get("extra_args") or "")
    if nmoe:
        extra = (extra + f" --n-cpu-moe {nmoe}").strip()

    # 速度：优先用这张卡实测过的 tok/s（同量化、同 ctx 档）
    bench = load_bench().get(role) or {}
    weights_gb = max(0.1, weights_mb / 1024)
    tps_src = ""
    tps = 0.0
    if bench.get("tps") and abs(int(bench.get("ctx") or 0) - ctx) <= max(4096, ctx // 4):
        tps, tps_src = float(bench["tps"]), "实测（近似配置）"
    else:
        bw = 320.0 if "5060" in (hw["gpu_name"] or "") else 300.0
        eff = 0.85 if (ngl >= layers and not nmoe) else 0.5
        tps = round(bw / weights_gb * eff, 1)
        tps_src = "按带宽粗估"
        if nmoe:
            tps = round(tps * 0.55, 1)
            tps_src += "（含专家下 CPU）"

    # 质量档：参数量 × 量化（经验值）
    qtext = str(info.get("quant") or "").lower()
    bpp = 0.58
    for pref, v in QUANT_BPP:
        if pref in qtext:
            bpp = v
            break
    params_b = (weights_mb * 1024 * 1024) / (bpp * 1e9) if weights_mb else 0
    if params_b >= 30:
        tier = "高"
    elif params_b >= 10:
        tier = "中高"
    elif params_b >= 4:
        tier = "中"
    elif params_b > 0:
        tier = "低"
    else:
        tier = "未知"

    peak = need_mb(ngl, nmoe)
    vram_fits = bool(avail <= 0 or peak <= avail)
    # 「必须全上显存」时，光 vram 装得下不算数，得真的每层都在 GPU 上
    fits = bool(vram_fits and (offload_ok or ngl >= layers))

    proposed = {
        "n_gpu_layers": str(ngl),
        "ctx_size": str(ctx),
        "parallel": str(sessions),
        "cache_type_k": ctk,
        "cache_type_v": ctv,
        "flash_attn": "on",
        "max_tokens": str(profile["max_tokens"]),
        "extra_args": extra,
        "vision": "true" if vision else "false",
        "web": "true" if want_web else "false",
        "tools_level": tools_level,
    }
    proposed.update(profile["sampling"])

    reasons = [
        f"用途：{'/'.join(purposes)} → 采样偏向「{purpose}」，max_tokens {profile['max_tokens']}",
        f"每会话 {ctx_per} × 并发 {sessions} = 总上下文 {ctx}（llama.cpp 的 -c 是总量）",
        f"质量 {quality}% → KV 量化 {ctk}/{ctv}",
    ]
    if hw["vram_others_mb"]:
        reasons.append(f"已扣除其它常驻实例占用的 {hw['vram_others_mb']} MiB")

    return {
        "role": role,
        "label": info.get("label") or role,
        "answers": {"purposes": purposes, "quality": quality, "ctx_per": ctx_per,
                    "sessions": sessions, "offload": offload_ok,
                    "vision": vision, "web": want_web, "tools_level": tools_level},
        "hardware": hw,
        "gguf": meta,
        "current": {
            "n_gpu_layers": str(info.get("ngl")),
            "ctx_size": str(info.get("ctx")),
            "parallel": str(cur["parallel"]),
            "cache_type_k": info.get("ctk"),
            "cache_type_v": info.get("ctv"),
            "flash_attn": "on" if cur["flash_attn"] else "off",
            "max_tokens": str(info.get("max_tokens")),
            "extra_args": cur.get("extra_args") or "",
            "vision": "true" if cur["vision"] else "false",
            "web": "true" if cur["web"] else "false",
            "tools_level": cur["tools_level"],
            **{k: (info.get("sampling") or {}).get(k, "") for k in SAMPLING_KEYS},
        },
        "proposed": proposed,
        "budget": {
            "vram_total_mb": hw["vram_total_mb"],
            "vram_others_mb": hw["vram_others_mb"],
            "reserve_mb": 400,
            "available_mb": round(avail),
            "weights_mb": round(weights_mb),
            "weights_gpu_mb": round(weights_mb * gpu_share),
            "kv_mb": round(kv_total),
            "kv_gpu_mb": round(kv_total * gpu_share),
            "buffer_mb": round(compute_buffer_mb(ctx)),
            "mmproj_mb": round(mmproj_mb),
            "peak_mb": round(peak),
            "gpu_share": round(gpu_share, 3),
            "fits": fits,
            "vram_fits": vram_fits,
        },
        "estimate": {"tps": tps, "tps_src": tps_src,
                     "params_b": round(params_b, 1), "quality_tier": tier},
        "reasons": reasons,
        "notes": notes,
    }


def apply_recommend(payload: dict) -> dict:
    """把建议值写回这张卡（只写配置，不重启）。"""
    values = parse_conf()
    role = str(payload.get("model") or "").strip().lower()
    roles = all_roles(values)
    if role not in roles:
        raise ValueError(f"未知模型：{role}")
    section = "gpu" if role == "base" else role
    p = payload.get("apply") or {}
    if not isinstance(p, dict):
        raise ValueError("apply 必须是对象")

    def _int(key, lo, hi):
        v = as_int(p.get(key), lo)
        return max(lo, min(hi, v))

    ngl = _int("n_gpu_layers", 0, 256)
    ctx = _int("ctx_size", 512, 1048576)
    parallel = _int("parallel", 1, 16)
    max_tokens = _int("max_tokens", 16, 32768)
    ctk = str(p.get("cache_type_k") or "q8_0").lower()
    ctv = str(p.get("cache_type_v") or "q8_0").lower()
    if ctk not in CACHE_TYPES or ctv not in CACHE_TYPES:
        raise ValueError("KV cache 类型不支持")
    fa = "on" if str(p.get("flash_attn") or "on").lower() in ("on", "true", "1", "yes") else "off"
    vision = "true" if str(p.get("vision") or "false").lower() in ("true", "1", "yes", "on") else "false"
    web = "true" if str(p.get("web") or "false").lower() in ("true", "1", "yes", "on") else "false"
    tools_level = str(p.get("tools_level") or "off").lower()
    if tools_level not in TOOL_LEVELS:
        tools_level = "off"
    if vision == "true" and not (build_models(values).get(role) or {}).get("vision_ok"):
        raise ValueError("这张卡没有可用的 mmproj，不能开视觉")

    updates = {section: {
        "n_gpu_layers": str(ngl),
        "ctx_size": str(ctx),
        "cache_type_k": ctk,
        "cache_type_v": ctv,
        "flash_attn": fa,
        "max_tokens": str(max_tokens),
        "parallel": str(parallel),
        "vision": vision,
        "web": web,
        "tools_level": tools_level,
        "extra_args": str(p.get("extra_args") or "").replace("\n", " ").strip(),
    }}
    for key in SAMPLING_KEYS:
        raw = p.get(key)
        if raw in (None, ""):
            continue
        try:
            float(str(raw))
        except ValueError:
            raise ValueError(f"采样参数 {key} 不是数字：{raw}") from None
        updates[section][key] = str(raw).strip()
    backup_conf()
    update_conf(updates)
    log(f"recommend applied: {role} ngl={ngl} ctx={ctx} parallel={parallel} kv={ctk}/{ctv} ")
    return {"ok": True, "role": role, "written": updates[section]}


def build_state() -> dict:
    values = parse_conf()
    if not values:
        raise FileNotFoundError(f"找不到配置文件: {CONF}")

    port = server_port(values)
    alive = health(port)
    loaded = loaded_model(port) if alive else None

    pid = 0
    try:
        pid = int(PID_FILE.read_text(encoding="utf-8-sig").strip())
    except (OSError, ValueError):
        pid = 0

    uptime = 0
    try:
        uptime = int(time.time() - PID_FILE.stat().st_mtime)
    except OSError:
        pass

    models_all = build_models(values)
    # 所有槽位都给前端：没有模型文件的槽位由前端显示成「空卡槽」，
    # 这样新用户/没下载模型时页面不会空着，也看得出该往哪配。
    models = models_all
    active = cfg_get(values, "models", "active", "base").lower()
    if models and active not in models:
        active = next(iter(models))

    roles = {m["path"] for m in models_all.values() if m["path"]}
    others = []
    models_dir = ROOT / "models"
    if models_dir.is_dir():
        for item in sorted(models_dir.glob("*.gguf")):
            if str(item) in roles:
                continue
            others.append({"name": item.name, "size": image_size(item)})

    return {
        "root": str(ROOT),
        "conf": str(CONF),
        "chat": chat_cfg(values),
        "web": {**web_cfg(values), "engines": local_tools.engine_status()},

        "server": {
            "host": cfg_get(values, "server", "host", "127.0.0.1"),
            "port": port,
            "base": f"http://127.0.0.1:{port}",
        },
        "running": alive,
        "pid": pid,
        "pid_alive": pid_alive(pid),
        "uptime": uptime,
        "loaded": loaded,
        "gpu": gpu_info(),
        "memory": memory_info(pid),
        "active": active,
        "models": models,
        "pool": {**pool_cfg(values), "instances": pool_instance_info(values)},
        "other_files": others,
        "platform": "win" if IS_WIN else "linux",
        "settings": {
            "threads": as_int(cfg_get(values, "server", "threads", "8"), 8),
            "parallel": as_int(cfg_get(values, "server", "parallel", "1"), 1),
            "flash_attn": cfg_get(values, "gpu", "flash_attn", "on").lower() in ("on", "true", "1", "yes"),
            "vision": cfg_get(values, "vision", "enabled", "false").lower() == "true",
        },
        "job": JOB.snapshot(),
        "last_eval": last_eval(),
        "keepalive": keepalive_state(),
        "cache_types": sorted(CACHE_TYPES),
        "sampling": {k: cfg_get(values, "sampling", k, "") for k in SAMPLING_KEYS},
    }

# --------------------------------------------------------------------------
# 后台任务（启动/重启 llama-server）
# --------------------------------------------------------------------------
class JobRunner:
    def __init__(self):
        self._lock = threading.Lock()
        self._reset()

    def _reset(self):
        self.running = False
        self.kind = None
        self.started = 0.0
        self.finished = 0.0
        self.output: list[str] = []
        self.ok = None
        self.code = None
        self.steps: list[list[str]] = []

    def start(self, kind: str, args: list[str] | None = None,
              steps: list[list[str]] | None = None) -> bool:
        """起一个后台任务。

        ``steps`` 给了就按顺序跑（常驻模式要「停 A 起 A 停 B 起 B」），
        否则按 ``kind`` 走原来的单命令逻辑。
        """
        with self._lock:
            if self.running:
                return False
            self._reset()
            self.running = True
            self.kind = kind
            self.steps = [list(x) for x in (steps or [])]
            self.started = time.time()
        threading.Thread(target=self._run, args=(list(args or []),), daemon=True).start()
        return True

    def _append(self, line: str) -> None:
        with self._lock:
            self.output.append(line)
            if len(self.output) > 400:
                del self.output[:100]

    def _plan(self, args: list[str]) -> list[list[str]]:
        role = ""
        if args:
            # 切换时传进来的是「槽位名」（可能带 - 前缀），不再只认三个固定值
            cand = str(args[0]).strip().lstrip("-").lower()
            if cand in ROLE_ARG_MAP:
                cand = ROLE_ARG_MAP[cand]
            if cand == "base" or cand in ("qwen36", "deepseek") or ROLE_KEY_RE.match(cand):
                role = cand
        if self.kind == "apply":
            self._append(f"[panel] 切换模型 -> {role or '(未指定)'}")
            return [control_cmd("switch", role)]
        if self.kind == "restart":
            return [control_cmd("restart")]
        if self.kind == "stop":
            return [control_cmd("stop")]
        return [control_cmd("start")]

    def _run(self, args: list[str]) -> None:
        steps = self.steps or self._plan(args)
        code = 0
        for index, command in enumerate(steps):
            if len(steps) > 1:
                self._append(f"[panel] ({index + 1}/{len(steps)}) 执行: " + " ".join(command))
            else:
                self._append("[panel] 执行: " + " ".join(command))
            code = self._exec(command)
            if code != 0:
                if len(steps) > 1:
                    self._append(f"[panel] 第 {index + 1} 步失败（退出码 {code}），后面的步骤跳过")
                break
        with self._lock:
            self.running = False
            self.code = code
            self.ok = code == 0
            self.finished = time.time()

    def _exec(self, command: list[str]) -> int:
        # 输出重定向到文件而不是管道：llama-server 是 Start-Process 拉起的
        # 孙进程，会继承 stdout 句柄，用 PIPE 时父进程退出后 read() 永远等不到
        # EOF（实测任务卡死 3 分钟以上）。文件轮询没有这个继承问题。
        out_file = PANEL_DIR / ".job-output.log"
        try:
            out_file.unlink(missing_ok=True)
        except OSError:
            pass

        try:
            with open(out_file, "wb") as handle:
                proc = subprocess.Popen(
                    command, cwd=str(SCRIPTS),
                    stdout=handle, stderr=subprocess.STDOUT,
                    creationflags=CREATE_NO_WINDOW,
                )
        except Exception as exc:  # noqa: BLE001
            self._append(f"[panel] 启动失败: {exc}")
            return -1

        pos = 0
        buffer = ""
        deadline = time.time() + JOB_TIMEOUT
        code = None

        def drain() -> None:
            nonlocal pos, buffer
            try:
                with open(out_file, "rb") as handle:
                    handle.seek(pos)
                    chunk = handle.read()
                    pos = handle.tell()
            except OSError:
                return
            if not chunk:
                return
            buffer += decode_bytes(chunk)
            parts = buffer.split("\n")
            buffer = parts.pop()
            for line in parts:
                self._append(line.rstrip("\r"))

        while True:
            time.sleep(0.4)
            drain()
            code = proc.poll()
            if code is not None:
                time.sleep(0.2)
                drain()
                if buffer.strip():
                    self._append(buffer.strip())
                    buffer = ""
                break
            if time.time() > deadline:
                proc.kill()
                code = -1
                self._append("[panel] 超时，已终止启动进程")
                break

        try:
            out_file.unlink(missing_ok=True)
        except OSError:
            pass
        return code

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "running": self.running,
                "kind": self.kind,
                "started": self.started,
                "finished": self.finished,
                "ok": self.ok,
                "code": self.code,
                "elapsed": round((time.time() if self.running else self.finished) - self.started, 1)
                if self.started else 0,
                "output": self.output[-40:],
            }

JOB = JobRunner()

# --------------------------------------------------------------------------
# HTTP 服务
# --------------------------------------------------------------------------
PANEL_PORT = 8090
SERVER: ThreadingHTTPServer | None = None

class Handler(BaseHTTPRequestHandler):
    server_version = "llama-panel/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # 安静一点
        return

    # ---- 输出 ----
    def _send(self, status: int, body: bytes, content_type: str):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, payload, status: int = 200):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send(status, body, "application/json; charset=utf-8")

    def _error(self, message: str, status: int = 400):
        self._json({"error": message}, status)

    # ---- 路由 ----
    def _guard(self) -> bool:
        """所有请求的统一入口校验：Host 必须是本机回环，Origin 必须同源。

        防 DNS 重绑定：恶意站点把自己的域名解析到 127.0.0.1 时，
        浏览器发出的 Host 仍是 evil.com:8090，这里直接拒绝。
        """
        host = (self.headers.get("Host") or "").strip().lower()
        port = PANEL_PORT
        allowed_hosts = {
            f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}",
            "127.0.0.1", "localhost", "[::1]",
        }
        if BIND_HOST not in ("127.0.0.1", "localhost", "::1", ""):
            allowed_hosts.add(f"{BIND_HOST}:{port}")
            allowed_hosts.add(BIND_HOST)
        if host and host not in allowed_hosts:
            self._error("host not allowed", 403)
            return False
        origin = (self.headers.get("Origin") or "").strip().lower()
        allowed_origins = {f"http://127.0.0.1:{port}", f"http://localhost:{port}",
                           f"http://[::1]:{port}"}
        if BIND_HOST not in ("127.0.0.1", "localhost", "::1", ""):
            allowed_origins.add(f"http://{BIND_HOST}:{port}")
        if origin and origin not in allowed_origins:
            self._error("origin not allowed", 403)
            return False
        return True

    def do_GET(self):
        if not self._guard():
            return
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        query = urllib.parse.parse_qs(parsed.query)

        if path in ("/", "/index.html"):
            try:
                body = UI_FILE.read_bytes()
            except OSError:
                return self._error("ui.html 缺失", 500)
            return self._send(200, body, "text/html; charset=utf-8")
        if path in ("/chat", "/chat.html"):
            try:
                body = (ROOT / "web" / "chat.html").read_bytes()
            except OSError:
                return self._error("web\\chat.html 缺失", 500)
            return self._send(200, body, "text/html; charset=utf-8")
        if path == "/favicon.ico":
            return self._send(204, b"", "image/x-icon")

        try:
            if path == "/api/state":
                return self._json(build_state())
            if path == "/api/job":
                return self._json(JOB.snapshot())
            if path == "/api/logs":
                which = (query.get("file") or ["err"])[0]
                lines = max(20, min(1000, as_int((query.get("lines") or ["240"])[0], 240)))
                mapping = {
                    "err": LOGS / "llama-server.err.log",
                    "server": LOGS / "llama-server.log",
                    "guard": LOGS / "guard.log",
                }
                target = mapping.get(which, mapping["err"])
                text = tail_text(target)
                tail = text.splitlines()[-lines:]
                return self._json({"file": str(target), "exists": target.exists(), "lines": tail})
            if path == "/api/fs/attach":
                try:
                    return self._json(fs_attach(str((query.get("path") or [""])[0])))
                except (ValueError, FileNotFoundError, PermissionError) as exc:
                    return self._error(str(exc), 400)
            if path == "/api/sessions":
                data = load_sessions()
                if data is None:
                    return self._json({"exists": False, "data": None, "file": str(SESS_FILE)})
                return self._json({"exists": True, "data": data, "file": str(SESS_FILE)})
            if path == "/api/models/scan":
                return self._json(scan_models(parse_conf()))
            if path == "/api/trust/suggest":
                role = str((query.get("model") or [""])[0]).strip().lower()
                file_rel = str((query.get("file") or [""])[0]).strip()
                if file_rel:
                    if not file_rel.lower().endswith(".gguf"):
                        return self._error("file 必须是 .gguf 文件", 400)
                    return self._json({"ok": True, "file": file_rel, **trust_from_file(file_rel)})
                values = parse_conf()
                if role not in all_roles(values):
                    return self._error(f"未知模型：{role}", 400)
                return self._json({"ok": True, "role": role, **trust_suggestion(values, role)})
            if path == "/api/skins":
                target = SKIN_DIR / "skins.json"
                if not target.exists():
                    return self._json({"version": 0, "default": "night", "models": {}, "skins": {}})
                try:
                    return self._json(json.loads(target.read_text(encoding="utf-8")))
                except ValueError as exc:
                    return self._error(f"skins.json 解析失败: {exc}", 500)
            if path.startswith("/vendor/"):
                rel = urllib.parse.unquote(path[len("/vendor/"):])
                try:
                    target = vendor_file(rel)
                except PermissionError as exc:
                    return self._error(str(exc), 403)
                if not target.is_file():
                    return self._error("not found", 404)
                ctype = VENDOR_MIME.get(target.suffix.lower(), "application/octet-stream")
                return self._send(200, target.read_bytes(), ctype)
            if path.startswith("/skins/"):
                rel = urllib.parse.unquote(path[len("/skins/"):])
                try:
                    target = skin_file(rel)
                except PermissionError as exc:
                    return self._error(str(exc), 403)
                if not target.is_file():
                    return self._error("not found", 404)
                ctype = SKIN_MIME.get(target.suffix.lower(), "application/octet-stream")
                return self._send(200, target.read_bytes(), ctype)
            if path == "/api/tools":
                return self._json(tools_state())
            if path == "/api/fs":
                target = (query.get("path") or [""])[0]
                try:
                    return self._json(fs_list(target))
                except Exception as exc:  # noqa: BLE001
                    return self._json({"path": target, "entries": [], "roots": [], "error": str(exc)}, 400)
            return self._error("not found", 404)
        except FileNotFoundError as exc:
            return self._error(str(exc), 500)
        except Exception as exc:  # noqa: BLE001
            return self._error(f"{type(exc).__name__}: {exc}", 500)

    def do_POST(self):
        if not self._guard():
            return
        path = urllib.parse.urlparse(self.path).path

        try:
            length = int(self.headers.get("Content-Length") or 0)
            limit = MAX_BODY_SESSIONS if path == "/api/sessions" else MAX_BODY
            if length > limit:
                # 必须把 body 读完，否则同一条 keep-alive 连接上的后续请求会错位
                remaining = length
                while remaining > 0:
                    chunk = self.rfile.read(min(65536, remaining))
                    if not chunk:
                        break
                    remaining -= len(chunk)
                return self._error(f"body too large（上限 {limit // 1024} KB）", 413)
            payload = json.loads(self.rfile.read(length) or b"{}") if length else {}
        except Exception:  # noqa: BLE001
            return self._error("invalid json", 400)

        try:
            if path == "/api/open-app":
                if not IS_WIN:
                    url = f"http://127.0.0.1:{PANEL_PORT}/chat"
                    try:
                        subprocess.Popen(["xdg-open", url], close_fds=True)
                    except Exception as exc:  # noqa: BLE001
                        return self._error(f"打开浏览器失败：{exc}", 500)
                    return self._json({"ok": True, "started": True, "file": url})
                exe = str(APP_EXE)
                if not APP_EXE.exists():
                    return self._error("找不到 chat-app\\llama-chat.exe", 500)
                try:
                    out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq llama-chat.exe", "/NH"],
                                         capture_output=True, timeout=8, creationflags=CREATE_NO_WINDOW)
                    running = b"llama-chat.exe" in (out.stdout or b"")
                except Exception:
                    running = False
                if not running:
                    subprocess.Popen([exe], cwd=str(APP_EXE.parent), close_fds=True)
                return self._json({"ok": True, "started": not running, "file": exe})
            if path == "/api/sessions":
                if not isinstance(payload, dict) or not isinstance(payload.get("workspaces"), list):
                    return self._error("会话数据格式不对：需要 {workspaces: [...]}", 400)
                size = save_sessions(payload)
                return self._json({"ok": True, "bytes": size, "file": str(SESS_FILE)})
            if path == "/api/reveal":
                raw = str(payload.get("path") or "").strip()
                if not raw:
                    return self._error("缺少 path", 400)
                target = Path(raw)
                if not target.is_file():
                    return self._error("文件不存在：" + raw, 404)
                st = tools_state()
                try:
                    target.resolve().relative_to(Path(st["workspace"]).resolve())
                except Exception:  # noqa: BLE001
                    return self._error("只允许打开工作区内的文件", 403)
                try:
                    if IS_WIN:
                        subprocess.Popen(["explorer.exe", "/select," + str(target)], close_fds=True)
                    else:
                        subprocess.Popen(["xdg-open", str(target.parent)], close_fds=True)
                except Exception as exc:  # noqa: BLE001
                    return self._error(f"打开文件管理器失败：{exc}", 500)
                log(f"reveal {target}")
                return self._json({"ok": True, "path": str(target)})
            if path == "/api/models/scan":
                return self._json(scan_models(parse_conf()))
            if path == "/api/models/remove":
                key = str(payload.get("key") or "").strip().lower()
                values = parse_conf()
                roles = all_roles(values)
                if key not in roles:
                    return self._error(f"没有这个槽位：{key}", 400)
                if roles[key].get("builtin"):
                    return self._error("内置槽位不能删除（可以把模型文件换掉）", 400)
                if key in RESERVED_SECTIONS:
                    return self._error("保留段名不能删除", 400)
                try:
                    conf_delete({"model": [key], "server": ["alias_" + key]}, [key])
                except Exception as exc:  # noqa: BLE001
                    return self._error(f"删除失败：{exc}", 500)
                if cfg_get(parse_conf(), "models", "active", "base").lower() == key:
                    conf_set_active("base")
                log(f"model card removed: {key}")
                return self._json({"ok": True, "removed": key,
                                   "roles": list(all_roles(parse_conf()).keys())})
            if path == "/api/pool":
                values = parse_conf()
                old = pool_cfg(values)
                old_map = pool_port_map(values)      # 旧集合的端口：删角色时要按它停实例
                models = list(old["models"])
                port_base = old["port_base"]
                reassign = False
                updates = {"pool": {}}
                changed = False
                if "enabled" in payload:
                    updates["pool"]["enabled"] = "true" if payload.get("enabled") else "false"
                    changed = True
                if "models" in payload and isinstance(payload.get("models"), list):
                    known = all_roles(values)
                    clean = []
                    for item in payload["models"]:
                        role = str(item).strip().lower()
                        if role in known and role not in clean:
                            clean.append(role)
                    models = clean
                    changed = True
                if "port_base" in payload:
                    port_base = max(1024, min(as_int(payload.get("port_base"), POOL_PORT_BASE), 65000))
                    reassign = port_base != old["port_base"]
                    changed = True
                if not changed:
                    return self._error("缺少参数", 400)
                running = [role for role in old["models"]
                           if old_map.get(role) and health(old_map[role])]
                if reassign and running:
                    return self._error(
                        "还有 " + str(len(running)) + " 个常驻实例在跑（" + "、".join(running) +
                        "），改端口起点前先「停止全部实例」，否则旧端口上的实例会变成孤儿。", 409)
                new_map = plan_pool_ports(values, models, port_base, reassign=reassign)
                # 从集合里删掉的角色：先按旧端口停掉实例，再删端口映射
                for role in [r for r in old["models"] if r not in models]:
                    port = old_map.get(role)
                    if port and health(port):
                        stop_pool_instance(port)
                        log(f"pool role removed: {role} stopped on :{port}")
                if models != old["models"]:
                    updates["pool"]["models"] = ",".join(models)
                if reassign:
                    updates["pool"]["port_base"] = str(port_base)
                # 端口映射固定落盘：增删集合都不再让老角色换端口
                updates["pool"]["ports"] = pool_ports_text(new_map)
                was_enabled = old["enabled"]
                backup_conf()
                try:
                    update_conf(updates)
                except ValueError as exc:
                    return self._error(str(exc), 400)
                now = pool_cfg(parse_conf())
                notice = ""
                # 开关切换时腾显存：开 → 停单实例；关 → 停所有实例，再把单实例拉回来
                if now["enabled"] and not was_enabled:
                    try:
                        subprocess.run(control_cmd("stop"), cwd=str(SCRIPTS),
                                       capture_output=True, timeout=120,
                                       creationflags=CREATE_NO_WINDOW)
                        log("pool enabled: single instance stopped")
                    except Exception as exc:  # noqa: BLE001
                        log(f"pool enable: stop main failed: {exc}")
                    notice = "已开启多模型常驻，8080 单实例已停止；勾选要常驻的模型逐个启动。"
                if was_enabled and not now["enabled"]:
                    for port in pool_port_map(parse_conf()).values():
                        stop_pool_instance(port)
                    log("pool disabled: instances stopped")
                    # 回到单实例模式：把 8080 拉起来，否则「关掉常驻」等于什么都不跑
                    if JOB.start("pool-off", steps=[control_cmd("start")]):
                        notice = "已关闭多模型常驻，实例已停止，正在恢复单实例 8080（约 20~40 秒）。"
                    else:
                        notice = "已关闭多模型常驻，实例已停止；单实例启动任务被占用，请手动点「重启」。"
                        log("pool disabled: single-instance start skipped (job busy)")
                elif now["enabled"] and was_enabled and models != old["models"]:
                    removed = [r for r in old["models"] if r not in models]
                    if removed:
                        notice = "已从常驻集合移除：" + "、".join(removed) + "（实例已停止）"
                log(f"pool config updated: {updates['pool']}")
                data = pool_cfg(parse_conf())
                data["instances"] = pool_instance_info(parse_conf())
                if notice:
                    data["message"] = notice
                return self._json(data)

            if path == "/api/pool/instance":
                role = str(payload.get("role") or "").strip().lower()
                action = str(payload.get("action") or "start").strip().lower()
                if action not in ("start", "stop"):
                    return self._error("action 只能是 start / stop", 400)
                try:
                    command = pool_instance_cmd(role, action)
                except ValueError as exc:
                    return self._error(str(exc), 400)
                if action == "start":
                    values_now = parse_conf()
                    port = pool_port_map(values_now).get(role) or 0
                    info_now = pool_instance_info(values_now).get(role) or {}
                    if info_now.get("running"):
                        return self._json({"ok": True, "role": role, "action": action,
                                           "output": "该实例已在运行，无需重复启动",
                                           "instances": pool_instance_info(values_now)})
                    if port and port_in_use(port):
                        owner = port_owner_hint(port) or "未知程序"
                        return self._error(
                            f"端口 {port} 已被占用：{owner}。请先停掉它，或在配置里给 [pool] 换一个 port_base。", 409)
                before_gpu = (gpu_info(force=True) or {}).get("used_mb") or 0
                before_ram = (memory_info(0) or {}).get("used_gb") or 0
                log(f"pool instance {action}: {role} -> {' '.join(command[-3:])}")
                # 输出重定向到文件而不是管道：llama-server 是被 Start-Process 拉起的孙进程，
                # 会继承 stdout 句柄，用 PIPE 时父进程退出后 read() 等不到 EOF（实测卡 170s 且实例被拖死）
                # 每个 role 一个日志文件：llama-server 会继承这个句柄，
                # 共用同一个文件时下一次 open 会 WinError 32
                out_file = PANEL_DIR / f".pool-instance-{role}.log"
                try:
                    if out_file.exists():
                        out_file.unlink()
                    # DETACHED_PROCESS | CREATE_BREAKAWAY_FROM_JOB：
                    # 面板被重启/杀掉时，实例不能跟着一起被带走
                    def _launch(extra_flags: int):
                        with open(out_file, "wb") as handle:
                            return subprocess.run(command, cwd=str(SCRIPTS), stdout=handle,
                                                  stderr=subprocess.STDOUT, timeout=280,
                                                  creationflags=CREATE_NO_WINDOW | extra_flags)

                    try:
                        # 尽量脱离面板所在的 job，否则面板重启会把实例一起带走
                        done = _launch(0x00000008 | 0x01000000) if IS_WIN else _launch(0)
                    except OSError:
                        done = _launch(0)
                except subprocess.TimeoutExpired:
                    return self._error("启动超时（280 秒），去看 logs 里对应实例的日志", 504)
                try:
                    text = out_file.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    text = ""
                # 先算成功与否，后面的实测回填要用它（此前误写成先判后赋值，
                # 触发 UnboundLocalError，接口一律 500，实测数据也写不进缓存）
                ok = done.returncode == 0
                if ok and action == "start":
                    # 用「启动前后总量差值」作为实测占用（WDDM 下拿不到每进程显存）
                    after_v = (gpu_info(force=True) or {}).get("used_mb") or 0
                    after_r = (memory_info(0) or {}).get("used_gb") or 0
                    dv = after_v - before_gpu
                    dr = int(round((after_r - before_ram) * 1024))
                    cache = load_vram_cache()
                    entry = cache.get(str(port))
                    if not isinstance(entry, dict):
                        entry = {"vram": int(entry or 0)}
                    if dv > 0:
                        entry["vram"] = int(dv)
                    if dr > 0:
                        entry["ram"] = int(dr)
                    cache[str(port)] = entry
                    save_vram_cache(cache)
                    log(f"pool usage measured: {role} vram+{dv} MiB ram+{dr} MiB")
                return self._json({"ok": ok, "role": role, "action": action,
                                   "output": text[-2000:],
                                   "instances": pool_instance_info(parse_conf())})

            if path == "/api/models/new":
                key = str(payload.get("key") or "").strip().lower()
                rel = str(payload.get("file") or "").strip()
                label = str(payload.get("label") or "").strip()[:40]
                ctx = as_int(payload.get("ctx"), 32768)
                ngl = as_int(payload.get("ngl"), 99)
                if not ROLE_KEY_RE.match(key):
                    suggestion = re.sub(r"[^a-z0-9_]+", "_", key.lower()).strip("_")[:32] or "my_model"
                    return self._error(
                        f"槽位名不合法：\"{key}\"。只能用 a-z、0-9、下划线，2-32 字符"
                        f"（不要大写、空格、点、横线）。建议改用：{suggestion}", 400)
                values = parse_conf()
                if key in RESERVED_SECTIONS:
                    return self._error(f"「{key}」是保留段名，不能当槽位名", 400)
                if key in all_roles(values):
                    return self._error(f"槽位已存在：{key}", 400)
                mm_rel_in = str(payload.get("mmproj") or "").strip()
                if not rel:
                    return self._error("请选择模型文件", 400)
                target = resolve_path(rel)
                if not target.is_file() or target.suffix.lower() != ".gguf":
                    return self._error("模型文件不存在或不是 .gguf：" + rel, 400)
                low = target.name.lower()
                if "mmproj" in low or "projector" in low:
                    return self._error("这是视觉投影文件，不能当主模型", 400)
                norm = str(rel).replace("/", os.sep).replace("\\", os.sep)
                # 信任等级：没传就按模型能力自动判定（建卡时前端也会显示这个值）
                suggestion = trust_from_file(rel)
                trust_level = str(payload.get("trust") or "").strip().lower()
                if trust_level not in TRUST_LEVELS:
                    trust_level = suggestion["level"]
                updates = {
                    "model": {key: norm},
                    "server": {"alias_" + key: label or key},
                    key: {
                        "ctx_size": str(max(1024, min(ctx, 1048576))),
                        "n_gpu_layers": str(max(0, min(ngl, 256))),
                        "cache_type_k": "q4_0",
                        "cache_type_v": "q4_0",
                        "flash_attn": "on",
                        "trust": trust_level,
                    },
                }
                if trust_level == "custom":
                    ask = str(payload.get("trust_ask") or "kind").strip().lower()
                    if ask not in TRUST_ASK_MODES:
                        ask = "kind"
                    updates[key]["trust_ask"] = ask
                    updates[key]["trust_steps"] = str(max(1, min(50, as_int(payload.get("trust_steps"), 8))))
                if mm_rel_in:
                    mm_target = resolve_path(mm_rel_in)
                    if not mm_target.is_file():
                        return self._error("投影文件不存在：" + mm_rel_in, 400)
                    mm_norm = str(mm_rel_in).replace("/", os.sep).replace("\\", os.sep)
                    updates[key]["mmproj"] = mm_norm
                    if not mmproj_matches(str(rel), mm_rel_in):
                        log(f"WARN mmproj mismatch for {key}: {mm_rel_in}")
                backup_conf()
                try:
                    update_conf(updates)
                except ValueError as exc:
                    return self._error(str(exc), 400)
                log(f"model card created: {key} <- {norm}")
                return self._json({"ok": True, "key": key, "trust": trust_level,
                                   "suggestion": suggestion,
                                   "roles": list(all_roles(parse_conf()).keys())})
            if path == "/api/models/assign":
                role = str(payload.get("role") or "").strip().lower()
                rel = str(payload.get("rel") or "").strip()
                mm_rel = str(payload.get("mmproj") or "").strip()
                if role not in all_roles(parse_conf()):
                    return self._error(f"未知模型槽位：{role}", 400)
                if not rel and not mm_rel:
                    return self._error("缺少文件", 400)
                updates = {}
                _ri = all_roles(parse_conf()).get(role) or {}
                if rel:
                    target = resolve_path(rel)
                    if not target.exists() or target.suffix.lower() != ".gguf":
                        return self._error("文件不存在或不是 .gguf：" + rel, 400)
                    if "mmproj" in target.name.lower() or "projector" in target.name.lower():
                        return self._error("这是视觉投影文件，不能当主模型", 400)
                    updates["model"] = {_ri.get("file_key", role):
                                        rel.replace("/", os.sep).replace("\\", os.sep)}
                if mm_rel:
                    mm_target = resolve_path(mm_rel)
                    if not mm_target.exists():
                        return self._error("投影文件不存在：" + mm_rel, 400)
                    section = "gpu" if role == "base" else role
                    updates[section] = dict(updates.get(section) or {})
                    updates[section]["mmproj"] = mm_rel.replace("/", os.sep).replace("\\", os.sep)
                backup_conf()
                update_conf(updates)
                log(f"model assigned: {role} <- {rel}")
                return self._json({"ok": True, "scan": scan_models(parse_conf())})
            if path == "/api/chat/config":
                updates = {"chat": {}}
                if "summarize" in payload:
                    updates["chat"]["summarize"] = "true" if payload.get("summarize") else "false"
                if "sum_threshold" in payload:
                    try:
                        th = float(payload.get("sum_threshold"))
                    except (TypeError, ValueError):
                        return self._error("sum_threshold 必须是数字", 400)
                    updates["chat"]["sum_threshold"] = f"{min(0.95, max(0.1, th)):.2f}"
                if "sum_keep" in payload:
                    updates["chat"]["sum_keep"] = str(max(1, min(50, as_int(payload.get("sum_keep"), 4))))
                if updates["chat"]:
                    update_conf(updates)
                return self._json(chat_cfg(parse_conf()))
            if path == "/api/web/config":
                updates = {"web": {}}
                if "enabled" in payload:
                    updates["web"]["enabled"] = "true" if payload.get("enabled") else "false"
                bool_keys = {"block_private", "site_api", "search_fallback", "jina",
                             "use_system_proxy"}
                for key in ("engine", "max_results", "max_chars", "timeout", "block_private",
                            "render", "render_timeout", "render_max_kb", "site_api",
                            "search_fallback", "jina", "jina_base", "use_system_proxy",
                            "engine_fail_limit", "engine_cooldown", "fallback",
                            "fetch_pages", "scan_pages"):
                    if key in payload:
                        val = payload[key]
                        if key in bool_keys:
                            val = "true" if val else "false"
                        updates["web"][key] = str(val)
                if updates["web"]:
                    update_conf(updates)
                local_tools.set_web_config(web_cfg(parse_conf()))
                local_tools.clear_search_cache()
                return self._json(web_cfg(parse_conf()))
            if path == "/api/debug/log":
                msg = str(payload.get("msg") or "")[:2000]
                try:
                    dbg = DATA_DIR / "ui-debug.log"
                    DATA_DIR.mkdir(parents=True, exist_ok=True)
                    with dbg.open("a", encoding="utf-8") as fh:
                        fh.write(time.strftime("%H:%M:%S ") + msg + "\n")
                except OSError:
                    pass
                return self._json({"ok": True})
            if path == "/api/model-name":
                role = str(payload.get("role") or "").strip().lower()
                try:
                    data = save_name(role, str(payload.get("name") or ""))
                except ValueError as exc:
                    return self._error(str(exc), 400)
                log(f"model display name saved for {role}")
                return self._json({"ok": True, "names": data})
            if path == "/api/model-prompt":
                role = str(payload.get("role") or "").strip().lower()
                try:
                    data = save_prompt(role, str(payload.get("text") or ""))
                except ValueError as exc:
                    return self._error(str(exc), 400)
                log(f"model prompt saved for {role}")
                return self._json({"ok": True, "prompts": data})
            if path == "/api/tools/config":
                try:
                    return self._json(apply_tool_config(payload))
                except ValueError as exc:
                    return self._error(str(exc), 400)
            if path == "/api/tools/exec":
                try:
                    return self._json(exec_tool(payload))
                except ValueError as exc:
                    return self._error(str(exc), 400)
            if path == "/api/recommend":
                try:
                    return self._json(recommend_card(payload))
                except ValueError as exc:
                    return self._error(str(exc), 400)
            if path == "/api/trust":
                try:
                    return self._json(set_trust(payload))
                except ValueError as exc:
                    return self._error(str(exc), 400)
            if path == "/api/recommend/apply":
                try:
                    return self._json(apply_recommend(payload))
                except ValueError as exc:
                    return self._error(str(exc), 400)
            if path == "/api/apply":
                return self._apply(payload)
            if path == "/api/restart":
                if JOB.snapshot()["running"]:
                    return self._error("已有操作在进行中", 409)
                values = parse_conf()
                pool = pool_cfg(values)
                if pool["enabled"]:
                    # 常驻模式：重启全部实例，8080 不参与
                    steps: list[list[str]] = []
                    for role in pool["models"]:
                        try:
                            steps.append(pool_instance_cmd(role, "stop"))
                            steps.append(pool_instance_cmd(role, "start"))
                        except ValueError:
                            continue
                    if not steps:
                        return self._error("常驻集合是空的，先在控制台勾选要常驻的模型", 400)
                    if not JOB.start("pool-restart", steps=steps):
                        return self._error("启动任务失败", 409)
                    message = ("正在重启全部常驻实例（" + str(len(pool["models"])) +
                               " 个，逐个停再起）；8080 单实例不受影响。")
                    return self._json({"ok": True, "pool": True,
                                       "message": message, "job": JOB.snapshot()}, 202)
                JOB.start("restart", [])
                return self._json({"ok": True, "job": JOB.snapshot()}, 202)
            if path == "/api/stop":
                values = parse_conf()
                pool = pool_cfg(values)
                if pool["enabled"]:
                    # 常驻模式：停掉全部在跑的实例，集合本身保持不变
                    ports = pool_port_map(values)
                    stopped, failed = [], []
                    for role in pool["models"]:
                        port = ports.get(role)
                        if not port or not health(port):
                            continue
                        if stop_pool_instance(port):
                            stopped.append(f"{role}:{port}")
                        else:
                            failed.append(f"{role}:{port}")
                    text = ("已停止 " + str(len(stopped)) + " 个实例：" + "、".join(stopped)) \
                        if stopped else "没有在运行的常驻实例"
                    if failed:
                        text += "；失败：" + "、".join(failed)
                    return self._json({"ok": not failed, "output": text,
                                       "stopped": stopped, "failed": failed,
                                       "message": text})
                command = control_cmd("stop")
                try:
                    done = subprocess.run(command, capture_output=True, timeout=90,
                                          creationflags=CREATE_NO_WINDOW)
                    text = (decode_bytes(done.stdout) + decode_bytes(done.stderr)).strip()
                    return self._json({"ok": done.returncode == 0, "output": text,
                                       "code": done.returncode})
                except Exception as exc:  # noqa: BLE001
                    return self._json({"ok": False, "output": str(exc), "code": 1})
            if path == "/api/test":
                return self._test(payload)
            if path == "/api/keepalive":
                return self._keepalive(payload)
            if path == "/api/quit":
                self._json({"ok": True})
                threading.Timer(0.3, shutdown).start()
                return
            return self._error("not found", 404)
        except Exception as exc:  # noqa: BLE001
            return self._error(f"{type(exc).__name__}: {exc}", 500)

    # ---- 业务 ----
    def _apply(self, payload: dict):
        if JOB.snapshot()["running"]:
            return self._error("已有操作在进行中，请稍候", 409)

        values = parse_conf()
        role = str(payload.get("model") or cfg_get(values, "models", "active", "base")).lower()
        if role not in all_roles(values):
            return self._error(f"未知模型: {role}")

        section = "gpu" if role == "base" else role
        ngl = as_int(payload.get("ngl"), -1)
        ctx = as_int(payload.get("ctx"), -1)
        threads = as_int(payload.get("threads"), -1)
        parallel = as_int(payload.get("parallel"), -1)
        ctk = str(payload.get("ctk") or "").lower()
        ctv = str(payload.get("ctv") or "").lower()
        fa = bool(payload.get("flash_attn"))
        vision = bool(payload.get("vision"))   # 家族过滤在下面统一处理

        if not 0 <= ngl <= 256:
            return self._error("-ngl 需在 0..256 之间")
        if not 512 <= ctx <= 1048576:
            return self._error("上下文需在 512..1048576 之间")
        if not 1 <= threads <= 64:
            return self._error("线程数需在 1..64 之间")
        if not 1 <= parallel <= 16:
            return self._error("并发槽需在 1..16 之间")
        if ctk not in CACHE_TYPES or ctv not in CACHE_TYPES:
            return self._error("KV cache 类型不支持")

        updates = {
            section: {
                "n_gpu_layers": str(ngl),
                "ctx_size": str(ctx),
                "cache_type_k": ctk,
                "cache_type_v": ctv,
                "flash_attn": "on" if fa else "off",
                # 并发槽和视觉改成按卡写（启动器按卡读、回落全局）
                "parallel": str(parallel),
                "vision": "true" if vision else "false",
            },
            "server": {"threads": str(threads)},
        }
        # 记住这个模型对视觉投影的意愿（换模型再切回来时恢复）
        try:
            save_vision(role, vision)
        except ValueError:
            pass
        _ri = all_roles(values).get(role) or {}
        _info = build_models(values).get(role) or {}
        if not _info.get("vision_ok"):
            # 投影缺失或与模型名不匹配时不能开视觉，否则 llama-server 起不来
            updates[section]["vision"] = "false"
            log(f"vision disabled for {role}: {_info.get('vision_reason') or '不可用'}")

        sampling = {}
        for key in SAMPLING_KEYS:
            raw = payload.get(key)
            if raw in (None, ""):
                continue
            text = str(raw).strip()
            try:
                float(text)
            except ValueError:
                return self._error(f"采样参数 {key} 不是数字：{text}")
            sampling[key] = text
        if "temp" in sampling and not 0.0 <= float(sampling["temp"]) <= 2.0:
            return self._error("temperature 需在 0..2 之间")
        if "top_p" in sampling and not 0.0 <= float(sampling["top_p"]) <= 1.0:
            return self._error("top_p 需在 0..1 之间")
        if "top_k" in sampling and not 0 <= int(float(sampling["top_k"])) <= 256:
            return self._error("top_k 需在 0..256 之间")
        if "repeat_last_n" in sampling and not 0 <= int(float(sampling["repeat_last_n"])) <= 8192:
            return self._error("repeat_last_n 需在 0..8192 之间")
        if sampling:
            # 写进该模型自己的段，互不影响
            updates.setdefault(section, {}).update(sampling)

        max_tokens = as_int(payload.get("max_tokens"), -1)
        if max_tokens >= 0:
            if not 16 <= max_tokens <= 32768:
                return self._error("max_tokens 需在 16..32768 之间")
            updates.setdefault(section, {})["max_tokens"] = str(max_tokens)

        # threads 是 [server] 里的全局项；并发/视觉已经按卡写，不再算全局变更
        old_threads = as_int(cfg_get(values, "server", "threads", "0"), 0)
        global_changed = (old_threads != threads)

        backup_conf()
        update_conf(updates)

        pool = pool_cfg(parse_conf())
        if pool["enabled"]:
            return self._apply_pool(role, updates, pool, global_changed)

        if not JOB.start("apply", [_ri.get("switch") or role]):
            return self._error("启动任务失败", 409)
        return self._json({"ok": True, "written": updates, "job": JOB.snapshot()}, 202)

    def _apply_pool(self, role: str, updates: dict, pool: dict, global_changed: bool):
        """常驻模式下的「应用并重启」：只动实例，绝不碰 8080。

        8080 在常驻模式下本来就是停的，以前这里会拉起单实例去抢显存；
        而且对运行中的实例写配置也不生效（实例只在启动时读配置）。
        """
        values = parse_conf()
        ports = pool_port_map(values)
        models = build_models(values)
        labels = {r: (models.get(r) or {}).get("label") or r for r in pool["models"]}
        running = [r for r in pool["models"] if ports.get(r) and health(ports[r])]
        steps: list[list[str]] = []
        targets: list[str] = []
        if global_changed and running:
            # 全局项变了：所有运行中的实例都得重启，只重启一个会留下参数不一致
            for r in running:
                steps.append(pool_instance_cmd(r, "stop"))
                steps.append(pool_instance_cmd(r, "start"))
                targets.append(f"{labels.get(r, r)}:{ports[r]}")
            message = ("配置已写入。threads 是全局项，正在重启全部 "
                       + str(len(targets)) + " 个运行中的实例：" + "、".join(targets))
        elif role in ports and role in running:
            steps = [pool_instance_cmd(role, "stop"), pool_instance_cmd(role, "start")]
            targets = [f"{labels.get(role, role)}:{ports[role]}"]
            message = ("配置已写入，正在重启 " + targets[0] + "；8080 单实例不受影响。")
        elif role in ports:
            steps = [pool_instance_cmd(role, "start")]
            targets = [f"{labels.get(role, role)}:{ports[role]}"]
            message = ("配置已写入，正在启动 " + targets[0] + "；8080 单实例不受影响。")
        else:
            message = ("配置已写入（" + labels.get(role, role) + "）。该模型不在常驻集合里，"
                       "启动实例后生效；8080 单实例不受影响。")
        if not steps:
            return self._json({"ok": True, "written": updates, "pool": True,
                               "restarted": [], "message": message})
        if not JOB.start("pool-apply", steps=steps):
            return self._error("启动任务失败（已有操作在进行中）", 409)
        return self._json({"ok": True, "written": updates, "pool": True,
                           "restarted": targets, "message": message,
                           "job": JOB.snapshot()}, 202)

    def _keepalive(self, payload: dict):
        if "enabled" not in payload:
            return self._error("缺少 enabled 参数")
        result = set_keepalive(bool(payload.get("enabled")))
        return self._json(result)

    def _test(self, payload: dict):
        values = parse_conf()
        port = server_port(values)
        if not health(port):
            return self._error("llama-server 未运行", 409)
        loaded = loaded_model(port)
        if not loaded or not loaded.get("id"):
            return self._error("拿不到已加载模型", 409)

        prompt = str(payload.get("prompt") or "用一句话介绍你自己。")[:2000]
        max_tokens = max(8, min(512, as_int(payload.get("max_tokens"), 64)))
        started = time.time()
        try:
            result = http_json(
                f"http://127.0.0.1:{port}/v1/chat/completions",
                timeout=300,
                payload={
                    "model": loaded["id"],
                    "messages": [{"role": "user", "content": prompt}],
                    "max_tokens": max_tokens,
                    "temperature": 0.2,
                    "stream": False,
                },
            )
        except Exception as exc:  # noqa: BLE001
            return self._error(f"请求失败: {exc}", 502)

        elapsed = time.time() - started
        usage = result.get("usage") or {}
        timings = result.get("timings") or {}
        completion = usage.get("completion_tokens") or 0
        content = ""
        try:
            message = result["choices"][0]["message"]
            content = message.get("content") or ""
            if not content.strip():
                # R1 这类推理模型在 max_tokens 较小时，正文可能为空，
                # 内容全在 reasoning_content（思考过程）里。
                reasoning = message.get("reasoning_content") or message.get("reasoning") or ""
                if reasoning.strip():
                    content = "（思考过程）" + reasoning.strip()
        except (KeyError, IndexError, TypeError):
            pass
        tps_val = round(timings.get("predicted_per_second")
                        or (completion / elapsed if elapsed else 0), 1)
        # 记下这张卡的实测速度，一键推荐里优先用它（比按带宽估的准）
        bench_role = str(payload.get("role") or "").strip().lower()
        if not bench_role:
            for r, m in (build_models(values) or {}).items():
                if m.get("alias") == loaded.get("id"):
                    bench_role = r
                    break
        if not bench_role:
            bench_role = cfg_get(values, "models", "active", "base")
        try:
            save_bench(bench_role, {"tps": tps_val,
                                    "ctx": int(loaded.get("n_ctx") or 0),
                                    "ts": int(time.time())})
        except Exception:  # noqa: BLE001
            pass
        return self._json({
            "ok": True,
            "model": loaded["id"],
            "elapsed_ms": round(elapsed * 1000),
            "completion_tokens": completion,
            "prompt_tokens": usage.get("prompt_tokens"),
            "tps": tps_val,
            "prompt_tps": round(timings.get("prompt_per_second") or 0, 1) or None,
            "text": content[:400],
        })

def shutdown():
    global SERVER
    if SERVER:
        SERVER.shutdown()

def main():
    global PANEL_PORT, SERVER
    parser = argparse.ArgumentParser(description="llama.cpp 控制台")
    parser.add_argument("--port", type=int, default=int(os.environ.get("LLAMA_PANEL_PORT", "8090")))
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--open", action="store_true", help="启动后自动打开浏览器；已在运行则只打开浏览器")
    args = parser.parse_args()

    global BIND_HOST, PANEL_PORT
    PANEL_PORT = args.port
    BIND_HOST = args.host
    url = f"http://{args.host}:{PANEL_PORT}"

    if not CONF.exists():
        return fatal(f"找不到配置文件：\n{CONF}")
    if not LAUNCHER.exists():
        log(f"警告: 找不到 {LAUNCHER}，启动/重启会失败")

    # 单实例：已经有一个面板在跑，就只把浏览器叫出来。
    if panel_running(args.host, PANEL_PORT):
        log(f"面板已在运行: {url}")
        if args.open:
            open_browser(url)
        return 0

    try:
        httpd = ThreadingHTTPServer((args.host, PANEL_PORT), Handler)
    except OSError as exc:
        return fatal(
            f"端口 {PANEL_PORT} 无法监听：{exc}\n"
            f"可能被其他程序占用；可用 --port 换一个端口。"
        )

    httpd.daemon_threads = True
    SERVER = httpd
    # 后台先查一次保活状态：PowerShell 要 2s，别让第一个 /api/state 干等
    _keepalive_refresh_async()
    log(f"配置: {CONF}")
    log(f"服务: {url}")
    log("Ctrl+C 停止")
    if args.open:
        threading.Timer(0.6, lambda: open_browser(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0

if __name__ == "__main__":
    sys.exit(main())
