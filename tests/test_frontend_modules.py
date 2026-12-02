# -*- coding: utf-8 -*-
"""前端模块化守卫：全局重名 / 加载顺序 / 三处同步。

背景（§11.2）：聊天页和控制台都是 classic script，共享全局作用域，靠 HTML 里的
<script> 顺序维系。这种结构有两个具体风险，这里都做成可回归的检查：

1. **跨文件重名**：两个文件都 `const X` → 后者静默覆盖前者（或直接报错）。
2. **三处不同步**：新增前端模块必须同时改 HTML、`26-update-ui.sh` 的两份清单，
   漏一处就会出现「本地能跑、Linux 装完少文件」。

只做静态分析，不需要浏览器。
"""
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

SCRIPT_SRC = re.compile(r'<script[^>]+src="(/assets/[^"]+)"')
DECL = re.compile(
    r"^[ \t]*(?:async\s+)?function\s+([A-Za-z_$][\w$]*)"
    r"|^[ \t]*(?:const|let|var)\s+([A-Za-z_$][\w$]*)"
)

# 去掉行注释与字符串字面量，避免把里面的花括号/关键字算进去
_STRINGS = re.compile(r"'(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\"|`(?:[^`\\]|\\.)*`")


def _clean(line: str) -> str:
    line = _STRINGS.sub("''", line)
    idx = line.find("//")
    return line[:idx] if idx >= 0 else line


def declared_names(path: Path) -> dict:
    """真正的顶层声明（花括号深度 0）名字 -> 行号。

    这些文件有「整块缩进 2 空格」的书写风格，所以不能靠缩进判断层级，
    必须按花括号深度判断——否则会把函数体内的声明误判成全局。
    """
    out = {}
    depth = 0
    for i, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = _clean(raw)
        if depth == 0:
            m = DECL.match(line)
            if m:
                name = m.group(1) or m.group(2)
                out.setdefault(name, i)
        depth += line.count("{") - line.count("}")
        if depth < 0:
            depth = 0
    return out


def page_scripts(html: Path) -> list:
    """按 HTML 里的出现顺序返回 (url, 磁盘路径)。"""
    text = html.read_text(encoding="utf-8")
    out = []
    for url in SCRIPT_SRC.findall(text):
        if not url.startswith("/assets/") or not url.endswith(".js"):
            continue          # vendor / katex 之类不算
        rel = url[len("/assets/"):]
        out.append((url, ROOT / "web" / "assets" / rel))
    return out


class ChatGlobalsTest(unittest.TestCase):
    def test_no_duplicate_top_level_names(self):
        owners = {}
        dupes = []
        for url, path in page_scripts(ROOT / "web" / "chat.html"):
            if not path.exists():
                self.fail(f"chat.html 引用了不存在的脚本：{url}")
            for name, lineno in declared_names(path).items():
                if name in owners and owners[name][0] != path.name:
                    dupes.append(f"{name}: {owners[name][0]}:{owners[name][1]} 与 "
                                 f"{path.name}:{lineno}")
                else:
                    owners[name] = (path.name, lineno)
        self.assertEqual(dupes, [], "聊天页跨文件重名：\n  " + "\n  ".join(dupes))

    def test_policy_loads_before_tools(self):
        urls = [u for u, _ in page_scripts(ROOT / "web" / "chat.html")]
        self.assertIn("/assets/chat/tools-policy.js", urls)
        self.assertLess(urls.index("/assets/chat/tools-policy.js"),
                        urls.index("/assets/chat/tools.js"),
                        "tools-policy.js 必须在 tools.js 之前加载")

    def test_26_sync_lists_cover_chat_modules(self):
        sh = (ROOT / "scripts" / "linux" / "26-update-ui.sh").read_text(encoding="utf-8")
        missing = []
        for url, path in page_scripts(ROOT / "web" / "chat.html"):
            rel = "web/assets/" + url[len("/assets/"):]
            if rel not in sh:
                missing.append(rel)
        self.assertEqual(missing, [], "26-update-ui.sh 的清单漏了：\n  " + "\n  ".join(missing))


class ConsoleGlobalsTest(unittest.TestCase):
    def test_no_duplicate_top_level_names(self):
        html = ROOT / "panel" / "ui.html"
        text = html.read_text(encoding="utf-8")
        urls = [u for u in SCRIPT_SRC.findall(text) if u.startswith("/ui-assets/")]
        owners, dupes = {}, []
        for url in urls:
            path = ROOT / "panel" / "assets" / url[len("/ui-assets/"):]
            if not path.exists():
                self.fail(f"ui.html 引用了不存在的脚本：{url}")
            for name, lineno in declared_names(path).items():
                if name in owners and owners[name][0] != path.name:
                    dupes.append(f"{name}: {owners[name][0]}:{owners[name][1]} 与 "
                                 f"{path.name}:{lineno}")
                else:
                    owners[name] = (path.name, lineno)
        self.assertEqual(dupes, [], "控制台跨文件重名：\n  " + "\n  ".join(dupes))


class SharedInvariantsTest(unittest.TestCase):
    def test_chat_and_console_pages_have_distinct_dollar(self):
        """$ 在 chat 是 getElementById、console 是 querySelector —— 两边语义不同，不能混。"""
        chat_core = (ROOT / "web" / "assets" / "chat" / "core.js").read_text(encoding="utf-8")
        ui_core = (ROOT / "panel" / "assets" / "ui" / "core.js").read_text(encoding="utf-8")
        self.assertIn("getElementById", chat_core)
        self.assertIn("querySelector", ui_core)

    def test_chat_files_stay_classic_scripts(self):
        """§11.2 的取舍：不引入构建。出现 import/export 说明有人改成了 ES module，
        那会破坏 WebView2/browser 下「直接拷贝文件即可运行」的部署方式。"""
        offenders = []
        for path in sorted((ROOT / "web" / "assets" / "chat").glob("*.js")):
            for i, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if re.match(r"^\s*(import\s+[\w{*]|export\s+(default|const|function|class)\b)", line):
                    offenders.append(f"{path.name}:{i}: {line.strip()[:60]}")
        self.assertEqual(offenders, [], "聊天页应保持 classic script：\n  " + "\n  ".join(offenders))


if __name__ == "__main__":
    unittest.main()
