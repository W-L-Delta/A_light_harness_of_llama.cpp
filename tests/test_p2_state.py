# -*- coding: utf-8 -*-
"""P2：配置文件「存在但为空/损坏」时 /api/state、/api/tools 不能 500。

用临时配置文件 + 打桩掉硬件/服务探测，直接走 build_state / tools_state / 路由函数。
"""
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

import app  # noqa: E402
import ctl  # noqa: E402
import config  # noqa: E402
from api import get_routes  # noqa: E402


class _FakeHandler:
    def __init__(self):
        self.status = None
        self.payload = None

    def _json(self, payload, status=200):
        self.payload = payload
        self.status = status

    def _error(self, message, status=400):
        self.payload = {"error": message}
        self.status = status

    def _send(self, status, body, content_type):
        self.status = status
        self.payload = body


class EmptyConfStateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="panel-p2-state-"))
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))
        self.conf = self.tmp / "llama.conf.ini"
        self.conf.write_text("", encoding="utf-8")
        self._old_config_conf = config.CONF
        self._old_app_conf = app.CONF
        config.CONF = self.conf
        app.CONF = self.conf
        ctl.CONF = self.conf
        self.addCleanup(self._restore_conf)

        # build_state 现在住在 ctl，patch 目标要指到 ctl 自己的命名空间
        patches = [
            mock.patch.object(ctl, "log", lambda *a, **k: None),
            mock.patch.object(ctl, "health", return_value=False),
            mock.patch.object(ctl, "loaded_model", return_value=None),
            mock.patch.object(ctl, "gpu_info", return_value=None),
            mock.patch.object(ctl, "memory_info", return_value={}),
            mock.patch.object(ctl, "keepalive_state", return_value={}),
            mock.patch.object(ctl, "pid_alive", return_value=False),
            mock.patch.object(ctl, "last_eval", return_value=None),
            mock.patch.object(ctl, "PID_FILE", self.tmp / "llama-server.pid"),
        ]
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)

    def _restore_conf(self):
        config.CONF = self._old_config_conf
        app.CONF = self._old_app_conf
        ctl.CONF = self._old_app_conf

    def test_build_state_returns_warning_not_error(self):
        state = app.build_state()
        self.assertIn("models", state)
        self.assertIn("base", state["models"])
        self.assertTrue(state.get("warning"))
        self.assertIn("空", state["warning"])

    def test_state_route_returns_200(self):
        handler = _FakeHandler()
        get_routes.get_0_state(handler, "/api/state", {}, app)
        self.assertEqual(handler.status, 200)
        self.assertIn("warning", handler.payload)
        self.assertTrue(handler.payload["warning"])

    def test_tools_state_does_not_crash(self):
        handler = _FakeHandler()
        get_routes.get_10_tools(handler, "/api/tools", {}, app)
        self.assertEqual(handler.status, 200)
        self.assertIn("tools", handler.payload)
        self.assertIn("workspace", handler.payload)

    def test_missing_conf_still_clear_error(self):
        missing = self.tmp / "missing.ini"
        config.CONF = missing
        app.CONF = missing
        ctl.CONF = missing
        with self.assertRaises(FileNotFoundError) as ctx:
            app.build_state()
        self.assertIn("找不到配置文件", str(ctx.exception))

    def test_parse_conf_on_unreadable_path_returns_empty(self):
        directory = self.tmp / "conf-dir"
        directory.mkdir()
        self.assertEqual(config.parse_conf(directory), {})

    def test_parse_conf_on_corrupt_bytes_does_not_raise(self):
        # 没有任何 section / 键值对的损坏内容 → 解析结果是空配置
        self.conf.write_bytes(b"\xff\xfe\x00\x01garbage-only-no-equals")
        values = config.parse_conf()
        self.assertEqual(values, {})
        # 仍然是「存在但为空/损坏」→ state 可出
        self.assertIn("warning", app.build_state())


if __name__ == "__main__":
    unittest.main()
