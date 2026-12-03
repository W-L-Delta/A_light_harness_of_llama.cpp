# -*- coding: utf-8 -*-
"""面板鉴权：可选 token + 共享主机提示。

分两层：
1. 纯函数单测（快，覆盖各种凭证来源与优先级）
2. 一个真起面板的集成测试（证明 _guard 真的拦住了，而不只是函数写对了）
"""
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core import authguard  # noqa: E402

TOKEN = "s3cret-token"


class SuppliedTest(unittest.TestCase):
    def test_bearer_wins(self):
        self.assertEqual(
            authguard.supplied({"Authorization": "Bearer abc"}, {}), "abc")

    def test_x_panel_token(self):
        self.assertEqual(authguard.supplied({"X-Panel-Token": "abc"}, {}), "abc")

    def test_cookie(self):
        self.assertEqual(
            authguard.supplied({"Cookie": "a=1; llama_panel_token=cookieval; b=2"}, {}), "cookieval")

    def test_query(self):
        self.assertEqual(authguard.supplied({}, {"token": ["qval"]}), "qval")

    def test_priority_bearer_over_cookie(self):
        headers = {"Authorization": "Bearer winner",
                   "Cookie": "llama_panel_token=loser"}
        self.assertEqual(authguard.supplied(headers, {}), "winner")

    def test_empty(self):
        self.assertEqual(authguard.supplied({}, {}), "")


class CheckTest(unittest.TestCase):
    def test_no_token_always_allows(self):
        self.assertTrue(authguard.check("", {}, {}))
        self.assertTrue(authguard.check("", {"X-Panel-Token": "whatever"}, {}))

    def test_correct_token(self):
        self.assertTrue(authguard.check(TOKEN, {"X-Panel-Token": TOKEN}, {}))
        self.assertTrue(authguard.check(TOKEN, {"Authorization": f"Bearer {TOKEN}"}, {}))
        self.assertTrue(authguard.check(TOKEN, {}, {"token": [TOKEN]}))

    def test_wrong_or_missing_token(self):
        self.assertFalse(authguard.check(TOKEN, {}, {}))
        self.assertFalse(authguard.check(TOKEN, {"X-Panel-Token": "nope"}, {}))
        self.assertFalse(authguard.check(TOKEN, {"Authorization": "Bearer nope"}, {}))

    def test_cookie_header_roundtrip(self):
        header = authguard.cookie_header(TOKEN)
        self.assertIn(authguard.COOKIE_NAME + "=", header)
        self.assertIn("HttpOnly", header)
        self.assertIn("SameSite=Lax", header)
        name_value = header.split(";")[0]
        self.assertTrue(authguard.check(TOKEN, {"Cookie": name_value}, {}))


class WarningTest(unittest.TestCase):
    def _with_homes(self, homes):
        return mock.patch.object(authguard, "_home_roots", return_value=homes)

    def test_single_user_is_quiet(self):
        with self._with_homes(["alice"]):
            self.assertEqual(authguard.warning({"panel": {"token": ""}}), "")

    def test_multi_user_warns_when_no_token(self):
        with self._with_homes(["alice", "bob"]):
            msg = authguard.warning({"panel": {"token": ""}})
        self.assertIn("2", msg)
        self.assertIn("token", msg)

    def test_multi_user_quiet_when_token_set(self):
        with self._with_homes(["alice", "bob"]):
            self.assertEqual(authguard.warning({"panel": {"token": "x"}}), "")

    def test_state_info(self):
        with self._with_homes(["alice", "bob"]):
            info = authguard.state_info({"panel": {"token": "x"}})
        self.assertEqual(info, {"enabled": True, "warning": ""})
        with self._with_homes(["alice", "bob"]):
            info = authguard.state_info({"panel": {"token": ""}})
        self.assertFalse(info["enabled"])
        self.assertTrue(info["warning"])


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


CONF_TEXT = """[models]
active = base

[model]
model = models/none.gguf

[server]
port = 8080
threads = 4

[gpu]
n_gpu_layers = 0
ctx_size = 4096

[tools]
level = read
ceiling = read
workspace = {workspace}

[web]
enabled = false

[panel]
token = {token}
"""


class PanelAuthIntegrationTest(unittest.TestCase):
    """真的起一个带 token 的面板，验证 401/200 与 cookie 引导。"""

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="panel-auth-"))
        data = cls.tmp / "data"
        data.mkdir()
        workspace = cls.tmp / "ws"
        workspace.mkdir()
        conf = cls.tmp / "llama.conf.ini"
        conf.write_text(CONF_TEXT.format(workspace=workspace, token=TOKEN), encoding="utf-8")
        cls.port = _free_port()
        cls.base = f"http://127.0.0.1:{cls.port}"

        env = dict(os.environ)
        env.update({"LLAMA_CPP_ROOT": str(ROOT),
                    "LLAMA_PANEL_CONF": str(conf),
                    "LLAMA_PANEL_DATA": str(data)})
        cls.proc = subprocess.Popen(
            [sys.executable, str(ROOT / "panel" / "app.py"), "--port", str(cls.port)],
            env=env, cwd=str(ROOT), stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        cls._wait_ready()

    @classmethod
    def _wait_ready(cls, timeout=30):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if cls.proc.poll() is not None:
                out, err = cls.proc.communicate(timeout=5)
                raise RuntimeError("panel exited: " + (err or out or b"").decode("utf-8", "replace"))
            try:
                with urllib.request.urlopen(f"{cls.base}/", timeout=1):
                    return
            except urllib.error.HTTPError as exc:
                exc.close()     # 401 也说明服务起来了
                return
            except Exception:
                time.sleep(0.2)
        raise RuntimeError("panel not ready")

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate()
        try:
            cls.proc.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            cls.proc.kill()
        import shutil
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def _get(self, path, headers=None):
        req = urllib.request.Request(self.base + path,
                                     headers=headers or {})
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.status, resp.read(), dict(resp.headers)
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read(), dict(exc.headers)

    def test_api_without_token_is_401(self):
        status, body, _ = self._get("/api/state")
        self.assertEqual(status, 401)
        self.assertIn("token", body.decode("utf-8", "replace"))

    def test_page_without_token_is_401_html(self):
        status, body, headers = self._get("/")
        self.assertEqual(status, 401)
        text = body.decode("utf-8", "replace")
        self.assertIn("访问口令", text)
        self.assertIn("text/html", headers.get("Content-Type", ""))
        # 登录页也要带安全头（它和正常页面走同一个 _send）
        self.assertIn("script-src 'self'", headers.get("Content-Security-Policy", ""))

    def test_api_with_header_token(self):
        status, _body, _h = self._get("/api/state", {"X-Panel-Token": TOKEN})
        self.assertEqual(status, 200)

    def test_api_with_bearer_token(self):
        status, _body, _h = self._get("/api/state", {"Authorization": f"Bearer {TOKEN}"})
        self.assertEqual(status, 200)

    def test_wrong_token_is_401(self):
        status, _body, _h = self._get("/api/state", {"X-Panel-Token": "wrong"})
        self.assertEqual(status, 401)

    def test_bootstrap_cookie_then_api(self):
        status, _body, headers = self._get(f"/?token={TOKEN}")
        self.assertEqual(status, 200)
        cookie = headers.get("Set-Cookie", "")
        self.assertIn(authguard.COOKIE_NAME, cookie)
        name_value = cookie.split(";")[0]
        status2, _b2, _h2 = self._get("/api/state", {"Cookie": name_value})
        self.assertEqual(status2, 200, "cookie 引导之后应该不用再带 token")

    def test_wrong_query_token_does_not_set_cookie(self):
        status, _body, headers = self._get("/?token=wrong")
        self.assertEqual(status, 401)
        self.assertEqual(headers.get("Set-Cookie", ""), "")

    def test_state_reports_auth_enabled(self):
        status, body, _h = self._get("/api/state", {"X-Panel-Token": TOKEN})
        self.assertEqual(status, 200)
        data = json.loads(body.decode("utf-8"))
        self.assertTrue(data["auth"]["enabled"])


class NonAsciiTokenTest(unittest.TestCase):
    """口令含中文/emoji 时不能抛异常（以前 hmac.compare_digest 会 TypeError → 面板整个连不上）。"""

    def test_chinese_token_matches(self):
        from core import authguard
        headers = {"X-Panel-Token": "口令一"}
        self.assertTrue(authguard.check("口令一", headers))

    def test_chinese_token_mismatch(self):
        from core import authguard
        self.assertFalse(authguard.check("口令一", {"X-Panel-Token": "口令二"}))

    def test_mixed_and_emoji(self):
        from core import authguard
        token = "café-🔐-密码"
        self.assertTrue(authguard.check(token, {"X-Panel-Token": token}))

    def test_ascii_still_works(self):
        from core import authguard
        self.assertTrue(authguard.check("s3cret", {"X-Panel-Token": "s3cret"}))
        self.assertFalse(authguard.check("s3cret", {"X-Panel-Token": "other"}))


if __name__ == "__main__":
    unittest.main()
