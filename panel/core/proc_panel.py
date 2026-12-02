"""面板进程基础：本地 HTTP JSON 客户端、面板存活探测、PID 存活与 systemd 作用域。"""
from __future__ import annotations

import ctypes
import json
import os
import subprocess
import time
import urllib.request

from core.panelpaths import IS_WIN, log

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
