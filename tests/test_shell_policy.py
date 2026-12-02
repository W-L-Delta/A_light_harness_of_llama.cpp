# -*- coding: utf-8 -*-
"""D 尾巴的回归：shell 命令/目录白名单（默认不启用，配了才拦）。"""
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core import shellguard  # noqa: E402


class ParseAllowTest(unittest.TestCase):
    def test_empty_means_no_limit(self):
        self.assertEqual(shellguard.parse_allow(""), [])
        self.assertEqual(shellguard.parse_allow(None), [])
        self.assertEqual(shellguard.parse_allow("   "), [])

    def test_comma_and_semicolon(self):
        self.assertEqual(shellguard.parse_allow("git, ls;python"), ["git", "ls", "python"])

    def test_quotes_stripped(self):
        self.assertEqual(shellguard.parse_allow('"git", \'ls\''), ["git", "ls"])

    def test_paths_with_spaces_survive(self):
        # Windows 路径带空格：不能按空白拆
        got = shellguard.parse_allow(r"C:\Program Files\Git, D:\work dir")
        self.assertEqual(got, [r"C:\Program Files\Git", r"D:\work dir"])


class CommandProgramsTest(unittest.TestCase):
    def test_simple(self):
        self.assertEqual(shellguard.command_programs("git status"), ["git"])

    def test_full_path_and_suffix(self):
        self.assertEqual(
            shellguard.command_programs(r'"C:\Program Files\Git\git.exe" status'),
            ["git"],
        )
        self.assertEqual(shellguard.command_programs("/usr/bin/python3 x.py"), ["python3"])

    def test_each_segment_is_checked(self):
        # 关键：`git status; rm -rf /` 不能因为第一个词是 git 就放行
        self.assertEqual(shellguard.command_programs("git status; rm -rf /"), ["git", "rm"])
        self.assertEqual(shellguard.command_programs("git a && curl b"), ["git", "curl"])
        self.assertEqual(shellguard.command_programs("ls | grep x"), ["ls", "grep"])
        self.assertEqual(shellguard.command_programs("ls\nrm x"), ["ls", "rm"])

    def test_empty(self):
        self.assertEqual(shellguard.command_programs(""), [])
        self.assertEqual(shellguard.command_programs("   "), [])


class CheckPolicyTest(unittest.TestCase):
    def test_both_empty_allows_everything(self):
        self.assertIsNone(shellguard.check_policy("rm -rf /", "C:/tmp", [], []))

    def test_command_allow_list(self):
        allow = ["git", "ls"]
        self.assertIsNone(shellguard.check_policy("git status", "C:/tmp", allow, []))
        blocked = shellguard.check_policy("curl http://x", "C:/tmp", allow, [])
        self.assertIsNotNone(blocked)
        self.assertEqual(blocked["reason"], "command-not-allowed")
        self.assertIn("curl", blocked["error"])

    def test_second_segment_blocks(self):
        allow = ["git"]
        blocked = shellguard.check_policy("git status; curl http://x", "C:/tmp", allow, [])
        self.assertIsNotNone(blocked)
        self.assertIn("curl", blocked["error"])

    def test_case_insensitive_and_suffix(self):
        allow = ["git"]
        self.assertIsNone(shellguard.check_policy("GIT status", "C:/tmp", allow, []))
        self.assertIsNone(shellguard.check_policy("git.exe status", "C:/tmp", allow, []))

    def test_dir_allow_list(self):
        tmp = Path(tempfile.mkdtemp(prefix="shell-allow-"))
        self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
        inside_dir = tmp / "work"
        inside_dir.mkdir()
        outside = Path(tempfile.mkdtemp(prefix="shell-outside-"))
        self.addCleanup(lambda: shutil.rmtree(outside, ignore_errors=True))

        self.assertIsNone(shellguard.check_policy("ls", str(inside_dir), [], [str(tmp)]))
        blocked = shellguard.check_policy("ls", str(outside), [], [str(tmp)])
        self.assertIsNotNone(blocked)
        self.assertEqual(blocked["reason"], "dir-not-allowed")

    def test_hint_mentions_config_keys(self):
        blocked = shellguard.check_policy("curl x", "C:/tmp", ["git"], [])
        self.assertIn("allow_commands", blocked["hint"])
        blocked = shellguard.check_policy("ls", "C:/outside", [], ["C:/inside"])
        self.assertIn("allow_dirs", blocked["hint"])


class WhitelistBypassTest(unittest.TestCase):
    """以前只按 ; && || | 拆段，单个 & 和 $() 能绕过白名单。"""

    def test_single_ampersand_splits(self):
        self.assertEqual(shellguard.command_programs("git status & curl x"), ["git", "curl"])

    def test_single_ampersand_blocks(self):
        blocked = shellguard.check_policy("git status & curl x", "C:/tmp", ["git"], [])
        self.assertIsNotNone(blocked)
        self.assertIn("curl", blocked["error"])

    def test_command_substitution_fails_closed(self):
        for cmd in ("git status $(curl x)", "git status `curl x`"):
            blocked = shellguard.check_policy(cmd, "C:/tmp", ["git"], [])
            self.assertIsNotNone(blocked, cmd)
            self.assertEqual(blocked["reason"], "command-substitution")


if __name__ == "__main__":
    unittest.main()
