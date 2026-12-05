"""联网安全护栏与 HTTP 层：SSRF 拦截、URL 校验、带缓存 opener、超时取回。

对外只需要 _http_get() 和 safe_url()；其余为内部实现。
注意：本模块内部一律用裸名互相调用，外部调用方请用 net.xxx()，
这样打补丁只需要改本模块的属性。
"""
from __future__ import annotations

import ipaddress
import re
import socket
import urllib.parse
import urllib.request

from core.webconf import WEB

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")
MAX_BYTES = 2 * 1024 * 1024
MAX_REDIRECTS = 5
BLOCK_HOSTS = ("localhost", "localhost.localdomain")


class SSRFBlocked(ValueError):
    """目标被 SSRF 防护拒绝：内网/回环/保留地址，或重定向/连接实际落在这些地址上。

    继承 ValueError，原有按 ValueError 捕获的调用方行为不变；需要区分「安全拒绝」
    与普通 URL/网络错误的调用方（fetch.web_fetch 不再进入 Jina/浏览器兜底）
    用 isinstance(exc, net.SSRFBlocked) 判断。
    """


# 显式拒绝网段（is_global 对它们不可靠，见 CVE-2024-4032 的语义变更）
_DENY_NETS = [
    ipaddress.ip_network(n) for n in (
        "0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8", "169.254.0.0/16",
        "172.16.0.0/12", "192.0.0.0/24", "192.0.2.0/24", "192.168.0.0/16",
        "198.18.0.0/15", "198.51.100.0/24", "203.0.113.0/24", "224.0.0.0/4",
        "240.0.0.0/4", "::/128", "::1/128", "fc00::/7", "fe80::/10", "fec0::/10",
        "ff00::/8", "2001:db8::/32",
    )
]


def _ip_blocked(ip: ipaddress._BaseAddress) -> bool:
    """非公网地址一律拒绝：is_global 为 False 或命中显式 deny 表都算。

    100.64.0.0/10 是运营商 CGNAT + 阿里云元数据 100.100.100.200 所在网段，
    fec0::/10 是 IPv6 site-local，这两种 is_global 的判定在不同 Python 版本里不一致。
    """
    if not ip.is_global:
        return True
    if ip.version == 6 and ip.ipv4_mapped is not None:
        return _ip_blocked(ip.ipv4_mapped)
    return any(ip in net for net in _DENY_NETS if net.version == ip.version)


def safe_url(url: str, *, trusted_local: bool = False) -> str:
    """校验 URL：只允许 http/https，禁止内网/回环地址（防 SSRF）。

    trusted_local=True 只给「用户自己显式配置的本机端点」用（例如 127.0.0.1 上的
    SearXNG）——这是用户主动选择的可信地址，不是任意输入的网址。
    """
    url = (url or "").strip()
    if not url:
        raise ValueError("URL 为空")
    if not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", url):
        url = "https://" + url
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme not in ("http", "https"):
        raise ValueError("只允许 http / https")
    host = (parsed.hostname or "").lower()
    if not host:
        raise ValueError("URL 缺少主机名")
    if not trusted_local and (host in BLOCK_HOSTS or host.endswith(".local")
                              or host.endswith(".internal")):
        raise SSRFBlocked(f"禁止访问本机/内网主机：{host}")

    if not trusted_local and WEB.get("block_private", True):
        try:
            infos = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80),
                                       proto=socket.IPPROTO_TCP)
        except socket.gaierror as exc:
            raise ValueError(f"域名解析失败：{host}（{exc}）")
        for info in infos:
            addr = info[4][0]
            try:
                ip = ipaddress.ip_address(addr.split("%")[0])
            except ValueError:
                continue
            if _ip_blocked(ip):
                raise SSRFBlocked(f"禁止访问内网地址：{host} -> {addr}")
    return parsed.geturl()


def _blocked_ip_of(url: str) -> str:
    """返回 URL 主机解析到的第一个内网 IP；没有则空串（供重启绑定校验复用）。"""
    if not WEB.get("block_private", True):
        return ""
    parsed = urllib.parse.urlsplit(url)
    host = (parsed.hostname or "").lower()
    if not host:
        return ""
    try:
        infos = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80),
                                   proto=socket.IPPROTO_TCP)
    except socket.gaierror:
        return ""
    for info in infos:
        addr = info[4][0]
        try:
            ip = ipaddress.ip_address(addr.split("%")[0])
        except ValueError:
            continue
        if _ip_blocked(ip):
            return addr
    return ""


def _refresh_header_url(value: str, base: str) -> str:
    """解析 HTTP ``Refresh: 0; url=...`` 头，返回绝对 URL（没有则空串）。"""
    raw = str(value or "")
    m = re.search(r"url\s*=\s*([^;\"'\s]+)", raw, re.I)
    if not m:
        return ""
    return urllib.parse.urljoin(base, m.group(1))


def _peer_ip(resp) -> str:
    """取这次连接真正的对端 IP（HTTP / HTTPS 都能拿到）。"""
    sock = None
    try:
        sock = resp.fp.raw._sock          # HTTPResponse -> BufferedReader -> SocketIO -> socket
    except AttributeError:
        try:
            sock = resp.fp.raw            # 某些情况下 fp 直接是原始 socket 包装
        except AttributeError:
            sock = None
    if sock is None:
        return ""
    try:
        return str(sock.getpeername()[0])
    except Exception:  # noqa: BLE001
        return ""


def _http_get(url: str, timeout: float | None = None, headers: dict | None = None,
              *, trusted_local: bool = False) -> tuple[str, str, str]:
    """带逐跳校验的 GET（手动跟随重定向）。返回 (final_url, content_type, body_text)。

    headers：额外请求头（自定义搜索 API 的鉴权头）。
    trusted_local：用户显式配置的本机端点，跳过内网拦截。
    """
    cur = safe_url(url, trusted_local=trusted_local)
    if timeout is None:
        timeout = float(WEB.get("timeout", 15))
    base_headers = {
        "User-Agent": UA,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        "Accept-Encoding": "identity",
    }
    if headers:
        base_headers.update({str(k): str(v) for k, v in headers.items()})
    for _ in range(MAX_REDIRECTS + 1):
        req = urllib.request.Request(cur, headers=base_headers)
        opener = _opener(no_redirect=True)
        try:
            resp = opener.open(req, timeout=timeout)
        except urllib.error.HTTPError as exc:
            if exc.code in (301, 302, 303, 307, 308):
                loc = exc.headers.get("Location") or ""
                if not loc:
                    raise ValueError(f"HTTP {exc.code} 但缺少 Location")
                cur = safe_url(urllib.parse.urljoin(cur, loc), trusted_local=trusted_local)
                continue
            err_body = ""
            try:
                err_body = _decode(exc.read(MAX_BYTES), None)
            except Exception:
                pass
            err = ValueError(f"HTTP {exc.code}：{cur}")
            err.body = err_body
            raise err
        # HTTP Refresh 头也是浏览器会跟随的导航；无头渲染兜底会无视逐跳校验。
        # 目标若解析到内网，直接按 SSRF 拒绝（web_fetch 不再进渲染/Jina）。
        refresh = _refresh_header_url(resp.headers.get("Refresh") or "", cur)
        if refresh:
            try:
                safe_url(refresh, trusted_local=trusted_local)
            except SSRFBlocked:
                raise
            except ValueError:
                pass
        # DNS 重绑定防护：连接建立后校验「真正连上的 IP」，
        # 防止 DNS 先返回公网 IP 骗过前置检查、真正连接时换成内网地址
        peer = _peer_ip(resp)
        # 走系统代理时 peer 是代理地址（常见 127.0.0.1:7890），不能当作目标 IP 判定
        if peer and not trusted_local and WEB.get("block_private", True) \
                and not WEB.get("use_system_proxy"):
            try:
                peer_ip = ipaddress.ip_address(peer)
            except ValueError:
                peer_ip = None
            if peer_ip is not None and _ip_blocked(peer_ip):
                try:
                    resp.close()
                except Exception:  # noqa: BLE001
                    pass
                raise SSRFBlocked(f"连接到的地址被拦截（疑似 DNS 重绑定）：{peer}")

        raw = resp.read(MAX_BYTES)
        truncated = False
        try:
            total = int(resp.headers.get("Content-Length") or 0)
            truncated = total > len(raw)
        except (TypeError, ValueError):
            truncated = len(raw) >= MAX_BYTES
        ctype = resp.headers.get("Content-Type", "")
        final = resp.geturl() or cur
        if "application/pdf" in (ctype or "").lower() or raw[:5] == b"%PDF-":
            # PDF 交给上层决定：先试 Jina Reader，否则给出明确说明
            err = ValueError(f"这是 PDF 文件（约 {len(raw) // 1024} KB），直连无法解析文本")
            err.pdf = True
            err.raw = raw
            raise err
        charset = resp.headers.get_content_charset()
        text = _decode(raw, charset)
        if truncated:
            text += f"\n…（响应超过 {MAX_BYTES // 1024 // 1024} MB，已截断）"
        return final, ctype, text
    raise ValueError("重定向次数过多")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _decode(raw: bytes, charset: str | None) -> str:
    for enc in (charset, "utf-8", "gb18030"):
        if not enc:
            continue
        try:
            return raw.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return raw.decode("utf-8", "replace")


_OPENER_CACHE: dict = {}


def _opener(no_redirect: bool = False):
    """按 [web] use_system_proxy 选择 opener。

    False（默认）：ProxyHandler({}) 强制直连，避免系统里配了半死的代理导致全部超时。
    True：跟随系统代理（Clash / Watt Toolkit 等），需要在代理里访问外网时打开。
    """
    use_proxy = bool(WEB.get("use_system_proxy"))
    key = (use_proxy, no_redirect)
    cached = _OPENER_CACHE.get(key)
    if cached is not None:
        return cached
    handlers = []
    if not use_proxy:
        handlers.append(urllib.request.ProxyHandler({}))
    if no_redirect:
        handlers.append(_NoRedirect())
    opener = urllib.request.build_opener(*handlers) if handlers else urllib.request.build_opener()
    _OPENER_CACHE[key] = opener
    return opener
