# -*- coding: utf-8 -*-
"""工具路径解析/越界校验的单元测试。"""
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "panel"))
from core.paths import inside, resolve_path  # noqa: E402


class ResolvePathTest(unittest.TestCase):
    def setUp(self):
        base = Path(tempfile.mkdtemp(prefix="panel-paths-"))
        self.root = base / "workspace"
        self.root.mkdir()
        self.outside = base / "outside"
        self.outside.mkdir()
        (self.root / "a.txt").write_text("a", encoding="utf-8")
        (self.outside / "b.txt").write_text("b", encoding="utf-8")
        self.addCleanup(lambda: __import__("shutil").rmtree(base, ignore_errors=True))

    def test_relative_inside(self):
        self.assertEqual(resolve_path(str(self.root), "a.txt"), self.root / "a.txt")

    def test_absolute_inside(self):
        self.assertEqual(resolve_path(str(self.root), str(self.root / "a.txt")), self.root / "a.txt")

    def test_parent_escape_denied(self):
        with self.assertRaises(PermissionError):
            resolve_path(str(self.root), "../outside/b.txt")

    def test_absolute_outside_denied(self):
        with self.assertRaises(PermissionError):
            resolve_path(str(self.root), str(self.outside / "b.txt"))

    def test_full_permission_allows_outside(self):
        got = resolve_path(str(self.root), str(self.outside / "b.txt"), allow_outside=True)
        self.assertEqual(got, self.outside / "b.txt")

    def test_quoted_path(self):
        self.assertEqual(resolve_path(str(self.root), '"a.txt"'), self.root / "a.txt")

    def test_inside(self):
        self.assertTrue(inside(self.root, self.root / "a.txt"))
        self.assertFalse(inside(self.root, self.outside / "b.txt"))

    def test_symlink_escape_denied(self):
        link = self.root / "link-out"
        try:
            os.symlink(self.outside / "b.txt", link)
        except (OSError, NotImplementedError):
            self.skipTest("当前环境不支持创建符号链接")
        with self.assertRaises(PermissionError):
            resolve_path(str(self.root), "link-out")


if __name__ == "__main__":
    unittest.main()
