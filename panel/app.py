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
import ipaddress
import json
import os
import re
import shutil
import stat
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
import i18n as local_i18n
from config import (ROOT, CONF, PANEL_DIR, BACKUP_DIR, parse_conf, cfg_get,
                    backup_conf, update_conf, resolve_path)
from core.gguf import gguf_meta
from core.recommend import (
    compute_buffer_mb, estimate_tps, gpu_share, kv_cache_mb, need_mb as gpu_need_mb,
    params_b as estimate_params_b, pick_offload, quality_tier, quant_bpp,
)
from core.workspace import normalize_workspace
from trust import (TRUST_LEVELS, TRUST_ASK_MODES, TRUST_PRESETS, TRUST_LABELS,
                   TRUST_ASK_LABELS, trust_policy, trust_judge)
from models import (SAMPLING_KEYS, TOOL_LEVELS, ROLES, ROLE_FILE_KEY, ROLE_ALIAS_KEY,
                    ROLE_KEY_RE, RESERVED_SECTIONS, QUANT_RE, _norm_name, family_of,
                    base_family_of, strip_quant, model_base_name, mmproj_matches, conf_delete,
                    all_roles, as_int, image_size, quant_of, scan_models, build_models,
                    load_prompts, load_names, load_vision, save_vision, save_name, save_prompt, save_avatar,
                    drop_role_data, card_settings, PROMPTS_FILE, NAMES_FILE, VISION_FILE)

# --------------------------------------------------------------------------
# 路径与常量
# --------------------------------------------------------------------------
SCRIPTS = ROOT / "scripts"
LOGS = ROOT / "logs"
PID_FILE = LOGS / "llama-server.pid"
IS_WIN = os.name == "nt"
LAUNCHER = SCRIPTS / ("start-llama.ps1" if IS_WIN else "start-llama.sh")
UI_FILE = PANEL_DIR / "ui.html"

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
JOB_TIMEOUT = 300          # start-llama.ps1 自身最多等 240s 就绪
MAX_BODY = 1 << 20                 # 普通接口 1 MB
MAX_BODY_SESSIONS = 64 << 20       # 会话接口单独放宽（图片以 data URL 存在消息里）
BIND_HOST = "127.0.0.1"            # main() 里按 --host 覆盖

_TRUE_WORDS = {"true", "1", "yes", "on"}
_FALSE_WORDS = {"false", "0", "no", "off"}


def as_bool(value, default: bool = False) -> bool:
    """显式解析布尔参数：兼容真 bool、数字和 "true"/"false" 之类的字符串。

    以前直接 bool(payload.get(...)) 会把字符串 "false" 当成真值，
    导致 /api/pool、/api/keepalive 这类接口行为相反。
    """
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    if isinstance(value, (int, float)):
        return value != 0
    text = str(value).strip().lower()
    if text in _TRUE_WORDS:
        return True
    if text in _FALSE_WORDS:
        return False
    return default


def is_loopback_host(host: str) -> bool:
    """--host 是否只监听本机回环：localhost / 127.x / ::1。

    空串在 HTTPServer 里等于监听全部网卡，必须算「不是回环」。
    """
    text = str(host or "").strip().lower()
    if text in ("localhost",):
        return True
    if text.startswith("[") and text.endswith("]"):
        text = text[1:-1]
    try:
        return ipaddress.ip_address(text).is_loopback
    except ValueError:
        return False

# --------------------------------------------------------------------------
# 与会话 / 目录浏览（供 web/chat.html 使用）
# --------------------------------------------------------------------------
DATA_DIR = Path(os.environ.get("LLAMA_PANEL_DATA", str(PANEL_DIR / "data")))
SESS_FILE = DATA_DIR / "chat-sessions.json"
BENCH_FILE = DATA_DIR / "bench.json"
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
    try:
        p = Path(raw).expanduser()
    except RuntimeError:
        raise ValueError(f"无法展开用户目录：{raw}") from None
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


_WIN_ABS_PATH_RE = re.compile(r"^[A-Za-z]:[\\/]")


def _json_safe_text(text) -> str:
    """把 surrogateescape 出来的孤立代理项转成可 UTF-8 编码的文本。

    Linux 上文件名可能是非 UTF-8 字节，os.scandir 会用 surrogateescape 解码；
    直接 json.dumps(ensure_ascii=False).encode("utf-8") 会 UnicodeEncodeError，
    表现为 /api/fs 之类的接口 400/500。这里用反斜杠转义保留原始码位。
    """
    text = str(text)
    try:
        text.encode("utf-8")
        return text
    except UnicodeEncodeError:
        return text.encode("utf-8", "backslashreplace").decode("utf-8", "replace")


def _sanitize_json(payload, depth: int = 0):
    """递归替换孤立代理项的兜底（只在正常编码失败时走）。"""
    if depth > 25:
        return _json_safe_text(payload) if isinstance(payload, str) else None
    if isinstance(payload, str):
        return _json_safe_text(payload)
    if isinstance(payload, dict):
        return {(_json_safe_text(k) if isinstance(k, str) else k): _sanitize_json(v, depth + 1)
                for k, v in payload.items()}
    if isinstance(payload, (list, tuple)):
        return [_sanitize_json(v, depth + 1) for v in payload]
    return payload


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
    try:
        p = Path(raw).expanduser() if raw else Path.home()
    except RuntimeError:
        raise ValueError(f"无法展开用户目录：{raw}") from None
    fell_back = False
    note = ""
    # Linux 上残留的 Windows 盘符路径（D:\...）：Path 会当成相对路径，
    # 以前这里直接 400，和「回落 home」的注释不一致。按注释回落并给出提示。
    winish = (not IS_WIN) and bool(_WIN_ABS_PATH_RE.match(raw))
    if winish:
        fell_back = True
        note = f"配置里是 Windows 路径（{raw}），当前系统不是 Windows，已回落到家目录"
        p = Path.home()
    elif not p.is_absolute():
        raise ValueError("必须是绝对路径")
    elif not p.exists() or not p.is_dir():
        # 常见情况：配置里还留着已被删除的路径；回到 home 让用户自己点进去选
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
                entries.append({"name": _json_safe_text(e.name), "dir": is_dir, "size": size})
    except PermissionError as exc:
        raise PermissionError(f"没有权限读取: {p}") from exc

    entries.sort(key=lambda x: (not x["dir"], x["name"].lower()))
    parent = _json_safe_text(str(p.parent)) if p.parent != p else ""
    result = {
        "path": _json_safe_text(str(p)),
        "parent": parent,
        "roots": [],
        "entries": entries,
        # 请求的路径不可用时回落到 home，前端可以据此提示用户
        "fell_back": fell_back,
        "requested": _json_safe_text(raw),
    }
    if note:
        result["note"] = note
    return result

# 只有一个固定槽位：base。它同时是「兜底」（active 无效时回退到它），
# 其余模型全部由用户用「新建模型卡」创建（配置文件里表现为额外的 [model] 键）。

CACHE_TYPES = {"f16", "bf16", "q8_0", "q5_1", "q5_0", "q4_1", "q4_0", "iq4_nl"}

_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

# --------------------------------------------------------------------------
# 小工具
# --------------------------------------------------------------------------
LOG_FILE = PANEL_DIR / "panel.log"

# 系统目录（禁止当工作区/新建目录）。Linux 只挡真正系统级的位置，
# /home、/mnt、/media、/opt 这些用户放数据的地方不挡。
_WIN_SYSTEM_ENV_NAMES = ("SystemRoot", "ProgramFiles", "ProgramFiles(x86)", "ProgramData")
_WIN_SYSTEM_DIR_NAMES = ("Windows", "Program Files", "Program Files (x86)", "ProgramData")
_POSIX_SYSTEM_DIRS = ("/etc", "/usr", "/bin", "/sbin", "/boot", "/dev", "/proc", "/sys",
                      "/lib", "/lib64", "/run")


def _path_within(child: Path, parent: Path) -> bool:
    try:
        child.relative_to(parent)
        return True
    except ValueError:
        return False


def _protected_path_reason(target: Path, home: Path | None = None) -> str:
    """返回 target 不允许当工作区/新建目录的原因；允许时返回空串。

    安全边界只挡明显危险的系统位置：
    * 文件系统根 / 盘符根；
    * 系统目录（Windows 的 Windows/Program Files/ProgramData，Linux 的 /etc /usr ...）；
    * 用户家目录本身及其上级目录。
    普通目录、家目录下的子目录都放行，
    D:\\llama-workspaces、/home/me/llama-workspaces 这类 UI 选根不受影响。
    """
    try:
        p = Path(target).expanduser()
    except RuntimeError:
        return f"无法展开用户目录：{target}"
    if not p.is_absolute():
        return f"需要绝对路径：{target}"
    try:
        p = p.resolve()
    except OSError:
        p = Path(os.path.abspath(str(p)))
    if p.parent == p:
        return f"不能使用文件系统根目录/盘符根：{p}"
    try:
        home_path = (Path(home) if home is not None else Path.home()).expanduser()
        home_path = home_path.resolve()
    except (RuntimeError, OSError):
        home_path = None
    if home_path is not None and (p == home_path or _path_within(home_path, p)):
        return f"不能使用用户家目录或其上级目录：{p}"
    bases: list[Path] = []
    if IS_WIN:
        for name in _WIN_SYSTEM_ENV_NAMES:
            raw = os.environ.get(name)
            if raw:
                bases.append(Path(raw))
        drives = {p.drive}
        system_drive = os.environ.get("SystemDrive", "")
        if system_drive:
            drives.add(system_drive)
        for drive in drives:
            if not drive:
                continue
            for name in _WIN_SYSTEM_DIR_NAMES:
                bases.append(Path(drive + os.sep) / name)
    else:
        bases = [Path(x) for x in _POSIX_SYSTEM_DIRS]
    for base in bases:
        if p == base or _path_within(p, base):
            return f"不能在系统目录下创建/使用目录：{p}（受保护目录 {base}）"
    return ""


def fs_mkdir(path_value: str) -> dict:
    """在用户选的位置建目录（UI 的「新建总工作区 / 工作区子目录」）。

    只允许普通目录；文件系统根、系统目录、家目录本身及其上级一律拒绝。
    """
    raw = str(path_value or "").strip()
    if not raw:
        raise ValueError("缺少路径")
    try:
        p = Path(raw).expanduser()
    except RuntimeError:
        raise ValueError(f"无法展开用户目录：{raw}") from None
    if not p.is_absolute():
        raise ValueError("需要绝对路径")
    reason = _protected_path_reason(p)
    if reason:
        raise ValueError(reason)
    try:
        p.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ValueError(f"创建目录失败：{p}（{exc}）") from exc
    return {"ok": True, "path": str(p.resolve())}


def _within(root: Path, target: Path) -> bool:
    try:
        target.relative_to(root)
        return True
    except ValueError:
        return False


def _is_dir_link(path: Path) -> bool:
    """源目录是否是符号链接 / junction / 其它 Windows reparse point。"""
    try:
        if os.path.islink(path):
            return True
    except OSError:
        pass
    is_junction = getattr(path, "is_junction", None)
    if callable(is_junction):
        try:
            if is_junction():
                return True
        except OSError:
            pass
    try:
        st = os.lstat(path)
    except OSError:
        return False
    if stat.S_ISLNK(st.st_mode):
        return True
    # Windows junction 的 os.path.islink() 可能是 False，但文件属性是 reparse point
    if IS_WIN and (getattr(st, "st_file_attributes", 0) & 0x400):
        return True
    return False


def move_roots() -> list[Path]:
    """允许 fs_move 的工作区根：sessions 里的总工作区/工作区目录 + conf 的 tools.workspace。"""
    roots: list[Path] = []
    data = load_sessions()
    if isinstance(data, dict):
        root = str((data.get("settings") or {}).get("rootWorkspace") or "").strip()
        if root:
            try:
                roots.append(Path(root).expanduser().resolve())
            except (RuntimeError, OSError):
                pass
        for item in data.get("workspaces") or []:
            folder = str((item or {}).get("folder") or "").strip()
            if folder:
                try:
                    roots.append(Path(folder).expanduser().resolve())
                except (RuntimeError, OSError):
                    pass
    try:
        values = parse_conf()
        workspace = cfg_get(values, "tools", "workspace", "")
        if workspace:
            roots.append(resolve_path(workspace).resolve())
    except Exception:  # noqa: BLE001
        pass
    return list(dict.fromkeys(roots))


def fs_move(src_value: str, dst_value: str) -> dict:
    src_raw = str(src_value or "").strip()
    dst_raw = str(dst_value or "").strip()
    if not src_raw or not dst_raw:
        raise ValueError("源和目标都必须是绝对路径")
    try:
        src = Path(src_raw).expanduser()
        dst = Path(dst_raw).expanduser()
    except RuntimeError:
        raise ValueError("路径里的 ~用户 无法解析") from None
    if not src.is_absolute() or not dst.is_absolute():
        raise ValueError("源和目标都必须是绝对路径")
    # 符号链接/junction 的 is_dir() 会跟着真实目录走，直接 move 会搬走真实目标、
    # 在原处留下悬空链接。必须在 resolve 之前拒绝。
    if _is_dir_link(src):
        raise ValueError("源目录是符号链接 / junction，拒绝移动："
                         "搬走真实目标会留下悬空链接，请直接移动真实目录")
    if not src.is_dir():
        raise ValueError(f"源目录不存在：{src}")
    if os.path.lexists(dst):
        raise ValueError(f"目标已存在：{dst}")
    rs, rd = src.resolve(), dst.resolve()
    if rs == rd or rs in rd.parents:
        raise ValueError("不能把目录移动到它自己或它的子目录里")
    roots = move_roots()
    if not roots:
        raise ValueError("没有可用工作区，拒绝移动")
    if not any(rs == root or _within(root, rs) for root in roots):
        raise ValueError("源目录不在工作区内，拒绝移动")
    if not any(_within(root, rd) for root in roots):
        raise ValueError("目标目录不在工作区内，拒绝移动")
    rd.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(rs), str(rd))
    return {"ok": True, "from": str(rs), "to": str(rd)}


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
        data = json.loads(VRAM_CACHE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def vram_cache_measured(port: int) -> dict:
    """兼容旧版纯整数缓存 {port: mb} 与新版 {port: {vram, ram}}。"""
    entry = load_vram_cache().get(str(port))
    if isinstance(entry, dict):
        return {"vram": int(entry.get("vram") or 0), "ram": int(entry.get("ram") or 0)}
    if isinstance(entry, (int, float)):
        return {"vram": int(entry), "ram": 0}
    return {"vram": 0, "ram": 0}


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
            "vram_measured_mb": vram_cache_measured(port)["vram"],
            "ram_est_mb": estimate_ram_mb(values, role, info),
            "ram_measured_mb": vram_cache_measured(port)["ram"],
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


def tools_state() -> dict:
    values = parse_conf()
    local_tools.set_web_config(web_cfg(values))
    level = cfg_get(values, "tools", "level", "off").strip().lower()
    if level not in local_tools.LEVELS:
        level = "off"
    workspace = cfg_get(values, "tools", "workspace", "") or str(ROOT / "workspace")
    workspace, workspace_note = normalize_workspace(workspace, ROOT, IS_WIN)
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
        try:
            target = Path(ws).expanduser()
        except RuntimeError:
            raise ValueError(f"无法展开用户目录：{ws}") from None
        if not target.is_absolute():
            raise ValueError(f"工作区必须是绝对路径：{ws}")
        if not target.is_dir():
            # 工作区本来就是「用来放文件的目录」，不存在就建出来，别为难用户；
            # 但和 fs_mkdir 用同一套安全边界，别让接口变成任意建目录。
            reason = _protected_path_reason(target)
            if reason:
                raise ValueError(reason)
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
        try:
            p = Path(ws_param).expanduser()
        except RuntimeError:
            return {"ok": False, "tool": name, "error": f"无法展开用户目录：{ws_param}",
                    "hint": "点聊天顶栏的文件夹重新选一个目录"}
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
    result = local_i18n.localize_tool_result(
        name, result, local_i18n.normalize_lang(payload.get("lang")))
    log(f"tool {name} level={level} role={role or '-'} ceiling={st['ceiling']} ok={result.get('ok')}")
    return result


# --------------------------------------------------------------------------
# 一键推荐：按卡设置 + 硬件预算（GGUF 解析见 core/gguf.py）
# --------------------------------------------------------------------------


# --------------------------------------------------------------------------
# 模型信任等级：问不问 / 问多细 / 能连用几步（和工具权限是两回事）
# --------------------------------------------------------------------------
def trust_suggestion(values: dict, role: str) -> dict:
    info = build_models(values).get(role) or {}
    rel = info.get("file") or ""
    return trust_judge(gguf_meta(info.get("path") or ""), info.get("size") or 0,
                        quant_of(rel), info.get("family") or "", rel)


def trust_from_file(rel: str) -> dict:
    """建卡时还没写配置，直接按文件判。"""
    try:
        path = resolve_path(rel)
        size = path.stat().st_size
    except OSError:
        size = 0
    return trust_judge(gguf_meta(str(resolve_path(rel)) if rel else ""), size,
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


def tuning_reference(role: str = "") -> dict:
    """按本机硬件 + 当前模型/配置生成“调参参考”，不写配置、不依赖问卷。"""
    values = parse_conf()
    roles = all_roles(values)
    role = str(role or "").strip().lower() or cfg_get(values, "models", "active", "base")
    if role not in roles:
        raise ValueError(f"未知模型：{role}")
    info = build_models(values).get(role) or {}
    meta = gguf_meta(info.get("path") or "")
    cur = card_settings(values, role)
    hw = hardware_snapshot(exclude_role=role)
    layers = int(meta.get("layers") or 0)
    experts = int(meta.get("experts") or 0)
    ctx_train = int(meta.get("ctx_train") or 0)
    ngl = as_int(info.get("ngl"), 0)
    ctx = as_int(info.get("ctx"), 0)
    parallel = as_int(cur.get("parallel"), 1)
    ctk = str(info.get("ctk") or "q8_0")
    ctv = str(info.get("ctv") or "q8_0")
    size_mb = (info.get("size") or 0) / (1024 * 1024)
    share = min(1.0, (ngl / layers) if layers and ngl > 0 else 0.0)
    try:
        kv_mb = kv_cache_mb(meta, ctx, ctk, ctv) if ctx > 0 else 0.0
    except Exception:
        kv_mb = 0.0
    buffer_mb = compute_buffer_mb(ctx) if ctx > 0 else 0.0
    mmproj_mb = 0.0
    if info.get("vision_ok") and info.get("mmproj") and cur.get("vision"):
        mp = resolve_path(info["mmproj"])
        mmproj_mb = image_size(mp) / (1024 * 1024) if mp.exists() else 0.0
    peak_mb = size_mb * share + kv_mb * share + buffer_mb + mmproj_mb
    total = int(hw.get("vram_total_mb") or 0)
    used = int(hw.get("vram_used_mb") or 0)
    used_pct = (used / total * 100.0) if total > 0 else 0.0
    extra = str(cur.get("extra_args") or "")
    has_cpu_moe = bool(re.search(r"(?:^|\s)--(?:n-cpu-moe|cpu-moe)(?:\s|=|$)", extra))

    items = []
    def item(code, level, values=None):
        items.append({"code": code, "level": level, "values": values or {}})

    if not info:
        item("no_model", "warn")
    elif total <= 0:
        item("no_gpu", "warn")
    else:
        if layers <= 0:
            item("ngl_unknown", "info", {"ngl": ngl})
        elif ngl >= layers:
            item("ngl_all", "ok", {"ngl": ngl, "layers": layers})
        else:
            item("ngl_partial", "info", {"ngl": ngl, "layers": layers})
        if used_pct >= 85:
            item("vram_high", "warn", {"used": used, "total": total, "pct": round(used_pct)})
        elif used_pct and used_pct < 70:
            item("vram_headroom", "ok", {"free": max(0, total - used), "total": total})
        if ctx_train and ctx > ctx_train:
            item("ctx_over_train", "warn", {"ctx": ctx, "train": ctx_train})
        elif ctx >= 32768:
            item("ctx_large", "info", {"ctx": ctx, "kv": round(kv_mb)})
        q8 = ctk.startswith("q8") if ctk else False
        q4 = ctk.startswith("q4") if ctk else False
        if q8 and ctv.startswith("q8") and (used_pct >= 75 or ctx >= 32768):
            item("kv_quant", "info", {"kv": round(kv_mb), "ctk": ctk, "ctv": ctv})
        elif q4 and ctv.startswith("q4"):
            item("kv_low", "ok", {"ctk": ctk, "ctv": ctv})
        if not cur.get("flash_attn"):
            item("flash_off", "info")
        if experts > 1:
            if has_cpu_moe:
                item("moe_active", "ok", {"experts": experts})
            else:
                item("moe_hint", "info", {"experts": experts})
        if parallel > 1:
            item("parallel", "info", {"parallel": parallel, "ctx": ctx})
        bench = load_bench().get(role) or {}
        if bench.get("tps"):
            item("bench", "info", {"tps": round(float(bench["tps"]), 1), "ctx": bench.get("ctx") or "—"})
    item("recommend_hint", "info")

    # 只保留最有信息量的前 8 条；warn 优先
    order = {"warn": 0, "ok": 1, "info": 2}
    items = sorted(items, key=lambda x: order.get(x["level"], 3))[:8]
    return {
        "role": role,
        "label": info.get("label") or role,
        "facts": {
            "gpu": hw.get("gpu_name") or "",
            "vram_total": total,
            "vram_used": used,
            "vram_free": int(hw.get("vram_free_mb") or 0),
            "ram_total": round(float(hw.get("ram_total_gb") or 0), 1),
            "cpu_threads": int(hw.get("cpu_threads") or 0),
            "model": info.get("label") or role,
            "file": Path(info.get("path") or "").name if info.get("path") else "",
            "quant": info.get("quant") or "",
            "size_mb": round(size_mb),
            "layers": layers,
            "experts": experts,
            "ngl": ngl,
            "ctx": ctx,
            "ctx_train": ctx_train,
            "parallel": parallel,
            "ctk": ctk,
            "ctv": ctv,
            "flash_attn": bool(cur.get("flash_attn")),
            "kv_mb": round(kv_mb),
            "weights_mb": round(size_mb),
            "peak_mb": round(peak_mb),
            "vram_pct": round(used_pct),
        },
        "items": items,
    }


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
        return gpu_need_mb(weights_mb, kv_total, ngl, layers, nmoe=nmoe,
                           experts=experts, buffer_mb=compute_buffer_mb(ctx),
                           mmproj_mb=mmproj_mb)

    config: dict = {}
    while True:
        config = pick_offload(weights_mb, kv_total, layers, experts, avail,
                              compute_buffer_mb(ctx), mmproj_mb, offload_ok)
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
    share = gpu_share(ngl, layers, nmoe=nmoe, experts=experts)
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
    tps_src = ""
    tps = 0.0
    if bench.get("tps") and abs(int(bench.get("ctx") or 0) - ctx) <= max(4096, ctx // 4):
        tps, tps_src = float(bench["tps"]), "实测（近似配置）"
    else:
        tps, tps_src = estimate_tps(weights_mb, hw["gpu_name"], ngl, layers, nmoe)

    # 质量档：参数量 × 量化（经验值）
    pb = estimate_params_b(weights_mb, info.get("quant"))
    tier = quality_tier(pb)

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
            "weights_gpu_mb": round(weights_mb * share),
            "kv_mb": round(kv_total),
            "kv_gpu_mb": round(kv_total * share),
            "buffer_mb": round(compute_buffer_mb(ctx)),
            "mmproj_mb": round(mmproj_mb),
            "peak_mb": round(peak),
            "gpu_share": round(share, 3),
            "fits": fits,
            "vram_fits": vram_fits,
        },
        "estimate": {"tps": tps, "tps_src": tps_src,
                     "params_b": round(pb, 1), "quality_tier": tier},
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


def load_conf_for_state() -> tuple[dict, str]:
    """读取配置，区分「不存在」与「存在但为空/损坏」。

    * 文件不存在：FileNotFoundError（前端显示明确的「找不到配置文件」）；
    * 文件存在但解析不出任何内容（空文件 / 损坏 / 读到一半被清空）：
      返回空配置 + 一句 warning，让 /api/state 照常出页面，而不是 500。
    """
    values = parse_conf()
    if values:
        return values, ""
    if not CONF.exists():
        raise FileNotFoundError(f"找不到配置文件: {CONF}")
    return {}, (f"配置文件为空或无法解析：{CONF}"
                "（当前按默认值显示；写配置前请先检查该文件是否损坏）")


def build_state() -> dict:
    values, warning = load_conf_for_state()
    if warning:
        log(f"WARN {warning}")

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
        "warning": warning,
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
        code = -1
        try:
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
        except Exception as exc:  # noqa: BLE001
            self._append(f"[panel] 任务异常：{type(exc).__name__}: {exc}")
            code = -1
        finally:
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

    def _lang(self) -> str:
        return local_i18n.normalize_lang(
            self.headers.get("X-Llama-Lang") or self.headers.get("Accept-Language"))

    def _localize_payload(self, value, depth: int = 0):
        """只翻译错误/提示类字段，避免碰用户内容和日志正文。"""
        if self._lang() != "en" or depth > 6:
            return value
        if isinstance(value, dict):
            out = {}
            for k, v in value.items():
                if k in ("error", "hint") and isinstance(v, str):
                    out[k] = local_i18n.translate(v, "en")
                else:
                    out[k] = self._localize_payload(v, depth + 1)
            return out
        if isinstance(value, list):
            return [self._localize_payload(v, depth + 1) for v in value]
        return value

    def _json(self, payload, status: int = 200):
        if hasattr(self, "_localize_payload"):
            payload = self._localize_payload(payload)
        try:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        except UnicodeEncodeError:
            # POSIX 非 UTF-8 文件名会以孤立代理项出现在字符串里；
            # 先替换成可编码文本，保证接口不 500/400（可逆性由反斜杠转义保留）。
            body = json.dumps(_sanitize_json(payload), ensure_ascii=False).encode("utf-8")
        self._send(status, body, "application/json; charset=utf-8")

    def _asset(self, path: str):
        """静态资源：/assets/* 来自 web/assets，/ui-assets/* 来自 panel/assets。"""
        if path.startswith("/assets/"):
            base = (ROOT / "web" / "assets").resolve()
            rel = path[len("/assets/"):]
        else:
            base = (PANEL_DIR / "assets").resolve()
            rel = path[len("/ui-assets/"):]
        target = (base / urllib.parse.unquote(rel)).resolve()
        try:
            target.relative_to(base)
        except ValueError:
            return self._error("forbidden", 403)
        if not target.is_file():
            return self._error("not found", 404)
        ctype = {
            ".css": "text/css; charset=utf-8",
            ".js": "application/javascript; charset=utf-8",
            ".png": "image/png",
            ".svg": "image/svg+xml",
            ".woff2": "font/woff2",
        }.get(target.suffix.lower(), "application/octet-stream")
        return self._send(200, target.read_bytes(), ctype)

    def _error(self, message: str, status: int = 400):
        self._json({"error": message}, status)

    # ---- 路由 ----
    def _guard(self) -> bool:
        """所有请求的统一入口校验：Host 必须是本机回环，Origin 必须同源。

        只接受回环 Host（127.0.0.1 / localhost / ::1，以及 --host 指定回环 IP 时
        的同一个 IP）。防 DNS 重绑定：恶意站点把自己的域名解析到 127.0.0.1 时，
        浏览器发出的 Host / Origin 仍是 evil.com:8090，这里直接拒绝。

        不支持 LAN 访问：--host 给非回环地址会在启动时被拒绝（见 main），
        否则浏览器 Host 白名单就得放开到网卡 IP，DNS rebinding 防护会失效。
        远程访问请用 SSH 端口转发：
            ssh -L 8090:127.0.0.1:8090 用户名@这台机器
        """
        port = PANEL_PORT
        bind = str(BIND_HOST or "").strip().lower()
        extra_hosts: list[str] = []
        if bind and bind not in ("127.0.0.1", "localhost", "::1") and is_loopback_host(bind):
            extra_hosts.append(f"[{bind}]" if ":" in bind else bind)
        allowed_hosts = {
            f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}",
            "127.0.0.1", "localhost", "[::1]",
        }
        for extra in extra_hosts:
            allowed_hosts.add(f"{extra}:{port}")
            allowed_hosts.add(extra)
        host = (self.headers.get("Host") or "").strip().lower()
        if host and host not in allowed_hosts:
            self._error("host not allowed", 403)
            return False
        origin = (self.headers.get("Origin") or "").strip().lower()
        allowed_origins = {f"http://127.0.0.1:{port}", f"http://localhost:{port}",
                           f"http://[::1]:{port}"}
        for extra in extra_hosts:
            allowed_origins.add(f"http://{extra}:{port}")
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
        if path.startswith("/assets/") or path.startswith("/ui-assets/"):
            return self._asset(path)

        try:
            import api
            fn = api.GET_ROUTES.get(path)
            if fn:
                return fn(self, path, query, sys.modules[__name__])
            for prefix, fn in api.GET_PREFIXES:
                if path.startswith(prefix):
                    return fn(self, path, query, sys.modules[__name__])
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
        # 所有路由都按 dict 取字段（payload.get），统一在这里挡住 []/字符串/null，
        # 否则各路由会 AttributeError 500。
        if not isinstance(payload, dict):
            return self._error("JSON body must be object", 400)

        try:
            import api
            fn = api.POST_ROUTES.get(path)
            if fn:
                return fn(self, path, payload, sys.modules[__name__])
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
        fa = as_bool(payload.get("flash_attn"))
        vision = as_bool(payload.get("vision"))   # 家族过滤在下面统一处理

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
        try:
            update_conf(updates)
        except ValueError as exc:
            return self._error(str(exc), 400)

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
        result = set_keepalive(as_bool(payload.get("enabled")))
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

    # 安全：只监听本机回环。面板没有鉴权，暴露到 LAN 等于把 shell/文件工具送人，
    # 而且 _guard 的 Host 白名单要靠「浏览器只能从回环地址访问」才成立
    # （否则把网卡 IP 加进白名单，DNS rebinding 防护就失效了）。
    host_arg = str(args.host or "").strip()
    if not is_loopback_host(host_arg):
        message = (
            "安全限制：面板只允许监听本机回环地址（127.0.0.1 / ::1 / localhost），"
            f"拒绝 --host {host_arg or '(空)'}。\n"
            "原因：面板没有鉴权，且 Host/Origin 校验依赖「只有本机能访问」；\n"
            "把网卡 IP 放开会引入 DNS rebinding 风险。\n"
            "需要从别的机器访问请用 SSH 端口转发：\n"
            f"  ssh -L {args.port}:127.0.0.1:{args.port} 用户名@这台机器"
        )
        log("错误: " + message.replace("\n", " | "))
        try:
            print(message, file=sys.stderr, flush=True)
        except Exception:  # noqa: BLE001
            pass
        return 2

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
