# -*- coding: utf-8 -*-
"""仓库链接守卫：项目改过名，旧仓库名不能残留在任何会被打包的文本里。

背景（2026-12-02）：仓库改名为 `llama-local-chat`。README 改完后，Linux 安装脚本
`install-linux.sh` 里还留着旧仓库名的 raw URL 和 `REPO=` 默认值，导致发出去的
Linux 包里下载地址还是旧名（详见 git 历史）。

这里做两件事：
1. 全仓库文本文件不得出现旧仓库名；
2. README 与 Linux 安装脚本必须用当前规范名。
"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CANONICAL = "https://github.com/W-L-Delta/llama-local-chat"
# 用拼接避免这个文件自己命中「旧名」检查
OLD_NAMES = ("A_" + "light_harness_of_llama", "an_ui_" + "of_llama")

TEXT_EXTS = {".md", ".py", ".ps1", ".sh", ".cmd", ".cs", ".js", ".html", ".css",
             ".json", ".yml", ".yaml", ".toml", ".ini", ".cfg", ".txt"}
SKIP_DIRS = {".git", "dist", "vendor", "__pycache__", "data", "backups", "legacy",
             "node_modules", "bin", "models"}
SKIP_SUFFIX = {".png", ".jpg", ".jpeg", ".webp", ".ico", ".woff2", ".gguf", ".zip", ".exe"}


def text_files():
    for path in ROOT.rglob("*"):
        if not path.is_file() or path.suffix.lower() in SKIP_SUFFIX:
            continue
        if path.suffix.lower() not in TEXT_EXTS:
            continue
        parts = set(path.relative_to(ROOT).parts[:-1])
        if parts & SKIP_DIRS:
            continue
        try:
            if path.stat().st_size > 2 * 1024 * 1024:
                continue
        except OSError:
            continue
        yield path


class RepoNameTest(unittest.TestCase):
    def test_no_stale_repo_names(self):
        bad = []
        for path in text_files():
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            for old in OLD_NAMES:
                if old in text:
                    bad.append(f"{path.relative_to(ROOT)}（出现 {old}…）")
        self.assertEqual(bad, [], "仓库里还有旧仓库名，打包后链接会失效：\n  " + "\n  ".join(bad))

    def test_readme_uses_canonical_repo(self):
        for rel in ("README.md", "README.en.md"):
            text = (ROOT / rel).read_text(encoding="utf-8")
            self.assertIn(CANONICAL, text, f"{rel} 里缺少当前仓库规范链接 {CANONICAL}")

    def test_linux_installer_uses_canonical_repo(self):
        # main（Windows 发布分支）不带 Linux 安装脚本；在 main 上跳过
        path = ROOT / "scripts" / "install-linux.sh"
        if not path.exists():
            self.skipTest("当前分支不含 Linux 安装脚本（main）")
        text = path.read_text(encoding="utf-8")
        self.assertIn(CANONICAL + ".git", text, "install-linux.sh 的 REPO 默认值不是当前仓库名")
        self.assertIn(CANONICAL.replace("github.com", "raw.githubusercontent.com"), text,
                      "install-linux.sh 注释里的 raw 下载地址不是当前仓库名")


if __name__ == "__main__":
    unittest.main()
