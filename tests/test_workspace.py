# -*- coding: utf-8 -*-
"""工作区路径规范化的单元测试。"""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "panel"))
from core.workspace import normalize_workspace  # noqa: E402


class NormalizeWorkspaceTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="panel-root-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(self.root, ignore_errors=True))

    def test_empty_uses_root_workspace(self):
        path, note = normalize_workspace("", self.root, is_win=False)
        self.assertEqual(path, str(self.root / "workspace"))
        self.assertEqual(note, "")

    def test_relative_resolves_against_root(self):
        target = self.root / "sub"
        target.mkdir()
        path, note = normalize_workspace("sub", self.root, is_win=False)
        self.assertEqual(path, str(target.resolve()))
        self.assertEqual(note, "")

    def test_missing_dir_note(self):
        path, note = normalize_workspace("missing", self.root, is_win=False)
        self.assertTrue(path.endswith("missing"))
        self.assertIn("不存在", note)

    def test_windows_path_on_linux_note(self):
        path, note = normalize_workspace(r"D:\llama工作区", self.root, is_win=False)
        self.assertIn("Windows 路径", note)
        self.assertIn("Linux", note)
        self.assertTrue(path)

    def test_windows_path_on_windows_has_no_linux_note(self):
        _, note = normalize_workspace(r"D:\llama工作区", self.root, is_win=True)
        self.assertNotIn("Linux", note)


if __name__ == "__main__":
    unittest.main()
