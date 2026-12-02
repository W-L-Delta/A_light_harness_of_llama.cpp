# -*- coding: utf-8 -*-
"""关窗退出时「保活状态」的记账：写标记 → 只消费一次 → 损坏可容忍。"""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

import app  # noqa: E402


class ExitKeepaliveTest(unittest.TestCase):
    def setUp(self):
        tmp = Path(tempfile.mkdtemp(prefix="exit-flag-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(tmp, ignore_errors=True))
        p = mock.patch.object(app, "EXIT_FLAG", tmp / "exit-keepalive.json")
        p.start()
        self.addCleanup(p.stop)

    def test_mark_true_is_consumed_once(self):
        app.mark_exit_keepalive(True)
        self.assertTrue(app.EXIT_FLAG.exists())
        self.assertTrue(app.take_exit_keepalive())
        # 消费后标记必须消失，否则下次启动会重复开启保活
        self.assertFalse(app.EXIT_FLAG.exists())
        self.assertFalse(app.take_exit_keepalive())

    def test_mark_false_means_nothing_to_restore(self):
        app.mark_exit_keepalive(False)
        self.assertFalse(app.take_exit_keepalive())

    def test_no_marker(self):
        self.assertFalse(app.take_exit_keepalive())

    def test_corrupt_marker_is_tolerated(self):
        app.EXIT_FLAG.write_text("{not json", encoding="utf-8")
        self.assertFalse(app.take_exit_keepalive())

    def test_mark_is_bool_normalized(self):
        app.mark_exit_keepalive("yes")   # 非 bool 也要能存成 True
        self.assertTrue(app.take_exit_keepalive())


if __name__ == "__main__":
    unittest.main()
