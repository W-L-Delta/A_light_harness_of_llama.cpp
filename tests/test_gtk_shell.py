# -*- coding: utf-8 -*-
"""GTK 外壳代理（L-07）：GNOME 的 manual 代理不该拦住 127.0.0.1。

现象：外壳窗口报 ``Could not connect to proxy server 127.0.0.1``，同地址浏览器正常。
根因：WebKit 读系统代理、浏览器绕过 localhost，`shell/tlh_shell.py` 没有任何代理处理
（面板自己反而用 ProxyHandler({}) 绕开）。修法：启动时强制本机直连 + `--check` 打印
代理状态。这里只做静态守卫（Windows 开发机跑不了 GTK）。
"""
import importlib.util
import os
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SHELL = ROOT / "shell" / "tlh_shell.py"
SRC = SHELL.read_text(encoding="utf-8")


class GtkShellProxyTest(unittest.TestCase):
    def test_no_proxy_env_applied(self):
        self.assertIn("_apply_no_proxy_env()", SRC)
        self.assertIn("NO_PROXY", SRC)
        self.assertIn("_NO_PROXY = \"127.0.0.1,localhost,::1\"", SRC)

    def test_webkit_no_proxy_mode(self):
        self.assertIn("NetworkProxyMode", SRC)
        self.assertIn("NO_PROXY", SRC)
        self.assertIn("set_network_proxy_mode", SRC)
        # 老版本 WebKit2 / 新版本 NetworkSession 都要有兜底
        self.assertIn("set_network_proxy_settings", SRC)
        self.assertIn("set_proxy_settings", SRC)

    def test_check_reports_proxy(self):
        start = SRC.index("def check(")
        body = SRC[start:SRC.index("\ndef main(", start)]
        self.assertIn("NO_PROXY", body)
        self.assertIn("_proxy_probe()", body)
        self.assertIn("本机代理", SRC)
        self.assertIn("ProxyResolver", SRC)


def _load_shell():
    """在 Windows 上也能导入：fcntl 只有函数内部用，给个空模块就够。"""
    sys.modules.setdefault("fcntl", types.ModuleType("fcntl"))
    spec = importlib.util.spec_from_file_location("tlh_shell_under_test", SHELL)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class GtkShellProxyRuntimeTest(unittest.TestCase):
    def test_env_keeps_user_entries(self):
        with mock.patch.dict(os.environ, {"NO_PROXY": "example.com"}, clear=False):
            _load_shell()          # 导入时就会执行一次 _apply_no_proxy_env()
            hosts = os.environ["NO_PROXY"].split(",")
            self.assertIn("example.com", hosts, "用户自己的 NO_PROXY 不能被覆盖")
            for host in ("127.0.0.1", "localhost", "::1"):
                self.assertIn(host, hosts)

    def test_env_idempotent(self):
        with mock.patch.dict(os.environ, {"NO_PROXY": "127.0.0.1,localhost"}, clear=False):
            mod = _load_shell()
            before = os.environ["NO_PROXY"]
            mod._apply_no_proxy_env()
            self.assertEqual(os.environ["NO_PROXY"], before, "重复执行不能越长越长")


if __name__ == "__main__":
    unittest.main()
