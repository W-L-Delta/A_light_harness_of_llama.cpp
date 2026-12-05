"""面板进程基础：本地 HTTP JSON 客户端、面板存活探测、PID 存活。"""
from __future__ import annotations

import ctypes
import json
import os
import urllib.error
import urllib.request

from core.panelpaths import IS_WIN, log
from core.systemd import systemd_scope, unit_state  # noqa: F401  （兼容旧导入）

_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

def panel_running(host: str, port: int) -> bool:
    """面板是否在跑。

    用 /api/ping 而不是 /api/state：后者冷启动要跑 nvidia-smi、读 GGUF 头，
    1.5 秒超时经常误判成「没起来」，于是重复拉起一个面板。

    AUTH-01：配了 [panel] token 时，旧版/其它入口的 /api/ping 可能回 401/403。
    能回 HTTP 状态码就说明 HTTP 服务在监听，这两种状态码也要算「存活」，
    否则桌面入口会误判面板没跑、重复拉起。
    """
    try:
        data = http_json(f"http://127.0.0.1:{port}/api/ping", 1.5)
        return isinstance(data, dict) and bool(data.get("ok"))
    except urllib.error.HTTPError as exc:
        return int(getattr(exc, "code", 0) or 0) in (401, 403)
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

