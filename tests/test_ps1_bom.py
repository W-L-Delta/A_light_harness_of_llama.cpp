# -*- coding: utf-8 -*-
"""守卫：PowerShell 脚本必须带 UTF-8 BOM。

Windows PowerShell 5.1 在没有 BOM 时按系统 ANSI（中文系统是 GBK）读脚本，
中文注释/字符串会被拆成乱码，某个字节恰好是 `"` 或 `}` 就直接语法错误、
脚本根本跑不起来（2026-12 重装时 setup.ps1 就是这样挂的）。
"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BOM = b"\xef\xbb\xbf"


def ps1_files():
    for p in ROOT.rglob("*.ps1"):
        if ".git" in p.parts:
            continue
        yield p


class Ps1BomTest(unittest.TestCase):
    def test_every_ps1_has_utf8_bom(self):
        bad = []
        for p in ps1_files():
            data = p.read_bytes()
            if not data.startswith(BOM):
                bad.append(str(p.relative_to(ROOT)))
        self.assertEqual(bad, [], "这些 .ps1 缺 UTF-8 BOM，PowerShell 5.1 会读成乱码：\n  "
                         + "\n  ".join(bad))

    def test_files_are_valid_utf8(self):
        for p in ps1_files():
            p.read_bytes().decode("utf-8")   # 解析失败会直接抛 UnicodeDecodeError


if __name__ == "__main__":
    unittest.main()
