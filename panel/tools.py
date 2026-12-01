"""本地模型的工具执行器（照 DSH 的权限分级做的简化版）。

分级：
    off   关闭
    read  只读：list / read / glob / grep
    write 工作区写入：+ write / edit / delete（路径必须在工作区内）
    full  完全访问：+ shell 命令，且允许访问工作区外的路径

所有写操作与命令执行在对话程序里都会先弹审批框，用户点了才真正执行。
"""
from __future__ import annotations

import fnmatch
import html as html_mod
import ipaddress
import concurrent.futures
import json
import os
import re
import socket
import shutil
import subprocess
import tempfile
import time
import urllib.parse
import urllib.request
from html.parser import HTMLParser
from pathlib import Path

from core.paths import inside, resolve_path

IS_WIN = os.name == "nt"   # 平台开关：Linux 分支用 bash / chromium

LEVELS = {"off": 0, "read": 1, "write": 2, "full": 3}
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0   # POSIX 下传非 0 会 ValueError

MAX_OUTPUT = 12000
MAX_READ_BYTES = 400_000
MAX_GREP_HITS = 200
SHELL_HEAD, SHELL_TAIL = 80, 40     # shell 输出只留头 80 行 + 尾 40 行（中间省略）

# name, required level, approval, description, JSON schema
TOOLS = [
    {
        "name": "list",
        "level": "read",
        "approval": False,
        "desc": "列出目录里的文件和子目录（相对工作区）",
        "params": {
            "type": "object",
            "properties": {"path": {"type": "string", "description": "相对工作区的目录，默认 ."}},
        },
    },
    {
        "name": "read",
        "level": "read",
        "approval": False,
        "desc": "读取文本文件内容，可按行范围截取",
        "params": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "相对工作区的文件路径"},
                "offset": {"type": "integer", "description": "起始行，从 1 开始"},
                "limit": {"type": "integer", "description": "最多返回多少行，默认 400"},
            },
            "required": ["path"],
        },
    },
    {
        "name": "glob",
        "level": "read",
        "approval": False,
        "desc": "按通配符查找文件，例如 **/*.py",
        "params": {
            "type": "object",
            "properties": {"pattern": {"type": "string"}, "path": {"type": "string"}},
            "required": ["pattern"],
        },
    },
    {
        "name": "grep",
        "level": "read",
        "approval": False,
        "desc": "在文件内容里做正则搜索，返回命中的行",
        "params": {
            "type": "object",
            "properties": {
                "pattern": {"type": "string"},
                "path": {"type": "string", "description": "搜索起点，默认工作区根"},
                "include": {"type": "string", "description": "文件名过滤，例如 *.py"},
            },
            "required": ["pattern"],
        },
    },
    {
        "name": "write",
        "level": "write",
        "approval": True,
        "desc": "写入文件：默认覆盖；append=true 时追加到末尾（长文分章写用这个，需要批准）",
        "params": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "content": {"type": "string"},
                "append": {"type": "boolean", "description": "true = 追加到文件末尾，不覆盖已有内容"},
            },
            "required": ["path", "content"],
        },
    },
    {
        "name": "edit",
        "level": "write",
        "approval": True,
        "desc": "把文件里的一段文本替换成新文本（需要批准）",
        "params": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "old": {"type": "string", "description": "要替换的原文本，必须唯一匹配"},
                "new": {"type": "string"},
            },
            "required": ["path", "old", "new"],
        },
    },
    {
        "name": "delete",
        "level": "write",
        "approval": True,
        "desc": "删除一个文件（需要批准）",
        "params": {
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
        },
    },
    {
        "name": "web_search",
        "level": "read",
        "approval": False,
        "web": True,
        "desc": "联网搜索（Bing），返回若干条标题+链接+摘要。中文查询请用空格分隔关键词、去掉年份和口语词，例如「黄仁勋 辞职」；长句或不加空格容易搜不到",
        "params": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "搜索关键词"},
                "count": {"type": "integer", "description": "返回条数，默认 5，最多 8"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "web_fetch",
        "level": "read",
        "approval": False,
        "web": True,
        "desc": "抓取一个网页并提取正文（纯文本）",
        "params": {
            "type": "object",
            "properties": {"url": {"type": "string", "description": "http/https 链接"}},
            "required": ["url"],
        },
    },
    {
        "name": "shell",
        "level": "full",
        "approval": True,
        "desc": ("在本机执行一条 PowerShell 命令（需要批准）" if IS_WIN
             else "在本机执行一条 shell 命令（bash -lc，需要批准）"),
        "params": {
            "type": "object",
            "properties": {"command": {"type": "string"}},
            "required": ["command"],
        },
    },
]

BY_NAME = {t["name"]: t for t in TOOLS}

# 联网配置由 app.py 从 [web] 段注入
WEB = {
    "enabled": False,
    "engine": "bing",
    "fallback": "360",   # Bing 搜不到时用哪个兜底引擎（360 / none）
    "max_results": 5,      # 最终交给模型几条
    "scan_pages": 3,       # 扫描几页结果（每页 10 条）
    "fetch_pages": 2,      # 抓取前几条的正文
    "fetch_chars": 1600,   # 每条正文摘录上限
    "max_chars": 8000,
    "timeout": 15,
    "block_private": True,
    "render": "auto",          # 浏览器渲染：off / auto（直连失败才渲染）/ always
    "render_timeout": 45,
    "render_max_kb": 4096,
    "site_api": True,          # 优先走站点接口（B 站 / GitHub / 知乎）
    "search_fallback": True,   # 抓不到时退回搜索摘要
    "use_system_proxy": False, # 走系统代理（Clash/加速器）；默认直连
    "engine_fail_limit": 2,    # 连续失败几次就熔断该引擎
    "engine_cooldown": 300,    # 熔断冷却秒数
    "jina": True,              # 直连失败时用 Jina Reader 兜底（JS 重页面 / PDF）
    "jina_base": "https://r.jina.ai/",
}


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


def set_web_config(cfg: dict) -> None:
    WEB.update({k: v for k, v in (cfg or {}).items() if k in WEB})


def _tool_available(t: dict) -> bool:
    if t.get("web") and not WEB.get("enabled"):
        return False
    return True


def level_of(name: str) -> int:
    return LEVELS.get((name or "").strip().lower(), 0)


def tools_for(level: str) -> list[dict]:
    """当前等级下允许使用的工具（OpenAI tools 格式）。"""
    cur = level_of(level)
    out = []
    for t in TOOLS:
        if not _tool_available(t):
            continue
        if level_of(t["level"]) <= cur:
            out.append({
                "type": "function",
                "function": {
                    "name": t["name"],
                    "description": t["desc"],
                    "parameters": t["params"],
                },
            })
    return out


def catalog(level: str) -> list[dict]:
    cur = level_of(level)
    return [{
        "name": t["name"],
        "level": t["level"],
        "approval": t["approval"],
        "desc": t["desc"],
        "parameters": t["params"],
        "enabled": _tool_available(t) and level_of(t["level"]) <= cur,
    } for t in TOOLS]


def _resolve(workspace: str, rel: str, level: str) -> Path:
    return resolve_path(workspace, rel, allow_outside=level_of(level) >= LEVELS["full"])


def _clip(text: str, limit: int = MAX_OUTPUT) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n…（已截断，共 {len(text)} 字符）"


_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def _tidy_shell(text: str) -> str:
    """shell 输出直接喂给模型太贵：去 ANSI、压空行、只留头尾。"""
    text = _ANSI_RE.sub("", text).replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"\n{3,}", "\n\n", text).strip("\n")
    rows = text.splitlines()
    if len(rows) <= SHELL_HEAD + SHELL_TAIL:
        return "\n".join(rows)
    cut = len(rows) - SHELL_HEAD - SHELL_TAIL
    return "\n".join(rows[:SHELL_HEAD] + [f"…（中间省略 {cut} 行）"] + rows[-SHELL_TAIL:])


def _err(name: str, message: str, hint: str = "") -> dict:
    """工具失败统一结构：tool / error / hint。有 hint 模型才知道下一步怎么改。"""
    out = {"ok": False, "tool": name, "error": message}
    if hint:
        out["hint"] = hint
    return out


def run(name: str, args: dict, level: str, workspace: str, web_ok: bool | None = None) -> dict:
    """执行一个工具。

    ``web_ok``：这次调用所在模型卡是否允许联网。None = 用全局 [web] enabled。
    卡上显式开了联网时，即使全局总开关是关的也放行（全局只是默认值）。
    """
    meta = BY_NAME.get(name)
    if not meta:
        return _err(name, f"未知工具：{name}", "可用工具见系统提示词里的 tools 列表")
    if level_of(meta["level"]) > level_of(level):
        return _err(name, f"权限不足：{name} 需要 {meta['level']} 级别，当前 {level}",
                    f"请用户把控制台的工具权限调到「{meta['level']}」或更高；只读需求用 list/read/grep 就够")

    args = args or {}
    t0 = time.time()
    try:
        if name == "list":
            target = _resolve(workspace, args.get("path") or ".", level)
            if not target.is_dir():
                return _err(name, f"不是目录：{target}", "先 list 它的上一级，或去掉路径里最后的文件名再试")
            entries = sorted(target.iterdir(), key=lambda x: (x.is_file(), x.name.lower()))
            lines = []
            for entry in entries[:400]:
                if entry.is_dir():
                    lines.append(f"[dir]  {entry.name}/")
                else:
                    lines.append(f"[file] {entry.name}  ({entry.stat().st_size} B)")
            if len(entries) > 400:
                lines.insert(0, f"共 {len(entries)} 项（只显示前 400）")
            out = "\n".join(lines) or "（空目录）"

        elif name == "read":
            target = _resolve(workspace, args.get("path") or "", level)
            if not target.is_file():
                return _err(name, f"文件不存在：{target}", "先用 glob 找文件名，或 list 看看目录里有什么")
            if target.stat().st_size > MAX_READ_BYTES:
                return _err(name, f"文件太大（{target.stat().st_size} B），请用 grep 或分段读",
                            "用 grep 定位行号，再用 read 的 offset/limit 分段读")
            text = target.read_text(encoding="utf-8", errors="replace")
            offset = max(1, int(args.get("offset") or 1))
            limit = max(1, int(args.get("limit") or 400))
            rows = text.splitlines()
            chunk = rows[offset - 1: offset - 1 + limit]
            head = f"{target.name}（第 {offset}-{offset + len(chunk) - 1} 行，共 {len(rows)} 行）\n"
            tail_at = offset - 1 + len(chunk)
            if tail_at < len(rows):
                head += f"（还有 {len(rows) - tail_at} 行：用 offset={tail_at + 1} 继续）\n"
            out = head + "\n".join(f"{offset + i:>5}| {ln}" for i, ln in enumerate(chunk))

        elif name == "glob":
            root = _resolve(workspace, args.get("path") or ".", level)
            pattern = args.get("pattern") or "*"
            hits = sorted(str(p.relative_to(root)).replace("\\", "/") for p in root.rglob(pattern) if p.is_file())
            if not hits:
                out = "（没有匹配）"
            elif len(hits) <= 400:
                out = f"共 {len(hits)} 个文件\n" + "\n".join(hits)
            else:
                out = f"共 {len(hits)} 个文件（只显示前 400）\n" + "\n".join(hits[:400])

        elif name == "grep":
            root = _resolve(workspace, args.get("path") or ".", level)
            pattern = args.get("pattern") or ""
            include = args.get("include") or "*"
            try:
                rx = re.compile(pattern)
            except re.error as exc:
                return _err(name, f"正则写错了：{exc}", "先搜普通关键字；括号、点、加号这类字符记得转义")
            hits, scanned = [], 0
            full = False
            for path in root.rglob("*"):
                if full:
                    break
                if not path.is_file():
                    continue
                if not inside(root, path):      # is_file() 会跟随符号链接
                    continue
                if not fnmatch.fnmatch(path.name, include):
                    continue
                try:
                    if path.stat().st_size > MAX_READ_BYTES:
                        continue
                except OSError:
                    continue
                scanned += 1
                if scanned > 3000:
                    break
                try:
                    for n, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                        if rx.search(line):
                            rel = str(path.relative_to(root)).replace("\\", "/")
                            hits.append(f"{rel}:{n}: {line.strip()[:200]}")
                            if len(hits) >= MAX_GREP_HITS:
                                full = True
                                break
                except OSError:
                    continue
            if not hits:
                out = f"（没有命中；扫描了 {scanned} 个文件）"
            else:
                extra = "（已达上限，缩小 pattern 或 include 再看）" if full else ""
                out = f"命中 {len(hits)} 处，扫描 {scanned} 个文件{extra}\n" + "\n".join(hits)

        elif name == "write":
            target = _resolve(workspace, args.get("path") or "", level)
            if target.is_dir():
                return _err(name, f"这是一个目录，需要给出带文件名的路径：{target}",
                            "整篇覆盖用 write，追加用 append=true")
            target.parent.mkdir(parents=True, exist_ok=True)
            content = args.get("content") or ""
            append = bool(args.get("append"))
            if append:
                last = ""
                if target.exists() and target.stat().st_size > 0:
                    with target.open("rb") as fh:
                        fh.seek(-1, 2)
                        last = fh.read(1).decode("utf-8", "ignore")
                with target.open("a", encoding="utf-8") as fh:
                    if last and last not in ("\n", "\r") and not content.startswith("\n"):
                        fh.write("\n")
                    fh.write(content)
                out = f"已追加 {target}（{len(content)} 字符）"
            else:
                target.write_text(content, encoding="utf-8")
                out = f"已写入 {target}（{len(content)} 字符）"

        elif name == "edit":
            target = _resolve(workspace, args.get("path") or "", level)
            if not target.is_file():
                return _err(name, f"文件不存在：{target}", "先用 glob 找文件名，或 list 看看目录")
            text = target.read_text(encoding="utf-8", errors="replace")
            old = args.get("old") or ""
            new = args.get("new") or ""
            if not old or text.count(old) != 1:
                return _err(name, f"原文本需要唯一匹配，实际命中 {text.count(old)} 次",
                            "先 read 出来精确复制原文（含缩进和标点）；命中多次就多带几行上下文")
            target.write_text(text.replace(old, new, 1), encoding="utf-8")
            out = f"已修改 {target}"

        elif name == "delete":
            target = _resolve(workspace, args.get("path") or "", level)
            if not target.is_file():
                return _err(name, f"只删文件，且必须存在：{target}", "删目录请让用户手动处理")
            target.unlink()
            out = f"已删除 {target}"

        elif name == "web_search":
            if not (web_ok if web_ok is not None else WEB.get("enabled")):
                return _err(name, "联网未开启（这张卡没开联网，[web] enabled 也是 false）",
                            "请用户在控制台这张卡里打开联网，或把全局联网开关打开")
            out = web_search(args.get("query") or "", args.get("count") or 5)

        elif name == "web_fetch":
            if not (web_ok if web_ok is not None else WEB.get("enabled")):
                return _err(name, "联网未开启（这张卡没开联网，[web] enabled 也是 false）",
                            "请用户在控制台这张卡里打开联网，或把全局联网开关打开")
            out = web_fetch(args.get("url") or "")

        elif name == "shell":
            cmd = args.get("command") or ""
            proc = subprocess.run(
                (["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", cmd]
             if IS_WIN else ["bash", "-lc", cmd]),
                capture_output=True, timeout=60, creationflags=CREATE_NO_WINDOW,
                cwd=workspace or None,
            )
            body = (proc.stdout or b"").decode("utf-8", "replace")
            err = (proc.stderr or b"").decode("utf-8", "replace")
            if err.strip():
                body += ("\n[stderr]\n" + err)
            out = f"exit={proc.returncode}\n" + _tidy_shell(body)
            if proc.returncode != 0:
                out += "\n提示：exit≠0 表示命令失败，先看 stderr 段"
        else:
            return _err(name, f"未实现：{name}")

        return {"ok": True, "tool": name, "output": _clip(out),
                "elapsed": round(time.time() - t0, 2)}

    except PermissionError as exc:
        return _err(name, str(exc), "路径越界：工作区外的路径需要 full 权限，或改用工作区内的相对路径")
    except subprocess.TimeoutExpired:
        return _err(name, "命令超时（60 秒）", "把命令拆小；递归/管道类命令容易超时")
    except Exception as exc:  # noqa: BLE001
        return _err(name, f"{type(exc).__name__}: {exc}", "看看参数类型对不对；不确定就先 list/read 探一下")

# ---------------- 联网：安全护栏 ----------------
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")
MAX_BYTES = 2 * 1024 * 1024
MAX_REDIRECTS = 5
BLOCK_HOSTS = ("localhost", "localhost.localdomain")


class _TextExtractor(HTMLParser):
    SKIP = {"script", "style", "noscript", "svg", "iframe", "template", "canvas"}
    BLOCK = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6",
             "section", "article", "header", "footer", "pre", "blockquote",
             "table", "ul", "ol", "dl", "dt", "dd", "figure", "figcaption"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skip += 1
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in self.SKIP:
            if self.skip:
                self.skip -= 1
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.skip:
            self.parts.append(data)


class _MainTextParser(HTMLParser):
    """按容器打分找正文：文本越长、链接占比越低，越可能是正文。"""
    SKIP = {"script", "style", "noscript", "svg", "iframe", "template",
            "nav", "header", "footer", "aside", "form", "select"}
    CAND = {"article", "main", "section", "div", "td", "ul", "ol"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack: list[dict] = []
        self.skip = 0
        self.link = 0
        self.everything: list[str] = []
        self.best_text: list[str] = []
        self.best_score = 0.0

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skip += 1
            return
        if tag in self.CAND:
            self.stack.append({"tag": tag, "parts": [], "len": 0, "llen": 0})
        if tag == "a":
            self.link += 1

    def handle_endtag(self, tag):
        if tag in self.SKIP:
            self.skip = max(0, self.skip - 1)
            return
        if tag == "a":
            self.link = max(0, self.link - 1)
        if tag in self.CAND and self.stack:
            node = self.stack.pop()
            n = node["len"]
            if n < 200:
                return
            text = "".join(node["parts"])
            # 只按「像段落的行」计分：导航条那种一两个词的短行不计入
            body_len = sum(len(ln.strip()) for ln in text.splitlines() if len(ln.strip()) >= 30)
            link_ratio = node["llen"] / n if n else 1.0
            score = body_len * (1.0 - link_ratio) ** 2
            if score > self.best_score:
                self.best_score = score
                self.best_text = node["parts"]

    def handle_data(self, data):
        if self.skip or not data:
            return
        self.everything.append(data)
        if not self.stack:
            return
        for node in self.stack:
            node["parts"].append(data)
            node["len"] += len(data)
            if self.link:
                node["llen"] += len(data)


def _tidy_lines(text: str) -> str:
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    text = re.sub(r"\n\s*\n\s*\n+", "\n\n", text)
    lines = []
    for line in (x.strip() for x in text.splitlines()):
        if not line:
            continue
        toks = line.split(" ")
        # 丢掉「很多短词拼一行」的导航行
        if len(toks) >= 8 and sum(1 for t in toks if len(t) <= 4) / len(toks) > 0.7:
            continue
        # 丢掉导航按钮式的碎词：又短、又没有标点
        if len(line) < 12 and not re.search(r"[。！？，、；：\"\']", line):
            continue
        # 页脚/模板残留
        if line.startswith(("责任编辑", "海量资讯", "原标题", "免责声明", "版权所有")) or "@@" in line:
            continue
        lines.append(line)
    return "\n".join(lines).strip()


def extract_main_text(markup: str) -> str:
    """优先取正文容器，取不到就退回全文。"""
    parser = _MainTextParser()
    try:
        parser.feed(markup)
        parser.close()
    except Exception:  # noqa: BLE001
        return _tidy_lines(html_to_text(markup))
    src = parser.best_text if parser.best_score > 0 else parser.everything
    return _tidy_lines("".join(src))


def html_to_text(markup: str) -> str:
    parser = _TextExtractor()
    try:
        parser.feed(markup)
        parser.close()
    except Exception:  # noqa: BLE001
        pass
    text = "".join(parser.parts)
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    text = re.sub(r"\n\s*\n\s*\n+", "\n\n", text)
    text = "\n".join(line.strip() for line in text.splitlines())
    return text.strip()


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


def safe_url(url: str) -> str:
    """校验 URL：只允许 http/https，禁止内网/回环地址（防 SSRF）。"""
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
    if host in BLOCK_HOSTS or host.endswith(".local") or host.endswith(".internal"):
        raise ValueError(f"禁止访问本机/内网主机：{host}")

    if WEB.get("block_private", True):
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
                raise ValueError(f"禁止访问内网地址：{host} -> {addr}")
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


def _http_get(url: str, timeout: float | None = None) -> tuple[str, str, str]:
    """带逐跳校验的 GET（手动跟随重定向）。返回 (final_url, content_type, body_text)。"""
    cur = safe_url(url)
    if timeout is None:
        timeout = float(WEB.get("timeout", 15))
    for _ in range(MAX_REDIRECTS + 1):
        req = urllib.request.Request(cur, headers={
            "User-Agent": UA,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            "Accept-Encoding": "identity",
        })
        opener = _opener(no_redirect=True)
        try:
            resp = opener.open(req, timeout=timeout)
        except urllib.error.HTTPError as exc:
            if exc.code in (301, 302, 303, 307, 308):
                loc = exc.headers.get("Location") or ""
                if not loc:
                    raise ValueError(f"HTTP {exc.code} 但缺少 Location")
                cur = safe_url(urllib.parse.urljoin(cur, loc))
                continue
            err_body = ""
            try:
                err_body = _decode(exc.read(MAX_BYTES), None)
            except Exception:
                pass
            err = ValueError(f"HTTP {exc.code}：{cur}")
            err.body = err_body
            raise err
        # DNS 重绑定防护：连接建立后校验「真正连上的 IP」，
        # 防止 DNS 先返回公网 IP 骗过前置检查、真正连接时换成内网地址
        peer = _peer_ip(resp)
        # 走系统代理时 peer 是代理地址（常见 127.0.0.1:7890），不能当作目标 IP 判定
        if peer and WEB.get("block_private", True) and not WEB.get("use_system_proxy"):
            try:
                peer_ip = ipaddress.ip_address(peer)
            except ValueError:
                peer_ip = None
            if peer_ip is not None and _ip_blocked(peer_ip):
                try:
                    resp.close()
                except Exception:  # noqa: BLE001
                    pass
                err = ValueError(f"连接到的地址被拦截（疑似 DNS 重绑定）：{peer}")
                err.blocked = True
                raise err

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


def _clean_snippet(text: str) -> str:
    text = html_mod.unescape(text or "")
    text = re.sub(r"<[^>]+>", "", text)
    text = text.replace("\u2002", " ").replace("\u2003", " ")
    return re.sub(r"\s+", " ", text).strip()


_SEARCH_CACHE: dict[str, tuple[float, str]] = {}


def clear_search_cache() -> None:
    _SEARCH_CACHE.clear()
SEARCH_CACHE_TTL = 600          # 同一查询 10 分钟内复用，减少被限流
RELEVANCE_FLOOR = 0.34          # 低于此值认为结果不可信


def _query_tokens(query: str) -> set[str]:
    tokens = {w.lower() for w in re.findall(r"[a-z0-9_.+#-]{2,}", query.lower())}
    # 中文按标点/空格切成词块，只在块内做 bigram，避免生成跨词伪 token
    for run in re.findall(r"[\u4e00-\u9fff]+", query):
        if len(run) == 1:
            tokens.add(run)
            continue
        for i in range(len(run) - 1):
            tokens.add(run[i:i + 2])
    return tokens


def _row_score(query: str, row: tuple[str, str, str]) -> float:
    tokens = _query_tokens(query)
    if not tokens:
        return 1.0
    blob = " ".join(row).lower()
    return sum(1 for t in tokens if t in blob) / len(tokens)


def _filter_rows(query: str, rows: list[tuple[str, str, str]]) -> list[tuple[str, str, str]]:
    """丢掉与该行内容无关的条目，同一域名最多留 2 条。"""
    scored = [(_row_score(query, r), i, r) for i, r in enumerate(rows)]
    keep = [x for x in scored if x[0] >= 0.20]
    if not keep:
        # 一条都不达标时保留得分最高的几条，让上层按 _relevance 决定要不要用，
        # 而不是直接丢掉（同义改写常被判低分但其实是正确答案）
        keep = sorted(scored, key=lambda x: -x[0])[:3]
        if keep and keep[0][0] <= 0:
            return []
    keep.sort(key=lambda x: (-x[0], x[1]))
    seen: dict[str, int] = {}
    out = []
    for _score, _i, r in keep:
        try:
            host = urllib.parse.urlsplit(r[1]).netloc.split(":")[0]
        except Exception:  # noqa: BLE001
            host = ""
        if seen.get(host, 0) >= 2:
            continue
        seen[host] = seen.get(host, 0) + 1
        out.append(r)
    return out


def _relevance(query: str, rows: list[tuple[str, str, str]]) -> float:
    tokens = _query_tokens(query)
    if not tokens or not rows:
        return 0.0
    blob = " ".join(f"{t} {u} {s}" for t, u, s in rows).lower()
    hit = sum(1 for t in tokens if t in blob)
    return hit / len(tokens)


def _parse_rss(body: str, n: int) -> list[tuple[str, str, str]]:
    rows = []
    for it in re.findall(r"<item>(.*?)</item>", body, re.S):
        t = re.search(r"<title>(.*?)</title>", it, re.S)
        l = re.search(r"<link>(.*?)</link>", it, re.S)
        d = re.search(r"<description>(.*?)</description>", it, re.S)
        title = _clean_snippet(t.group(1)) if t else ""
        link = (l.group(1) if l else "").strip()
        desc = _clean_snippet(d.group(1)) if d else ""
        if title and link.startswith("http"):
            rows.append((title, link, desc))
        if len(rows) >= n:
            break
    return rows


def _parse_html(body: str, n: int) -> list[tuple[str, str, str]]:
    rows = []
    for b in re.findall(r'<li class="b_algo".*?</li>', body, re.S):
        h2 = re.search(r"<h2[^>]*>(.*?)</h2>", b, re.S)
        if not h2:
            continue
        a = re.search(r'<a[^>]+href="([^"]+)"', h2.group(1), re.S)
        title = _clean_snippet(h2.group(1))
        link = a.group(1) if a else ""
        p = re.search(r"<p[^>]*>(.*?)</p>", b, re.S)
        desc = _clean_snippet(p.group(1)) if p else ""
        if title and link.startswith("http"):
            rows.append((title, link, desc))
        if len(rows) >= n:
            break
    return rows


CN_STOP = ("请问", "帮我", "查一下", "搜一下", "搜索", "一下", "怎么样", "怎么办",
           "为什么", "什么", "如何", "是否", "最新", "相关", "消息", "新闻")


YEAR_RE = re.compile(r"(?:19|20)\d{2}\s*年?|\d{2,4}\s*年")


def _variants(q: str) -> list[str]:
    """把长查询拆成更容易命中的短关键词组合。"""
    out: list[str] = []

    # 1) 去年份（含「2026年」这种紧跟中文的写法）
    v = YEAR_RE.sub(" ", q)
    v = re.sub(r"\s+", " ", v).strip(" ，,。.!?、")
    if v and v != q:
        out.append(v)

    # 2) 去掉疑问词/口语词
    v2 = v or q
    for w in CN_STOP:
        v2 = v2.replace(w, " ")
    v2 = re.sub(r"\s+", " ", v2).strip()
    if v2 and v2 not in out:
        out.append(v2)

    # 3) 长中文串：取「头 3 字 + 尾 3 字」，例如 黄仁勋离职英伟达 -> 黄仁勋 英伟达
    src = v2 or q
    made = []
    for run in re.findall(r"[\u4e00-\u9fff]{5,}", src):
        made.append(run[:3] + " " + run[-3:])
    if made:
        v3 = src
        for run in re.findall(r"[\u4e00-\u9fff]{5,}", src):
            v3 = v3.replace(run, run[:3] + " " + run[-3:])
        v3 = re.sub(r"\s+", " ", v3).strip()
        if v3 and v3 not in out:
            out.append(v3)
    parts = src.split()
    if len(parts) > 3:
        v3 = " ".join(parts[:3])
        if v3 not in out:
            out.append(v3)
    if len(parts) > 2:
        v4 = " ".join(parts[:2])
        if v4 not in out:
            out.append(v4)

    return [x for x in out if x and x != q][:4]


def _parse_360(body: str, n: int) -> list[tuple[str, str, str]]:
    rows = []
    for b in re.findall(r'<li class="res-list.*?</li>', body, re.S):
        t = re.search(r"<h3[^>]*>(.*?)</h3>", b, re.S)
        u = re.search(r'data-mdurl="([^"]+)"', b)
        if not (t and u):
            continue
        title = _clean_snippet(t.group(1))
        link = u.group(1).strip()
        d = re.search(r'class="res-desc"[^>]*>(.*?)</(?:p|div|span)>', b, re.S)
        desc = _clean_snippet(d.group(1)) if d else ""
        if title and link.startswith("http"):
            rows.append((title, link, desc))
        if len(rows) >= n:
            break
    return rows


def _rrf_merge(rankings: list[list[tuple[str, str, str]]], k: int = 60) -> list[tuple[str, str, str]]:
    """Reciprocal Rank Fusion：score = Σ 1/(k + 排名)。

    多个引擎的排序各自有效但不可比，RRF 只用「名次」就能稳定融合，
    比直接拼接或按各自分数相加更鲁棒。
    """
    scores: dict[str, float] = {}
    keep: dict[str, tuple[str, str, str]] = {}
    for rows in rankings:
        for rank, row in enumerate(rows, 1):
            key = row[1].split("#")[0]
            keep.setdefault(key, row)
            scores[key] = scores.get(key, 0.0) + 1.0 / (k + rank)
    order = sorted(scores, key=lambda u: scores[u], reverse=True)
    return [keep[u] for u in order]


def _fetch_360_pool(query: str, pages: int) -> tuple[list[tuple[str, str, str]], str]:
    q = urllib.parse.quote(query)
    seen: set[str] = set()
    pool: list[tuple[str, str, str]] = []
    final = ""
    errors: list[str] = []
    got = False
    for idx in range(max(1, int(pages))):
        url = f"https://www.so.com/s?q={q}&pn={idx + 1}"
        try:
            final_url, _ctype, body = _http_get(url)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{type(exc).__name__}: {exc}"[:160])
            continue
        got = True
        if not final:
            final = final_url
        for row in _parse_360(body, 10):
            key = row[1].split("#")[0].split("?")[0]
            if key in seen:
                continue
            seen.add(key)
            pool.append(row)
    if not got and not pool:
        # 全部分页都请求失败：必须抛出原因，调用方才能区分「网络故障」和「没有结果」
        detail = "；".join(errors[-2:]) or "无响应"
        raise RuntimeError(f"360 请求失败：{detail}")
    return pool, final


_ENGINE_STATE: dict = {}   # 引擎健康度：fails / until(冷却到什么时候) / ok


def engine_pool() -> list[str]:
    """主引擎 + 兜底，去重后组成引擎池。"""
    main = str(WEB.get("engine") or "bing").strip().lower()
    fb = str(WEB.get("fallback") or "").strip().lower()
    pool = [main] if main else []
    if fb and fb not in ("none", "off", "") and fb not in pool:
        pool.append(fb)
    return pool


def engine_ready(name: str) -> bool:
    st = _ENGINE_STATE.get(name) or {}
    return float(st.get("until", 0)) <= time.time()


def engine_note(name: str, ok: bool) -> None:
    """记录一次成败；连续失败达到阈值就冷却一段时间（熔断）。"""
    st = _ENGINE_STATE.setdefault(name, {"fails": 0, "until": 0.0, "ok": 0})
    if ok:
        st["fails"] = 0
        st["until"] = 0.0          # 恢复正常就解除熔断
        st["ok"] = int(st.get("ok", 0)) + 1
        return
    st["fails"] = int(st.get("fails", 0)) + 1
    limit = max(1, int(WEB.get("engine_fail_limit", 2)))
    if st["fails"] >= limit:
        st["until"] = time.time() + float(WEB.get("engine_cooldown", 300))
        st["fails"] = 0


def engine_status() -> dict:
    now = time.time()
    out = {}
    for name in engine_pool():
        st = _ENGINE_STATE.get(name) or {}
        left = float(st.get("until", 0)) - now
        out[name] = {"ok": int(st.get("ok", 0)), "fails": int(st.get("fails", 0)),
                     "cooling": left > 0, "left": int(left) if left > 0 else 0}
    return out


def _fetch_pool(query: str, pages: int, engine: str | None = None,
                note: bool = True, with_engine: bool = False):
    """按引擎翻多页抓候选（每页 10 条），按 URL 去重。

    默认返回 ``(rows, final_url)``；``with_engine=True`` 时多返回一个真实引擎名
    （调用方需要显示来源时用，别再拿 final_url 当引擎名）。
    """
    def _ret(rows, final, name):
        if with_engine:
            return rows, final, name
        return rows, final

    def _one(eng: str) -> tuple[list[tuple[str, str, str]], str]:
        if eng == "360":
            return _fetch_360_pool(query, pages)
        q = urllib.parse.quote(query)
        seen: set[str] = set()
        rows: list[tuple[str, str, str]] = []
        final = ""
        got = False
        last_error = ""
        for idx in range(max(1, int(pages))):
            url = f"https://cn.bing.com/search?format=rss&q={q}&first={1 + idx * 10}"
            try:
                final_url, _ctype, body = _http_get(url)
            except Exception as exc:  # noqa: BLE001
                # 以前这里引用的是 web_search.scan() 里的局部 last_error，直接 NameError
                last_error = f"{type(exc).__name__}: {exc}"[:160]
                continue
            got = True
            if not final:
                final = final_url
            for row in _parse_rss(body, 10):
                key = row[1].split("#")[0]
                if key in seen:
                    continue
                seen.add(key)
                rows.append(row)
        if not got and not rows:
            raise RuntimeError(f"{eng} 请求失败：{last_error or '无响应'}")
        return rows, final

    if engine:
        # 显式指定引擎：按池里的一员看待，同样记健康
        name = str(engine).lower()
        try:
            rows, final = _one(name)
        except Exception:  # noqa: BLE001
            if note:
                engine_note(name, False)
            raise
        if note:
            engine_note(name, bool(rows))
        return _ret(rows, final, name)

    names = engine_pool() or ["bing"]
    last_exc = None
    for name in names:
        if not engine_ready(name):
            continue                      # 熔断中，直接跳过
        try:
            rows, final = _one(name)
        except Exception as exc:  # noqa: BLE001
            if note:
                engine_note(name, False)
            last_exc = exc
            continue
        if rows:
            if note:
                engine_note(name, True)
            return _ret(rows, final, name)
        if note:
            engine_note(name, False)      # 有响应但没结果，也算不健康
    if last_exc is not None:
        raise last_exc
    return _ret([], "", "")


def _fetch_rows(query: str, n: int) -> tuple[list[tuple[str, str, str]], str]:
    """先试 RSS，再试 HTML；两个市场各一次。返回 (rows, 最终 URL)。"""
    q = urllib.parse.quote(query)
    attempts = [
        ("https://cn.bing.com/search?format=rss&q=" + q, "rss"),
        ("https://www.bing.com/search?format=rss&q=" + q, "rss"),
        ("https://cn.bing.com/search?q=" + q + "&count=" + str(n + 3), "html"),
    ]
    best: tuple[list[tuple[str, str, str]], str] = ([], "")
    for url, kind in attempts:
        try:
            final, _ctype, body = _http_get(url)
        except Exception:  # noqa: BLE001
            continue
        rows = _parse_rss(body, n) if kind == "rss" else _parse_html(body, n)
        if rows and (not best[0] or len(rows) > len(best[0])):
            best = (rows, final)
        if rows and _relevance(query, rows) >= RELEVANCE_FLOOR:
            return rows, final
    return best


def _excerpt(url: str, limit: int) -> str:
    """抓一页正文并截断，失败返回空串。"""
    try:
        final, ctype, body = _http_get(url)
    except Exception as exc:  # noqa: BLE001
        return f"（抓取失败：{type(exc).__name__}）"
    is_html = "html" in (ctype or "").lower() or "<html" in body[:2000].lower()
    text = extract_main_text(body) if is_html else body
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if len(text) > limit:
        text = text[:limit] + "…"
    return text


def _pick_excerpts(picked, want: int, limit: int) -> list[str]:
    """正文摘录：优先不同域名，避免全是同一篇文章的转载。"""
    out: list[str] = []
    used: dict[str, int] = {}
    for title, link, _desc in picked:
        if len(out) >= want:
            break
        try:
            host = urllib.parse.urlsplit(link).netloc.split(":")[0].lower()
        except Exception:  # noqa: BLE001
            host = ""
        if used.get(host, 0) >= 1:      # 同一域名只抓一篇
            continue
        body = _excerpt(link, limit)
        if not body or body.startswith("（抓取失败"):
            continue
        used[host] = used.get(host, 0) + 1
        out.append(f"— {title}\n  {link}\n{body}")
    return out


def web_search(query: str, count: int = 5) -> str:
    q = (query or "").strip()
    if not q:
        raise ValueError("搜索词为空")
    n = max(1, min(int(count or 5), int(WEB.get("max_results", 5))))
    pages = max(1, int(WEB.get("scan_pages", 3)))

    # 缓存 key 必须包含影响结果的参数，否则改 count / 引擎池后会命中旧结果
    cache_key = "|".join([
        q, str(n), str(pages), ",".join(engine_pool()),
        "1" if WEB.get("jina", True) else "0",
        "1" if WEB.get("site_api", True) else "0",
    ])
    cached = _SEARCH_CACHE.get(cache_key)
    if cached and time.time() - cached[0] < SEARCH_CACHE_TTL:
        return cached[1]
    # 顺手清理过期条目与超量条目，避免长跑进程内存只涨不降
    if len(_SEARCH_CACHE) > 64:
        now = time.time()
        for k in [k for k, v in list(_SEARCH_CACHE.items()) if now - v[0] > SEARCH_CACHE_TTL]:
            _SEARCH_CACHE.pop(k, None)
        while len(_SEARCH_CACHE) > 64:
            _SEARCH_CACHE.pop(next(iter(_SEARCH_CACHE)))

    engines = engine_pool() or ["bing"]
    cooled = [e for e in engines if not engine_ready(e)]
    engines = [e for e in engines if engine_ready(e)]
    if not engines:                     # 全都在熔断：这次照旧试一遍
        engines = engine_pool() or ["bing"]
        cooled = []

    budget = float(WEB.get("search_budget", 90) or 90)
    deadline = time.time() + budget

    def scan(engine: str) -> dict:
        """单个引擎：主查询 + 若干关键词变体，返回该引擎最好的一批结果。"""
        best = {"rows": [], "final": "", "score": 0.0, "query": q, "pool": 0}
        tried: list[str] = []
        last_error = ""
        responded = False          # 该引擎是否至少成功完成过一次请求
        for k, alt in enumerate([q] + _variants(q)):
            if best["score"] >= RELEVANCE_FLOOR:
                break
            if time.time() > deadline:
                break
            if k:
                time.sleep(0.4)
            tried.append(alt)
            try:
                pool_rows, final = _fetch_pool(alt, pages if not k else max(1, pages - 1),
                                               engine, note=False)
            except Exception as exc:  # noqa: BLE001
                if not last_error:
                    last_error = f"{engine}: {type(exc).__name__}: {exc}"[:160]
                continue
            responded = True
            kept = _filter_rows(alt, pool_rows)
            sc = _relevance(alt, kept) if kept else 0.0
            if kept and sc > best["score"]:
                best = {"rows": kept, "final": final, "score": sc, "query": alt, "pool": len(pool_rows)}
        return {"engine": engine, **best, "tried": tried,
                "error": last_error, "responded": responded}

    # 引擎并行：谁慢都不拖累其它引擎
    results: list[dict] = []
    if len(engines) == 1:
        results = [scan(engines[0])]
    else:
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(4, len(engines))) as pool:
            for item in pool.map(scan, engines):
                results.append(item)

    for item in results:
        engine_note(item["engine"], bool(item["rows"]))
    tried_queries: list[str] = [tq for item in results for tq in item["tried"]]

    # RRF 融合：score = Σ 1/(k + 排名)，k 取 60（业界常用）
    rankings = [item["rows"] for item in results if item["rows"]]
    fused = _rrf_merge(rankings) if rankings else []
    fused_score = _relevance(q, fused) if fused else 0.0

    best = {"rows": [], "final": "", "score": 0.0, "engine": "", "query": q, "pool": 0}
    if fused and fused_score >= RELEVANCE_FLOOR:
        # 用融合结果；引擎归属取贡献最大的那个
        top_url = fused[0][1].split("#")[0]
        owner = ""
        for item in results:
            if any(r[1].split("#")[0] == top_url for r in item["rows"][:(n * 2)]):
                owner = item["engine"]
                break
        best = {"rows": fused, "final": (results[0]["final"] if results else ""),
                "score": fused_score, "engine": owner or (results[0]["engine"] if results else ""),
                "query": q, "pool": sum(item["pool"] for item in results)}
    else:
        # 融合后仍不够相关：退回「单引擎最好成绩」，保持旧行为
        for item in sorted(results, key=lambda x: x["score"], reverse=True):
            if item["rows"]:
                best = {"rows": item["rows"], "final": item["final"], "score": item["score"],
                        "engine": item["engine"], "query": item["query"], "pool": item["pool"]}
                break

    if not best["rows"] or best["score"] < RELEVANCE_FLOOR:
        tried = "、".join(dict.fromkeys(tried_queries))
        errs = [e for e in (item.get("error") for item in results) if e]
        responded = any(item.get("responded") for item in results)
        if results and not responded and errs:
            # 所有引擎都失败：这是网络/反爬故障，不能告诉模型"网上没有"
            raise ValueError("搜索引擎全部失败（网络或反爬故障，不是「网上没有」）："
                             + "；".join(str(e)[:100] for e in errs[:2]))
        text = (f"搜索：{q}\n"
                f"（已尝试「{tried}」，引擎有响应但没有足够相关的内容；结果已丢弃。"
                f"建议换「主体 事件」两个词再试，或直接说明无法核实）")
        _SEARCH_CACHE[cache_key] = (time.time(), text)
        return text

    picked = best["rows"][:n]
    engine_label = "Bing" if best["engine"] == "bing" else "360"
    lines = []
    if best["query"] != q:
        lines.append(f"（原查询「{q}」相关性不足，已自动改用「{best['query']}」重试）")
    if best["engine"] != engines[0]:
        lines.append(f"（{engines[0]} 无可用结果，已自动切到 {engine_label}）")
    if cooled:
        lines.append(f"（{'、'.join(cooled)} 连续失败已临时停用，稍后自动恢复）")
    used = "、".join(dict.fromkeys([x["engine"] for x in results if x["rows"]]))
    fused_note = f"{used} 融合" if len([x for x in results if x["rows"]]) > 1 else engine_label
    lines.append(f"搜索：{best['query']}（{fused_note}，候选 {best['pool']} 条，采用 {len(picked)} 条）")
    lines.append(f"来源：{best['final']}")
    lines.append("")
    for i, (title, link, desc) in enumerate(picked, 1):
        lines.append(f"{i}. {title}")
        lines.append(f"   {link}")
        if desc:
            lines.append(f"   {desc[:220]}")

    want = max(0, min(int(WEB.get("fetch_pages", 2)), len(picked)))
    if want:
        excerpts = _pick_excerpts(picked, want, int(WEB.get("fetch_chars", 1600)))
        if excerpts:
            lines.append("")
            lines.append("【正文摘录】")
            lines.extend(excerpts)
            lines.append("")

    text = "\n".join(lines).rstrip()
    _SEARCH_CACHE[cache_key] = (time.time(), text)
    return text


# --------------------------------------------------------------------------
# 浏览器渲染 / 站点接口 / 搜索兜底
# --------------------------------------------------------------------------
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
    if not IS_WIN:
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
        url = safe_url(url)
    except ValueError:
        return ""
    edge = find_edge()
    if not edge:
        return ""
    limit_kb = int(WEB.get("render_max_kb", 4096))
    timeout = float(WEB.get("render_timeout", 45))
    tmp = tempfile.mkdtemp(prefix="llama-render-")
    try:
        extra = [] if IS_WIN else ["--no-sandbox", "--disable-dev-shm-usage"]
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
    url = _strip_secrets(safe_url(url))   # 内网地址不给第三方，凭据也剥掉
    base = str(WEB.get("jina_base") or "https://r.jina.ai/").rstrip("/") + "/"
    target = base + url
    final, ctype, body = _http_get(target, timeout=max(float(WEB.get("timeout") or 15), 30))
    low = (ctype or "").lower()
    if "html" in low:
        return html_to_text(body)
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
            _, _, body = _http_get(api)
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
        safe_url(url)            # 内网/回环一律不搜
    except ValueError:
        return ""
    try:
        parsed = urllib.parse.urlparse(url)
        host = parsed.netloc.replace("www.", "")
        slug = parsed.path.strip("/").replace("/", " ").replace("-", " ").replace("_", " ")
        query = (hint or f"{host} {slug}").strip()[:80] or host
        fetched = _fetch_pool(
            query, max(1, int(WEB.get("scan_pages", 3))), None, with_engine=True)
        rows, _final = fetched[0], fetched[1]
        engine_name = fetched[2] if len(fetched) > 2 else ""
        if not rows:
            return ""
        picked = _filter_rows(query, rows)[:want] or rows[:want]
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
        return extract_main_text(body)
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
        final, ctype, body = _http_get(url)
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
            text = extract_main_text(html)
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


