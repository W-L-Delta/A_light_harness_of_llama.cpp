# -*- coding: utf-8 -*-
"""回归：shell 工具的超时必须真的生效，不能被「孙进程握住 stdout」拖住。

背景（v0.2.4 发版前审计）：旧实现用 subprocess.run(capture_output=True, timeout=60)。
Windows 上 run() 超时后是 kill 再 communicate()，而那个 communicate 不带超时——
命令留下的子进程只要还握着管道，就会一直等到它退出（实测 timeout=1 实际等 8 秒）。
现在改成输出重定向到临时文件 + Popen.wait(timeout)，这里用一个「父进程和孙进程都长睡」
的命令盯住它。
"""
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

import tools  # noqa: E402

GRANDCHILD = "import time;time.sleep(30)"
PARENT = (
    "import subprocess,sys,time;"
    "subprocess.Popen([sys.executable,'-c','" + GRANDCHILD + "']);"
    "print('parent-start', flush=True);"
    "time.sleep(30)"
)
CMD = f'python -c "{PARENT}"'


class ShellTimeoutTest(unittest.TestCase):
    def test_timeout_returns_promptly_with_grandchild_holding_pipe(self):
        with mock.patch.object(tools, "SHELL_TIMEOUT", 2):
            t0 = time.time()
            code, body, timed_out = tools._run_shell(CMD, "")
            elapsed = time.time() - t0
        self.assertTrue(timed_out, "应当判定为超时")
        self.assertLess(elapsed, 10, f"超时后仍在等子进程（耗时 {elapsed:.1f}s）")
        self.assertIn("parent-start", body, "命令前期的输出应当保留下来")

    def test_normal_command_still_returns(self):
        with mock.patch.object(tools, "SHELL_TIMEOUT", 20):
            t0 = time.time()
            code, body, timed_out = tools._run_shell("echo hello-shell", "")
            elapsed = time.time() - t0
        self.assertFalse(timed_out)
        self.assertLess(elapsed, 15)
        self.assertIn("hello-shell", body)


if __name__ == "__main__":
    unittest.main()
