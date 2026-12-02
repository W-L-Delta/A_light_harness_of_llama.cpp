"""进程 / 端口 / 多模型池 / 启动器 / systemd / keepalive（从 app.py 抽出）。
"""
from __future__ import annotations

import ctypes
import json
import os
import re
import subprocess
import threading
import time
import urllib.request
from datetime import datetime
from pathlib import Path

from config import ROOT, CONF, PANEL_DIR, parse_conf, cfg_get, update_conf, resolve_path
from core.panelhwinfo import (decode_bytes, estimate_ram_mb, estimate_vram_mb,
                             gpu_process_mem, memory_info, gpu_info,
                             load_vram_cache, save_vram_cache, vram_cache_measured)
from core.panelpaths import (SCRIPTS, LOGS, IS_WIN, LAUNCHER, CREATE_NO_WINDOW,
                             APP_EXE, PID_FILE, LOG_FILE, log)
from core.panelsess import load_sessions
from models import ROLES, ROLE_KEY_RE, all_roles, as_int, build_models

# 只有一个固定槽位：base。它同时是「兜底」（active 无效时回退到它），
# 其余模型全部由用户用「新建模型卡」创建（配置文件里表现为额外的 [model] 键）。

CACHE_TYPES = {"f16", "bf16", "q8_0", "q5_1", "q5_0", "q4_1", "q4_0", "iq4_nl"}

_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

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
