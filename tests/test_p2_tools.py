# -*- coding: utf-8 -*-
"""P2：搜索引擎失败路径不再 NameError / 全部失败要报网络故障 / 摘要显示真实引擎名。"""
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

import tools  # noqa: E402
from core import net as net_mod  # noqa: E402
from core import fetch as fetch_mod  # noqa: E402
from core import search as search_mod  # noqa: E402

RSS_OK = (
    '<rss><channel><item><title>alpha beta</title>'
    '<link>https://example.com/alpha</link>'
    '<description>alpha content</description></item></channel></rss>'
)


class _WebTestCase(unittest.TestCase):
    def setUp(self):
        self._web = dict(tools.WEB)
        self.addCleanup(self._restore_web)
        tools.WEB.update({
            "enabled": True,
            "engine": "bing",
            "fallback": "360",
            "scan_pages": 1,
            "search_budget": 10,
            "max_results": 3,
            "fetch_pages": 0,
            "fetch_chars": 400,
            "jina": False,
            "site_api": False,
        })
        search_mod.clear_search_cache()
        search_mod._ENGINE_STATE.clear()
        self.addCleanup(search_mod.clear_search_cache)
        self.addCleanup(search_mod._ENGINE_STATE.clear)

    def _restore_web(self):
        tools.WEB.clear()
        tools.WEB.update(self._web)


class SearchFailureTest(_WebTestCase):
    def test_fetch_pool_raises_runtime_error_not_name_error(self):
        with mock.patch.object(net_mod, "_http_get", side_effect=OSError("network down")):
            with self.assertRaises(RuntimeError) as ctx:
                search_mod._fetch_pool("alpha", 1, "bing")
        self.assertIn("network down", str(ctx.exception))
        self.assertIn("bing", str(ctx.exception))

    def test_360_fetch_pool_reports_failure(self):
        with mock.patch.object(net_mod, "_http_get", side_effect=OSError("network down")):
            with self.assertRaises(RuntimeError) as ctx:
                search_mod._fetch_pool("alpha", 1, "360")
        self.assertIn("360", str(ctx.exception))

    def test_all_engines_failed_branch_reachable(self):
        with mock.patch.object(net_mod, "_http_get", side_effect=OSError("network down")):
            with self.assertRaises(ValueError) as ctx:
                search_mod.web_search("alpha")
        message = str(ctx.exception)
        self.assertIn("搜索引擎全部失败", message)
        # 要提示这是网络/反爬故障，而不是「网上没有」
        self.assertIn("网络", message)
        self.assertIn("network down", message)

    def test_successful_search_is_cached(self):
        calls = []

        def fake_http(url, timeout=None):
            calls.append(url)
            return ("https://cn.bing.com/search", "application/rss+xml", RSS_OK)

        with mock.patch.object(net_mod, "_http_get", side_effect=fake_http):
            first = search_mod.web_search("alpha")
            after_first = len(calls)
            second = search_mod.web_search("alpha")
        self.assertIn("alpha beta", first)
        self.assertEqual(first, second)
        self.assertEqual(len(calls), after_first, "第二次同一查询应命中缓存，不再发网络请求")
        self.assertGreaterEqual(after_first, 1)


class SnippetEngineLabelTest(_WebTestCase):
    def test_shows_engine_name_not_final_url(self):
        rows = [("示例标题", "https://example.com/a", "示例描述")]
        fake_fetch = lambda *a, **k: (rows, "https://cn.bing.com/search?q=example", "bing")
        with mock.patch.object(net_mod, "safe_url", lambda url: url), \
             mock.patch.object(search_mod, "_fetch_pool", side_effect=fake_fetch):
            text = fetch_mod.search_snippets("https://example.com/page")
        first_line = text.splitlines()[0]
        self.assertIn("引擎：Bing", first_line)
        self.assertNotIn("https://", first_line)

    def test_360_engine_label(self):
        rows = [("示例标题", "https://example.com/a", "")]
        fake_fetch = lambda *a, **k: (rows, "https://www.so.com/s?q=x", "360")
        with mock.patch.object(net_mod, "safe_url", lambda url: url), \
             mock.patch.object(search_mod, "_fetch_pool", side_effect=fake_fetch):
            text = fetch_mod.search_snippets("https://example.com/page")
        self.assertIn("引擎：360", text.splitlines()[0])


if __name__ == "__main__":
    unittest.main()
