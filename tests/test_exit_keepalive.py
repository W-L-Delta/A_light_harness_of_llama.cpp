# -*- coding: utf-8 -*-
"""关窗退出时「保活状态」的记账：写标记 → 只消费一次 → 损坏可容忍。

拆分后实现住在 core/keepalive.py，patch 目标也是它自己的 EXIT_FLAG。
"""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

import app  # noqa: E402
from core import keepalive  # noqa: E402


class ExitKeepaliveTest(unittest.TestCase):
    def setUp(self):
        tmp = Path(tempfile.mkdtemp(prefix="exit-flag-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(tmp, ignore_errors=True))
        p = mock.patch.object(keepalive, "EXIT_FLAG", tmp / "exit-keepalive.json")
        p.start()
        self.addCleanup(p.stop)

    def test_mark_true_is_consumed_once(self):
        keepalive.mark_exit_keepalive(True)
        self.assertTrue(keepalive.EXIT_FLAG.exists())
        self.assertTrue(keepalive.take_exit_keepalive())
        # 消费后标记必须消失，否则下次启动会重复开启保活
        self.assertFalse(keepalive.EXIT_FLAG.exists())
        self.assertFalse(keepalive.take_exit_keepalive())

    def test_mark_false_means_nothing_to_restore(self):
        keepalive.mark_exit_keepalive(False)
        self.assertFalse(keepalive.take_exit_keepalive())

    def test_no_marker(self):
        self.assertFalse(keepalive.take_exit_keepalive())

    def test_corrupt_marker_is_tolerated(self):
        keepalive.EXIT_FLAG.write_text("{not json", encoding="utf-8")
        self.assertFalse(keepalive.take_exit_keepalive())

    def test_mark_is_bool_normalized(self):
        keepalive.mark_exit_keepalive("yes")   # 非 bool 也要能存成 True
        self.assertTrue(keepalive.take_exit_keepalive())

    def test_app_module_reexports_for_routes(self):
        """路由走 A.mark_exit_keepalive，别名必须还指向同一份实现。"""
        self.assertIs(app.mark_exit_keepalive, keepalive.mark_exit_keepalive)
        self.assertIs(app.take_exit_keepalive, keepalive.take_exit_keepalive)
        self.assertTrue(str(app.EXIT_FLAG).endswith("exit-keepalive.json"))


if __name__ == "__main__":
    unittest.main()
