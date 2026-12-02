# -*- coding: utf-8 -*-
"""关窗退出时的保活记账：写标记 → 只消费一次 → 下次启动按原状恢复。"""
from __future__ import annotations

import json
import threading

from core.panelpaths import DATA_DIR, log
from core.panelproc import set_keepalive

EXIT_FLAG = DATA_DIR / "exit-keepalive.json"


def mark_exit_keepalive(was_on: bool) -> None:
    """窗口关闭时若把保活关掉了，记一条标记，下次启动按原状恢复。"""
    try:
        EXIT_FLAG.write_text(json.dumps({"keepalive_was_on": bool(was_on)}), encoding="utf-8")
    except OSError:
        pass


def take_exit_keepalive() -> bool:
    """取走标记（只生效一次）。"""
    try:
        data = json.loads(EXIT_FLAG.read_text(encoding="utf-8"))
        EXIT_FLAG.unlink()
        return bool(data.get("keepalive_was_on"))
    except (OSError, ValueError):
        return False


def restore_keepalive_async() -> None:
    """上次是「关闭窗口时连服务一起停」的，启动后把保活恢复回去。"""

    def work() -> None:
        try:
            if take_exit_keepalive():
                set_keepalive(True)
                log("保活任务已按上次退出前的状态恢复")
        except Exception:  # noqa: BLE001
            pass

    threading.Thread(target=work, daemon=True).start()


