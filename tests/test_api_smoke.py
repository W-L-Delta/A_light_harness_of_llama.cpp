# -*- coding: utf-8 -*-
"""API 冒烟：起一个临时面板（临时 conf/data + 随机端口），只打接口，不碰真实会话。

覆盖：
- 静态页 / 聊天页 / 资源
- /api/state、/api/tools、/api/skins、/api/sessions
- /api/sessions 写入回读
- /api/fs/mkdir + /api/fs/move 及越界/覆盖保护
- 未知路由 404
"""
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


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
ceiling = full
workspace = {workspace}

[web]
enabled = false
"""


class PanelApiSmokeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="panel-api-"))
        cls.data = cls.tmp / "data"
        cls.data.mkdir()
        cls.workspace = cls.tmp / "ws"
        cls.workspace.mkdir()
        cls.conf = cls.tmp / "llama.conf.ini"
        cls.conf.write_text(CONF_TEXT.format(workspace=cls.workspace), encoding="utf-8")
        cls.port = _free_port()
        cls.base = f"http://127.0.0.1:{cls.port}"

        env = dict(os.environ)
        env.update({
            "LLAMA_CPP_ROOT": str(ROOT),
            "LLAMA_PANEL_CONF": str(cls.conf),
            "LLAMA_PANEL_DATA": str(cls.data),
        })
        cls.proc = subprocess.Popen(
            [sys.executable, str(ROOT / "panel" / "app.py"), "--port", str(cls.port)],
            env=env, cwd=str(ROOT), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        cls._wait_ready()

    @classmethod
    def _wait_ready(cls, timeout=30):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if cls.proc.poll() is not None:
                out, err = cls.proc.communicate(timeout=5)
                raise RuntimeError("panel exited: " + (err or out or b"").decode("utf-8", "replace"))
            try:
                with urllib.request.urlopen(cls.base + "/api/state", timeout=2) as r:
                    if r.status == 200:
                        return
            except Exception:
                time.sleep(0.3)
        raise RuntimeError("panel not ready in 30s")

    @classmethod
    def tearDownClass(cls):
        if getattr(cls, "proc", None) and cls.proc.poll() is None:
            cls.proc.terminate()
            try:
                cls.proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                cls.proc.kill()
        for stream in (getattr(cls.proc, "stdout", None), getattr(cls.proc, "stderr", None)):
            try:
                if stream:
                    stream.close()
            except Exception:
                pass
        shutil.rmtree(getattr(cls, "tmp", ""), ignore_errors=True)

    def _request(self, path, method="GET", body=None):
        data = None
        headers = {}
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(self.base + path, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                raw = r.read()
                return r.status, raw
        except urllib.error.HTTPError as exc:
            try:
                return exc.code, exc.read()
            finally:
                exc.close()

    def _json(self, path, method="GET", body=None):
        status, raw = self._request(path, method, body)
        return status, json.loads(raw.decode("utf-8") or "{}")

    def test_static_pages(self):
        for path in ("/", "/chat", "/assets/chat.css", "/skins/skins.json"):
            status, raw = self._request(path)
            self.assertEqual(status, 200, path)
            self.assertTrue(raw, path)

    def test_state_and_tools(self):
        status, st = self._json("/api/state")
        self.assertEqual(status, 200)
        self.assertIn("models", st)
        self.assertIn("base", st["models"])
        status, tools = self._json("/api/tools")
        self.assertEqual(status, 200)
        self.assertEqual(Path(tools["workspace"]).resolve(), self.workspace.resolve())
        self.assertIn("tools", tools)

    def test_sessions_roundtrip(self):
        payload = {"v": 3, "settings": {"system": "smoke"}, "workspaces": [], "activeWs": "", "activeConv": ""}
        status, j = self._json("/api/sessions", "POST", payload)
        self.assertEqual(status, 200)
        self.assertTrue(j.get("ok"))
        status, got = self._json("/api/sessions")
        self.assertEqual(status, 200)
        self.assertTrue(got.get("exists"))
        self.assertEqual(got["data"]["settings"]["system"], "smoke")

    def test_fs_mkdir_move_and_guards(self):
        src = self.workspace / "move-src"
        dst = self.workspace / "move-dst"
        status, j = self._json("/api/fs/mkdir", "POST", {"path": str(src)})
        self.assertEqual(status, 200)
        self.assertTrue(src.is_dir())
        status, j = self._json("/api/fs/move", "POST", {"src": str(src), "dst": str(dst)})
        self.assertEqual(status, 200)
        self.assertTrue(dst.is_dir())
        self.assertFalse(src.exists())
        # 相对路径
        status, _ = self._json("/api/fs/mkdir", "POST", {"path": "relative"})
        self.assertEqual(status, 400)
        # 目标已存在
        status, _ = self._json("/api/fs/move", "POST", {"src": str(dst), "dst": str(self.workspace)})
        self.assertEqual(status, 400)
        # 工作区外拒绝
        outside = self.tmp / "outside"
        outside.mkdir()
        status, _ = self._json("/api/fs/move", "POST", {"src": str(outside), "dst": str(self.workspace / "nope")})
        self.assertEqual(status, 400)

    def test_tools_grep(self):
        (self.workspace / "grep-me.txt").write_text("hello grep\n", encoding="utf-8")
        status, j = self._json("/api/tools/exec", "POST",
                               {"name": "grep", "args": {"pattern": "hello", "path": "."},
                                "level": "read", "role": "base"})
        self.assertEqual(status, 200)
        self.assertTrue(j.get("ok"), j)
        self.assertIn("grep-me.txt", j.get("output", ""))

    def test_tools_exec(self):
        status, j = self._json("/api/tools/exec", "POST",
                               {"name": "list", "args": {"path": "."}, "level": "read", "role": "base"})
        self.assertEqual(status, 200)
        self.assertTrue(j.get("ok"), j)
        self.assertIn("output", j)

    def test_unknown_route(self):
        status, _ = self._request("/api/nope")
        self.assertEqual(status, 404)


if __name__ == "__main__":
    unittest.main()
