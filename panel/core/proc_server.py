"""服务端状态与生命周期：active 配置、启动器/systemd 命令、健康度与模型信息、keepalive、评测速度。"""
from __future__ import annotations

import json
import re
import subprocess
import threading
import time
from pathlib import Path

from config import cfg_get, parse_conf, update_conf
from core.panelhwinfo import decode_bytes
from core.panelpaths import CREATE_NO_WINDOW, IS_WIN, LAUNCHER, LOGS, log
# _OPENER / _SYSTEMD_SCOPE 的唯一使用者是 proc_panel 里的 http_json / systemd_scope，
# 真实定义也在那边；这里 import 回来只为保证 core.proc_server 上仍有这两个名字。
from core.proc_panel import _OPENER, _SYSTEMD_SCOPE, http_json, systemd_scope
from models import all_roles, as_int

CACHE_TYPES = {"f16", "bf16", "q8_0", "q5_1", "q5_0", "q4_1", "q4_0", "iq4_nl"}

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
