# -*- coding: utf-8 -*-
"""面板与路由共用的小工具：布尔参数解析、回环地址判断。"""
from __future__ import annotations

import ipaddress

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

