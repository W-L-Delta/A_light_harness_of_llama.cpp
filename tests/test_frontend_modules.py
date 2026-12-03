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
import subprocess
import os
import shutil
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


def module_body(path: Path) -> list:
    """模块正文：剥掉 `(function () { ... })();` 包壳（没包壳就原样返回）。"""
    lines = path.read_text(encoding="utf-8").splitlines()
    if len(lines) >= 2 and lines[0].strip() == "(function () {" and lines[-1].strip() == "})();":
        return lines[1:-1]
    return lines


def declared_names(path: Path) -> dict:
    """模块顶层的声明（花括号深度 0）名字 -> 行号。

    这些文件有「整块缩进 2 空格」的书写风格，所以不能靠缩进判断层级，
    必须按花括号深度判断——否则会把函数体内的声明误判成全局。
    文件包进 IIFE 之后，顶层声明在剥壳后的第 0 层。
    """
    out = {}
    depth = 0
    for i, raw in enumerate(module_body(path), 1):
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


# IIFE 化的两个约定：包裹形式 + 显式导出清单
_WRAPPED_HEAD = "(function () {"
_WRAPPED_TAIL = "})();"
_EXPORT_MARK = "// ---- 显式导出"
EXPORT_ASSIGN = re.compile(r'^  window\.([A-Za-z_$][\w$]*)\s*=\s*\1;')
EXPORT_DEFINE = re.compile(r'^  Object\.defineProperty\(window,\s*"([A-Za-z_$][\w$]*)"')

# 这些文件本身就是一个完整闭包（主题引擎 / 词条表 / 启动脚本 / 首屏配色），不需要再包
# theme-boot.js 还要在 <head> 里同步跑完，也不能等别的模块，所以不套统一的 IIFE + 导出清单
SELF_ISOLATED = {"skins.js", "i18n.js", "init.js", "theme-boot.js"}


def is_wrapped(path: Path) -> bool:
    lines = path.read_text(encoding="utf-8").splitlines()
    return bool(lines) and lines[0].strip() == _WRAPPED_HEAD and lines[-1].strip() == _WRAPPED_TAIL


def exported_names(path: Path) -> dict:
    """显式导出清单里的名字 -> 行号（只认 IIFE 顶层的两空格缩进）。"""
    out = {}
    for i, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        m = EXPORT_ASSIGN.match(line) or EXPORT_DEFINE.match(line)
        if m:
            out.setdefault(m.group(1), i)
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

    def test_every_module_is_referenced_by_html(self):
        """拆出来的模块必须真的被 HTML 加载 —— 只加文件不加 <script> 会静默不生效。"""
        pairs = [
            (ROOT / "web" / "assets" / "chat", ROOT / "web" / "chat.html", "/assets/chat/"),
            (ROOT / "panel" / "assets" / "ui", ROOT / "panel" / "ui.html", "/ui-assets/ui/"),
        ]
        for folder, page, prefix in pairs:
            html = page.read_text(encoding="utf-8")
            missing = []
            for path in sorted(folder.glob("*.js")):
                if path.name in SELF_ISOLATED:
                    continue
                if f"{prefix}{path.name}" not in html:
                    missing.append(path.name)
            self.assertEqual(missing, [], f"{page.name} 没有引用：{missing}")

    def test_every_module_is_wrapped(self):
        """每个模块都必须包进 IIFE 并带显式导出清单（§11.2 的命名空间化）。"""
        chat = ROOT / "web" / "assets" / "chat"
        offenders = []
        for path in sorted(chat.glob("*.js")):
            if path.name in SELF_ISOLATED:
                continue
            text = path.read_text(encoding="utf-8")
            if not is_wrapped(path):
                offenders.append(f"{path.name}: 没包 `(function () {{ ... }})();`")
            elif _EXPORT_MARK not in text:
                offenders.append(f"{path.name}: 缺少显式导出清单")
            elif not exported_names(path):
                offenders.append(f"{path.name}: 导出清单是空的")
        self.assertEqual(offenders, [], "模块没按约定隔离：\n  " + "\n  ".join(offenders))

    def test_exports_are_unique_across_files(self):
        """导出清单是新的「全局表面」：同名导出会互相覆盖，必须唯一。"""
        chat = ROOT / "web" / "assets" / "chat"
        owners, dupes = {}, []
        for path in sorted(chat.glob("*.js")):
            for name, lineno in exported_names(path).items():
                if name in owners and owners[name][0] != path.name:
                    dupes.append(f"{name}: {owners[name][0]}:{owners[name][1]} 与 "
                                 f"{path.name}:{lineno}")
                else:
                    owners[name] = (path.name, lineno)
        self.assertEqual(dupes, [], "导出重名：\n  " + "\n  ".join(dupes))

    def test_policy_loads_before_tools(self):
        urls = [u for u, _ in page_scripts(ROOT / "web" / "chat.html")]
        self.assertIn("/assets/chat/tools-policy.js", urls)
        self.assertLess(urls.index("/assets/chat/tools-policy.js"),
                        urls.index("/assets/chat/tools.js"),
                        "tools-policy.js 必须在 tools.js 之前加载")

    def test_26_sync_lists_cover_chat_modules(self):
        """26-update-ui.sh 的同步清单必须覆盖聊天页用到的每个脚本。

        清单现在是运行时按目录生成的（find panel web），所以直接跑 `--list` 拿真实结果，
        比在脚本文本里搜路径可靠——手写清单正是拆模块后漏文件的老坑。
        """
        script = ROOT / "scripts" / "linux" / "26-update-ui.sh"
        want = []
        for url, path in page_scripts(ROOT / "web" / "chat.html"):
            want.append("web/assets/" + url[len("/assets/"):])
        bash = shutil.which("bash")
        listed = None
        if bash:
            # Windows 上的 Git Bash 默认 PATH 里没有 coreutils/find，
            # 把它的 usr/bin 补进去，脚本里的 dirname/date/find 才能用
            env = os.environ.copy()
            git_root = Path(bash).parent.parent
            for cand in (git_root / "usr" / "bin", Path(bash).parent):
                if cand.is_dir():
                    env["PATH"] = str(cand) + os.pathsep + env.get("PATH", "")
            try:
                proc = subprocess.run([bash, str(script), "--list"],
                                      capture_output=True, text=True, timeout=60, env=env)
                if proc.returncode == 0 and proc.stdout.strip():
                    listed = set(proc.stdout.split())
            except OSError:
                listed = None
        if listed is not None:
            missing = [rel for rel in want if rel not in listed]
        else:
            # 没有可用 bash（部分 Windows CI）：退化为确认清单是动态生成的
            text = script.read_text(encoding="utf-8")
            self.assertIn("find panel web", text)
            missing = []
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
