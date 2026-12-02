# -*- coding: utf-8 -*-
"""SearXNG 走真实本地 HTTP 服务：验证 trusted_local 放行 + JSON 解析全链路。

这条专门盯「SSRF 放行」这个安全边界：mock 掉 _http_get 是测不到
safe_url / peer 校验的，必须真起一个 127.0.0.1 服务。
"""
import json
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core import providers, webconf  # noqa: E402

PAYLOAD = {
    "query": "llama",
    "results": [
        {"title": "Result A", "url": "https://example.com/a", "content": "first snippet"},
        {"title": "Result B", "url": "https://example.com/b", "content": "second snippet"},
    ],
}


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        if not self.path.startswith("/search"):
            self.send_response(404)
            self.end_headers()
            return
        body = json.dumps(PAYLOAD).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class SearxngLoopbackIntegrationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        self._saved = {k: webconf.WEB.get(k) for k in ("searxng", "block_private")}
        self.addCleanup(self._restore)
        webconf.WEB["block_private"] = True     # 默认拦截内网，必须被 trusted_local 放行

    def _restore(self):
        for k, v in self._saved.items():
            webconf.WEB[k] = v

    def test_fetch_through_real_http(self):
        webconf.WEB["searxng"] = f"http://127.0.0.1:{self.port}"
        rows = providers.searxng_fetch("llama", 5)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0], ("Result A", "https://example.com/a", "first snippet"))

    def test_same_endpoint_blocked_when_not_trusted(self):
        """同一个地址，不走 provider（即 trusted_local=False）时仍然要被拦住。"""
        from core import net
        with self.assertRaises(ValueError):
            net._http_get(f"http://127.0.0.1:{self.port}/search?q=x")

    def test_missing_endpoint_raises_runtimeerror(self):
        webconf.WEB["searxng"] = "http://127.0.0.1:9"   # 关闭的端口
        with self.assertRaises(RuntimeError):
            providers.searxng_fetch("llama", 3)


if __name__ == "__main__":
    unittest.main()
