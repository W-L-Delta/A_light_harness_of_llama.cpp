"""HTML → 纯文本 / 正文提取，纯离线逻辑，不碰网络。"""
from __future__ import annotations

import re
from html.parser import HTMLParser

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
