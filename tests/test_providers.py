# -*- coding: utf-8 -*-
"""搜索 provider 层：SearXNG / 自定义 JSON API / 垂类接口 / 搜索链顺序。"""
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core import net, providers, search, webconf  # noqa: E402


class _WebCase(unittest.TestCase):
    KEYS = ("searxng", "custom_api", "custom_api_headers", "engine", "fallback")

    def setUp(self):
        self._saved = {k: webconf.WEB.get(k) for k in self.KEYS}
        self.addCleanup(self._restore)

    def _restore(self):
        for k, v in self._saved.items():
            webconf.WEB[k] = v

    def set_web(self, **kw):
        for k, v in kw.items():
            webconf.WEB[k] = v


class RowsParsingTest(unittest.TestCase):
    def test_bare_array(self):
        rows = providers.rows_from_payload(
            [{"title": "T", "url": "https://a.example/x", "content": "C"}], 5)
        self.assertEqual(rows, [("T", "https://a.example/x", "C")])

    def test_results_and_hits_shapes(self):
        self.assertEqual(
            providers.rows_from_payload({"results": [{"title": "A", "link": "https://a/1"}]}, 5)[0][1],
            "https://a/1")
        self.assertEqual(
            providers.rows_from_payload({"hits": [{"title": "B", "url": "https://b/2"}]}, 5)[0][1],
            "https://b/2")

    def test_nested_web_results(self):
        payload = {"web": {"results": [{"name": "N", "url": "https://n/3", "snippet": "S"}]}}
        self.assertEqual(providers.rows_from_payload(payload, 5), [("N", "https://n/3", "S")])

    def test_skips_entries_without_http_url(self):
        rows = providers.rows_from_payload(
            [{"title": "bad", "url": "javascript:alert(1)"},
             {"title": "good", "url": "https://ok/4"}], 5)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][1], "https://ok/4")

    def test_limits_to_n(self):
        payload = [{"title": str(i), "url": f"https://x/{i}"} for i in range(10)]
        self.assertEqual(len(providers.rows_from_payload(payload, 3)), 3)


class SearxngTest(_WebCase):
    def test_fetch_parses_results(self):
        self.set_web(searxng="http://127.0.0.1:8888/")
        body = json.dumps({"results": [
            {"title": "Hello", "url": "https://ex/1", "content": "snippet"}]})
        with mock.patch.object(net, "_http_get", return_value=("u", "application/json", body)) as m:
            rows = providers.searxng_fetch("q", 5)
        self.assertEqual(rows, [("Hello", "https://ex/1", "snippet")])
        asked = m.call_args[0][0]
        self.assertTrue(asked.startswith("http://127.0.0.1:8888/search?"))
        self.assertIn("format=json", asked)
        # 本机地址必须放行 SSRF 拦截，否则 SearXNG 根本连不上
        self.assertTrue(m.call_args[1].get("trusted_local"))

    def test_non_json_reports_settings_hint(self):
        self.set_web(searxng="http://127.0.0.1:8888")
        with mock.patch.object(net, "_http_get", return_value=("u", "text/html", "<html>403</html>")):
            with self.assertRaises(RuntimeError) as ctx:
                providers.searxng_fetch("q", 5)
        self.assertIn("JSON", str(ctx.exception))

    def test_not_configured(self):
        self.set_web(searxng="")
        with self.assertRaises(RuntimeError):
            providers.searxng_fetch("q", 5)

    def test_provider_error_becomes_runtimeerror(self):
        self.set_web(searxng="http://127.0.0.1:8888")
        with mock.patch.object(net, "_http_get", side_effect=OSError("refused")):
            with self.assertRaises(RuntimeError) as ctx:
                providers.searxng_fetch("q", 5)
        self.assertIn("refused", str(ctx.exception))


class CustomApiTest(_WebCase):
    def test_template_substitution_and_headers(self):
        self.set_web(custom_api="https://api.example/s?q={q}&n={n}",
                     custom_api_headers="X-API-Key: k1; Accept: application/json")
        body = json.dumps([{"title": "T", "url": "https://r/1", "description": "D"}])
        with mock.patch.object(net, "_http_get", return_value=("u", "application/json", body)) as m:
            rows = providers.custom_fetch("hello world", 3)
        self.assertEqual(rows[0][1], "https://r/1")
        url = m.call_args[0][0]
        self.assertIn("q=hello%20world", url)
        self.assertIn("n=3", url)
        self.assertEqual(m.call_args[1]["headers"]["X-API-Key"], "k1")
        self.assertEqual(m.call_args[1]["headers"]["Accept"], "application/json")

    def test_template_without_placeholder_appends_q(self):
        self.set_web(custom_api="https://api.example/s?fmt=json", custom_api_headers="")
        with mock.patch.object(net, "_http_get", return_value=(
                "u", "json", '[{"title":"T","url":"https://r/1"}]')) as m:
            providers.custom_fetch("abc", 3)
        self.assertIn("q=abc", m.call_args[0][0])

    def test_non_json_is_runtimeerror(self):
        self.set_web(custom_api="https://api.example/s?q={q}", custom_api_headers="")
        with mock.patch.object(net, "_http_get", return_value=("u", "text/plain", "nope")):
            with self.assertRaises(RuntimeError):
                providers.custom_fetch("abc", 3)


class VerticalRoutingTest(unittest.TestCase):
    def test_intent_detection(self):
        self.assertEqual(providers.vertical_hits("什么是 llama.cpp"), ["wiki"])
        self.assertEqual(providers.vertical_hits("github 上的 kv cache 实现"), ["github"])
        self.assertEqual(providers.vertical_hits("找一篇 arxiv 论文"), ["arxiv"])
        self.assertEqual(providers.vertical_hits("Hacker News 今天有什么"), ["hn"])

    def test_no_hint_routes_nowhere(self):
        self.assertEqual(providers.vertical_hits("今天天气怎么样"), [])

    def test_at_most_two(self):
        q = "什么是 开源 论文 hacker news"
        self.assertLessEqual(len(providers.vertical_hits(q)), 2)

    def test_wiki_builds_article_url(self):
        body = json.dumps({"query": {"search": [
            {"title": "Llama", "snippet": "  an <b>animal</b> "}]}})
        with mock.patch.object(net, "_http_get", return_value=("u", "json", body)):
            rows = providers.wiki_fetch("llama", 5)
        self.assertEqual(rows[0][0], "Llama")
        self.assertEqual(rows[0][1], "https://en.wikipedia.org/wiki/Llama")
        self.assertNotIn("<b>", rows[0][2])

    def test_arxiv_parses_atom(self):
        atom = ("<feed><entry><title>Paper A</title>"
                "<id>http://arxiv.org/abs/2401.00001v1</id>"
                "<summary>Abstract text</summary></entry></feed>")
        with mock.patch.object(net, "_http_get", return_value=("u", "atom", atom)):
            rows = providers.arxiv_fetch("llm", 3)
        self.assertEqual(rows[0][1], "http://arxiv.org/abs/2401.00001v1")
        self.assertEqual(rows[0][0], "Paper A")


class ProviderChainTest(_WebCase):
    def test_default_chain_is_just_engines(self):
        self.set_web(searxng="", custom_api="", engine="bing", fallback="360")
        self.assertEqual(search.provider_chain("随便搜点东西"), ["bing", "360"])

    def test_configured_providers_go_first(self):
        self.set_web(searxng="http://127.0.0.1:8888", custom_api="https://api/s?q={q}",
                     engine="bing", fallback="360")
        chain = search.provider_chain("普通查询")
        self.assertEqual(chain[:2], ["searxng", "custom"])
        self.assertIn("bing", chain)

    def test_vertical_inserted_before_engines(self):
        self.set_web(searxng="", custom_api="", engine="bing", fallback="none")
        chain = search.provider_chain("github 上的仓库")
        self.assertEqual(chain[0], "github")
        self.assertEqual(chain[-1], "bing")

    def test_engine_labels(self):
        self.assertEqual(search.engine_label_of("bing"), "Bing")
        self.assertEqual(search.engine_label_of("360"), "360")
        self.assertEqual(search.engine_label_of("searxng"), "SearXNG")
        self.assertEqual(search.engine_label_of("custom"), "自定义 API")
        self.assertEqual(search.engine_label_of(""), "未知")


class TrustedLocalTest(unittest.TestCase):
    def test_loopback_blocked_by_default(self):
        with self.assertRaises(ValueError):
            net.safe_url("http://127.0.0.1:8888/search")

    def test_loopback_allowed_when_trusted(self):
        self.assertTrue(net.safe_url("http://127.0.0.1:8888/search", trusted_local=True)
                        .startswith("http://127.0.0.1:8888/"))

    def test_external_host_still_allowed(self):
        self.assertEqual(net.safe_url("https://example.com/x"), "https://example.com/x")

    def test_is_loopback_helper(self):
        self.assertTrue(providers.is_loopback("http://127.0.0.1:8888"))
        self.assertTrue(providers.is_loopback("http://localhost:8888"))
        self.assertFalse(providers.is_loopback("https://example.com"))


if __name__ == "__main__":
    unittest.main()
