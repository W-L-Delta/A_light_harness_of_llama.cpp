# -*- coding: utf-8 -*-
"""P1 守卫：存活探测用 /api/ping；color-scheme 跟随主题（F-03 / L-08）。"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class PingProbeTest(unittest.TestCase):
    def test_panel_running_uses_ping(self):
        text = (ROOT / "panel" / "core" / "proc_panel.py").read_text(encoding="utf-8")
        self.assertIn("/api/ping", text)
        self.assertNotIn('"/api/state", 1.5', text)

    def test_open_panel_uses_ping(self):
        sh = ROOT / "scripts" / "open-panel.sh"
        if not sh.exists():
            self.skipTest("main 分支没有 open-panel.sh")
        text = sh.read_text(encoding="utf-8")
        self.assertIn("/api/ping", text)
        self.assertNotIn("/api/state", text)


class ColorSchemeTest(unittest.TestCase):
    def test_no_hardcoded_dark(self):
        css = (ROOT / "web" / "assets" / "chat.css").read_text(encoding="utf-8")
        self.assertNotIn(":root{color-scheme:dark}", css)

    def test_scheme_follows_theme(self):
        js = (ROOT / "web" / "assets" / "chat" / "skins.js").read_text(encoding="utf-8")
        self.assertIn("style.colorScheme", js)


if __name__ == "__main__":
    unittest.main()
