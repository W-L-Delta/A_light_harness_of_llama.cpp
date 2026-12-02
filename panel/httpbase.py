# -*- coding: utf-8 -*-
"""HTTP 基类：输出、静态资源、回环 Host + 同源 Origin + 可选口令校验。"""
from __future__ import annotations

import json
import urllib.parse
from http.server import BaseHTTPRequestHandler

import i18n as local_i18n
from config import PANEL_DIR, ROOT
from core import authguard
from core.helpers import is_loopback_host
from core.panelfs import _sanitize_json


class PanelHTTPBase(BaseHTTPRequestHandler):
    server_version = "llama-panel/1.0"
    protocol_version = "HTTP/1.1"

    # 由 app.main() 按 --port/--host 覆盖（路由里的 A.PANEL_PORT 另有单独一份）
    panel_port = 8090
    bind_host = "127.0.0.1"

    def log_message(self, fmt, *args):  # 安静一点
        return

    # ---- 输出 ----
    def _send(self, status: int, body: bytes, content_type: str,
              extra: list[tuple[str, str]] | None = None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for name, value in (extra or []):
            self.send_header(name, value)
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
        port = self.panel_port
        bind = str(self.bind_host or "").strip().lower()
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
        # 可选鉴权：没配 [panel] token 时下面这段等于不存在（默认行为不变）。
        # 防的是「同一台机器上的其它用户/进程」，不是公网访问。
        token = authguard.panel_token()
        if token:
            parsed = urllib.parse.urlparse(self.path)
            try:
                allowed = authguard.check(token, self.headers,
                                          urllib.parse.parse_qs(parsed.query))
            except Exception:  # noqa: BLE001  鉴权自身出错时：既不放行，也不能把连接掐断
                allowed = False
            if not allowed:
                if parsed.path.startswith("/api/"):
                    self._error("需要访问口令（[panel] token）", 401)
                else:
                    self._send(401, authguard.login_html().encode("utf-8"),
                               "text/html; charset=utf-8")
                return False
        return True

