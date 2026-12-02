"""网页抓取：Edge 渲染 / 站点接口 / Jina Reader / PDF / web_fetch()。

依赖方向：fetch → search, net, htmltext, platform, webconf。
跨模块调用一律模块限定，便于在归属模块上打补丁。
"""
from __future__ import annotations

import html as html_mod
import json
import os
import re
import shutil
import socket
import subprocess
import tempfile
import urllib.parse

from core import htmltext, net, platform, search
from core.webconf import WEB
_EDGE_PATHS = (
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
)
_EDGE_CACHE: list = []


def find_edge() -> str:
    """找系统里的 Edge（注册表 App Paths 优先，其次常见安装路径）。"""
    if _EDGE_CACHE:
        return _EDGE_CACHE[0]
    cand = []
    try:
        import winreg

        for hive, key in (
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\msedge.exe"),
            (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\msedge.exe"),
        ):
            try:
                with winreg.OpenKey(hive, key) as k:
                    cand.append(winreg.QueryValue(k, None))
            except OSError:
                pass
    except Exception:
        pass
    cand.extend(_EDGE_PATHS)
    if not platform.IS_WIN:
        import shutil as _sh
        for name in ("chromium", "chromium-browser", "google-chrome", "google-chrome-stable",
                     "microsoft-edge", "microsoft-edge-stable", "brave-browser"):
            found = _sh.which(name)
            if found:
                cand.append(found)
    for c in cand:
        if c and os.path.isfile(c):
            _EDGE_CACHE.append(c)
            return c
    _EDGE_CACHE.append("")
    return ""


def render_html(url: str) -> str:
    """用 Edge 无头模式渲染页面，返回渲染后的 DOM。失败返回空串。"""
    try:
        # 无头浏览器是真正的网络客户端，内网地址必须在这里再挡一次
        url = net.safe_url(url)
    except ValueError:
        return ""
    edge = find_edge()
    if not edge:
        return ""
    limit_kb = int(WEB.get("render_max_kb", 4096))
    timeout = float(WEB.get("render_timeout", 45))
    tmp = tempfile.mkdtemp(prefix="llama-render-")
    try:
        extra = [] if platform.IS_WIN else ["--no-sandbox", "--disable-dev-shm-usage"]
        # block_private 打开时（默认）禁用脚本与图片：页面 JS 和内嵌资源是
        # 无头浏览器绕过 IP 校验去访问内网的主要途径
        harden = []
        if WEB.get("block_private", True):
            harden = ["--disable-javascript", "--blink-settings=imagesEnabled=false"]
        # 把目标主机钉在已校验的 IP 上，降低 DNS 重绑定在浏览器侧的窗口
        pin = []
        try:
            parsed = urllib.parse.urlsplit(url)
            host = parsed.hostname or ""
            if host:
                infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
                addrs = [i[4][0] for i in infos]
                if addrs:
                    pin = [f"--host-resolver-rules=MAP {host} {addrs[0]}"]
        except Exception:  # noqa: BLE001
            pin = []
        proc = subprocess.run(
            [edge, "--headless=new", "--disable-gpu", "--no-first-run", *extra,
             *harden, *pin,
             f"--user-data-dir={tmp}", "--virtual-time-budget=8000",
             "--dump-dom", url],
            capture_output=True, timeout=timeout,
        )
        html = proc.stdout.decode("utf-8", errors="replace")
        if len(html) > limit_kb * 1024:
            html = html[: limit_kb * 1024]
        return html
    except Exception:
        return ""
    finally:
        try:
            shutil.rmtree(tmp, ignore_errors=True)
        except Exception:
            pass


_BLOCK_PATTERNS = (
    "存在异常", "访问受限", "限制本次访问", "请输入验证码", "安全验证",
    "请登录后", "登录后查看", "captcha", "Access Denied", "403 Forbidden",
)


def pdf_to_text(raw: bytes) -> str:
    """用 poppler 的 pdftotext 抽前 30 页文本；没装就返回空串。"""
    if not raw:
        return ""
    import shutil as _shutil
    import subprocess
    import tempfile
    exe = _shutil.which("pdftotext")
    if not exe:
        return ""
    path = ""
    try:
        with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as fh:
            fh.write(raw)
            path = fh.name
        out = subprocess.run([exe, "-l", "30", "-layout", path, "-"],
                             capture_output=True, timeout=45)
        return (out.stdout or b"").decode("utf-8", "replace").strip()
    except Exception:  # noqa: BLE001
        return ""
    finally:
        if path:
            try:
                os.unlink(path)
            except OSError:
                pass


_SECRET_QUERY = ("token", "sig", "sign", "key", "auth", "password", "passwd", "secret",
                 "access_key", "session", "code=")


def _strip_secrets(url: str) -> str:
    """去掉 userinfo；query 里带敏感键时整段丢弃，避免把凭据发给第三方。"""
    parts = urllib.parse.urlsplit(url)
    netloc = parts.netloc.split("@")[-1]
    query = ""
    low = (parts.query or "").lower()
    if parts.query and not any(k in low for k in _SECRET_QUERY):
        query = parts.query
    return urllib.parse.urlunsplit((parts.scheme, netloc, parts.path, query, ""))


def jina_fetch(url: str) -> str:
    """用 r.jina.ai 把页面/PDF 转成 Markdown 文本（需要外网可达）。"""
    url = _strip_secrets(net.safe_url(url))   # 内网地址不给第三方，凭据也剥掉
    base = str(WEB.get("jina_base") or "https://r.jina.ai/").rstrip("/") + "/"
    target = base + url
    final, ctype, body = net._http_get(target, timeout=max(float(WEB.get("timeout") or 15), 30))
    low = (ctype or "").lower()
    if "html" in low:
        return htmltext.html_to_text(body)
    return (body or "").strip()


def looks_blocked(text: str) -> bool:
    """渲染出来的东西是不是登录墙 / 风控页。"""
    t = (text or "")[:1500]
    low = t.lower()
    return any(pat.lower() in low for pat in _BLOCK_PATTERNS)


def looks_binary(text: str) -> bool:
    if not text:
        return True
    sample = text[:2000]
    bad = sum(1 for ch in sample if ch == "\x00" or (ord(ch) < 9 and ch not in "\r\n\t"))
    return bad > 5 or ("\x00" in sample)


def _api_text(obj: dict, keys: tuple) -> str:
    out = []
    for k in keys:
        v = obj.get(k)
        if isinstance(v, str) and v.strip():
            out.append(f"{k}: {v.strip()}")
    return "\n".join(out)


_SITE_APIS = (
    # B 站：公开接口，无需登录
    (re.compile(r"https?://(?:www\.)?bilibili\.com/video/(BV[0-9A-Za-z]+)"),
     lambda m: f"https://api.bilibili.com/x/web-interface/view?bvid={m.group(1)}"),
    # GitHub 仓库页
    (re.compile(r"https?://(?:www\.)?github\.com/([^/]+)/([^/?#]+)/?$"),
     lambda m: f"https://api.github.com/repos/{m.group(1)}/{m.group(2)}"),
    # 知乎问题（需要登录态才返回数据）
    (re.compile(r"https?://(?:www\.)?zhihu\.com/question/(\d+)"),
     lambda m: f"https://www.zhihu.com/api/v4/questions/{m.group(1)}"),
    # 知乎回答
    (re.compile(r"https?://(?:www\.)?zhihu\.com/answer/(\d+)"),
     lambda m: f"https://www.zhihu.com/api/v4/answers/{m.group(1)}"),
)


def site_api_fetch(url: str) -> str:
    """命中站点接口就用接口数据，返回可读文本；没命中/失败返回空串。"""
    for pattern, build in _SITE_APIS:
        m = pattern.search(url)
        if not m:
            continue
        api = build(m)
        try:
            _, _, body = net._http_get(api)
            data = json.loads(body)
        except Exception:
            return ""
        d = data.get("data") if isinstance(data, dict) else None
        if isinstance(d, dict):
            text = _api_text(d, ("title", "desc", "name", "fullname", "description",
                                 "content", "view", "like", "answer_count", "follower_count"))
            if not text and d.get("content"):
                text = str(d.get("content"))[:4000]
            if text:
                return f"站点接口：{api}\n" + "-" * 40 + "\n" + text
        if isinstance(data, dict):
            # GitHub 仓库 / 通用对象
            text = _api_text(data, ("full_name", "name", "title", "description",
                                    "language", "stargazers_count", "forks_count", "open_issues_count",
                                    "html_url", "homepage", "updated_at"))
            if text:
                return f"站点接口：{api}\n" + "-" * 40 + "\n" + text
    return ""


def _title_of(markup: str) -> str:
    m = re.search(r"<title[^>]*>(.*?)</title>", markup or "", re.I | re.S)
    if not m:
        return ""
    return html_mod.unescape(re.sub(r"\s+", " ", m.group(1))).strip()


def search_snippets(url: str, want: int = 3, hint: str = "") -> str:
    """抓不到页面时，用搜索摘要兜底。"""
    if not WEB.get("enabled"):
        return ""
    try:
        net.safe_url(url)            # 内网/回环一律不搜
    except ValueError:
        return ""
    try:
        parsed = urllib.parse.urlparse(url)
        host = parsed.netloc.replace("www.", "")
        slug = parsed.path.strip("/").replace("/", " ").replace("-", " ").replace("_", " ")
        query = (hint or f"{host} {slug}").strip()[:80] or host
        fetched = search._fetch_pool(
            query, max(1, int(WEB.get("scan_pages", 3))), None, with_engine=True)
        rows, _final = fetched[0], fetched[1]
        engine_name = fetched[2] if len(fetched) > 2 else ""
        if not rows:
            return ""
        picked = search._filter_rows(query, rows)[:want] or rows[:want]
        engine_label = {"bing": "Bing", "360": "360"}.get(
            str(engine_name or "").lower(), str(engine_name or "未知"))
        lines = [f"（原页面抓取失败，以下是搜索摘要，可能不完整）引擎：{engine_label}"]
        for row in picked:
            title, link = row[0], row[1]
            snip = row[2] if len(row) > 2 else ""
            lines.append(f"- {title}\n  {link}\n  {snip[:160]}")
        return "\n".join(lines)
    except Exception:
        return ""


def _html_to_text(ctype: str, body: str) -> str:
    low = (ctype or "").lower()
    if "html" in low or "<html" in body[:2000].lower():
        return htmltext.extract_main_text(body)
    return body


def web_fetch(url: str) -> str:
    """抓页面：站点接口 → 直连 → 浏览器渲染 → 搜索摘要兜底。"""
    limit = int(WEB.get("max_chars", 8000))
    mode = str(WEB.get("render", "auto") or "auto").lower()
    tried = []

    def finish(final: str, ctype: str, text: str, how: str) -> str:
        text = (text or "").strip()
        if len(text) > limit:
            text = text[:limit] + f"\n…（已截断，原文共 {len(text)} 字符）"
        header = f"抓取：{final}\n方式：{how}\n类型：{ctype or '未知'}\n" + "-" * 40 + "\n"
        return header + (text or "（没有提取到正文）")

    # 0) 站点接口（最省事最稳，命中就直接用）
    if WEB.get("site_api", True):
        api = site_api_fetch(url)
        if api.strip():
            return finish(url, "application/json", api, "站点接口")
        tried.append("站点接口：未命中或需要登录")

    # 1) 直连（成功且正文够长才用）
    direct_ok = False
    title_hint = ""
    is_pdf = False
    pdf_raw = b""
    try:
        final, ctype, body = net._http_get(url)
        if looks_binary(body):
            tried.append("直连：返回了二进制内容")
        else:
            text = _html_to_text(ctype, body)
            if looks_blocked(text):
                tried.append("直连：疑似风控/登录页")
            elif len(text.strip()) >= 40:
                direct_ok = True
                if mode != "always":
                    return finish(final, ctype, text, "直连")
            else:
                tried.append(f"直连：正文只有 {len(text.strip())} 字")
    except Exception as exc:
        tried.append(f"直连：{exc}")
        body = getattr(exc, "body", "") or ""
        title_hint = _title_of(body)
        is_pdf = bool(getattr(exc, "pdf", False))
        pdf_raw = getattr(exc, "raw", b"") or b""

    # 1.5) PDF：本地 pdftotext → Jina Reader → 明确说明
    if is_pdf:
        local = pdf_to_text(pdf_raw)
        if len(local) >= 40:
            return finish(url, "application/pdf", local, "PDF 本地解析（pdftotext）")
        if local:
            tried.append(f"PDF 本地解析：只得到 {len(local)} 字")
        else:
            tried.append("PDF 本地解析：没有 pdftotext（装 poppler-utils 即可）")
        if WEB.get("jina", True):
            try:
                jtext = jina_fetch(url)
                if len(jtext.strip()) >= 40:
                    return finish(url, "text/markdown", jtext, "PDF → Jina Reader")
                tried.append(f"Jina：只返回 {len(jtext.strip())} 字")
            except Exception as exc:  # noqa: BLE001
                tried.append(f"Jina：{exc}")
        note = ("\n".join([
            "这是一个 PDF，本机没能解析出文本。",
            "",
            "可以这样处理：",
            "  1) 换该文档的 HTML 版本（很多站点有 /html/ 或摘要页）再抓一次；",
            "  2) 装 poppler-utils（提供 pdftotext）后重试，本机会自动抽取前 30 页；",
            "  3) 打开控制台「联网 → Jina 兜底」，用 r.jina.ai 转成文本"
            "（需要能访问外网，必要时同时打开「系统代理」）。",
            "",
            "本次尝试：" + "；".join(tried),
        ]))
        return finish(url, "application/pdf", note, "PDF（未解析）")

    # 1.6) Jina Reader：JS 重页面 / 风控页兜底
    if WEB.get("jina", True) and mode != "off":
        try:
            jtext = jina_fetch(url)
            if len(jtext.strip()) >= 60:
                return finish(url, "text/markdown", jtext, "Jina Reader")
            tried.append(f"Jina：只返回 {len(jtext.strip())} 字")
        except Exception as exc:  # noqa: BLE001
            tried.append(f"Jina：{exc}")

    # 2) 浏览器渲染
    if mode != "off":
        html = render_html(url)
        if html:
            if not title_hint:
                title_hint = _title_of(html)
            text = htmltext.extract_main_text(html)
            if looks_blocked(text):
                tried.append("浏览器渲染：遇到登录墙/风控页")
            elif len(text.strip()) >= 40:
                return finish(url, "text/html", text, "浏览器渲染")
            else:
                tried.append(f"浏览器渲染：正文只有 {len(text.strip())} 字")
        else:
            tried.append("浏览器渲染：失败或未找到 Edge")

    # 3) 搜索摘要兜底
    if WEB.get("search_fallback", True):
        snip = search_snippets(url, hint=title_hint)
        if snip.strip():
            return finish(url, "text/plain", snip, "搜索摘要兜底")
        tried.append("搜索兜底：没有结果")

    raise ValueError("；".join(tried) or "抓取失败")
