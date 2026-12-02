# -*- coding: utf-8 -*-
"""C 尾巴的回归：每引擎独立超时 + 引擎健康度细分（含最后错误原因）。"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core import providers, search  # noqa: E402
from core.webconf import WEB  # noqa: E402


class _WebState(unittest.TestCase):
    """每个用例都从一份干净的 WEB 开始，结束后还原。"""

    def setUp(self):
        self._saved = dict(WEB)
        self._state = dict(search._ENGINE_STATE)

        def restore():
            WEB.clear()
            WEB.update(self._saved)
            search._ENGINE_STATE.clear()
            search._ENGINE_STATE.update(self._state)
        self.addCleanup(restore)


class EngineTimeoutTest(_WebState):
    def test_falls_back_to_global_timeout(self):
        WEB.pop("timeout_searxng", None)
        WEB["timeout"] = 12
        self.assertEqual(providers.engine_timeout("searxng"), 12.0)

    def test_per_engine_override_wins(self):
        WEB["timeout"] = 30
        WEB["timeout_arxiv"] = 5
        self.assertEqual(providers.engine_timeout("arxiv"), 5.0)
        self.assertEqual(providers.engine_timeout("wiki"), 30.0)

    def test_clamped_to_sane_range(self):
        WEB["timeout_wiki"] = 0.5
        self.assertEqual(providers.engine_timeout("wiki"), 2.0)
        WEB["timeout_wiki"] = 9999
        self.assertEqual(providers.engine_timeout("wiki"), 120.0)

    def test_garbage_value_falls_back(self):
        WEB["timeout_hn"] = "abc"
        self.assertEqual(providers.engine_timeout("hn"), 15.0)
        WEB["timeout_hn"] = ""
        self.assertEqual(providers.engine_timeout("hn"), float(WEB.get("timeout", 15)))

    def test_every_engine_has_a_timeout(self):
        for name in ("searxng", "custom", "wiki", "github", "arxiv", "hn"):
            self.assertGreater(providers.engine_timeout(name), 0, name)


class EngineHealthTest(_WebState):
    def test_failure_records_reason_and_success_clears_it(self):
        search.engine_note("searxng", False, "连接被拒绝")
        st = search.engine_status()["searxng"]
        self.assertEqual(st["lastError"], "连接被拒绝")
        search.engine_note("searxng", True)
        self.assertNotIn("lastError", search.engine_status()["searxng"])

    def test_reason_is_truncated(self):
        search.engine_note("wiki", False, "x" * 500)
        self.assertLessEqual(len(search.engine_status()["wiki"]["lastError"]), 160)

    def test_unconfigured_searxng_is_still_listed(self):
        WEB["searxng"] = ""
        st = search.engine_status()
        self.assertIn("searxng", st)
        self.assertFalse(st["searxng"]["configured"])

    def test_configured_flag_when_set(self):
        WEB["searxng"] = "http://127.0.0.1:8888"
        self.assertTrue(search.engine_status()["searxng"]["configured"])

    def test_cooling_after_fail_limit(self):
        WEB["engine_fail_limit"] = 1
        WEB["engine_cooldown"] = 60
        search.engine_note("wiki", False, "boom")
        st = search.engine_status()["wiki"]
        self.assertTrue(st["cooling"])
        self.assertGreater(st["left"], 0)

    def test_success_count_increments(self):
        search.engine_note("hn", True)
        self.assertEqual(search.engine_status()["hn"]["ok"], 1)


if __name__ == "__main__":
    unittest.main()
