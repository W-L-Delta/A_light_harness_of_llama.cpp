# -*- coding: utf-8 -*-
"""桌面入口：优先原生壳、失败退回浏览器，并且要真的装到桌面（2026-12-05）。

旧版 `Exec` 直接指向 `open-panel.sh`（永远只有浏览器），`setup-linux.sh` 也只写
`~/.local/share/applications`——GNOME 不把那里显示到桌面，用户删掉图标后就没了。
"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DESKTOP_FILE = ROOT / "scripts" / "tlh.desktop"
SETUP_FILE = ROOT / "scripts" / "setup-linux.sh"
# main 分支没有这两个 Linux-only 文件：模块级读取要容错，否则还没走到 skipUnless 就 ImportError
SETUP = SETUP_FILE.read_text(encoding="utf-8") if SETUP_FILE.exists() else ""


@unittest.skipUnless(DESKTOP_FILE.exists(), "main 分支没有 Linux 桌面入口")
class DesktopEntryTest(unittest.TestCase):
    def setUp(self):
        self.desktop = DESKTOP_FILE.read_text(encoding="utf-8")
        self.wrapper = (ROOT / "scripts" / "open-tlh.sh").read_text(encoding="utf-8")

    def test_exec_points_to_wrapper(self):
        self.assertIn("Exec=@ROOT@/scripts/open-tlh.sh", self.desktop)
        self.assertIn("TryExec=@ROOT@/scripts/open-tlh.sh", self.desktop)
        self.assertIn("StartupWMClass=tlh", self.desktop)
        self.assertNotIn("Exec=@ROOT@/scripts/open-panel.sh", self.desktop)

    def test_wrapper_prefers_shell_and_falls_back(self):
        self.assertIn("shell/tlh_shell.py", self.wrapper)
        self.assertIn("--check", self.wrapper)
        self.assertIn("open-panel.sh", self.wrapper)
        self.assertIn("pgrep -f", self.wrapper)

    def test_wrapper_starts_panel_before_shell(self):
        # 用户反馈：双击图标先弹壳、报“无法连接到网址”，必须开终端才连上。
        # 入口要先起面板（--no-open），再开壳；面板起不来才走浏览器。
        self.assertIn('open-panel.sh" --no-open', self.wrapper)
        self.assertIn("panel_up", self.wrapper)
        panel = (ROOT / "scripts" / "open-panel.sh").read_text(encoding="utf-8")
        self.assertIn("--no-open", panel)
        self.assertIn('if [ "$NO_OPEN" = 1 ]', panel)

    def test_shell_retries_after_load_failure(self):
        shell = (ROOT / "shell" / "tlh_shell.py").read_text(encoding="utf-8")
        self.assertIn("fail_tries", shell)
        self.assertIn("timeout_add_seconds", shell)

    def test_installer_puts_icon_on_desktop(self):
        self.assertIn("xdg-user-dir DESKTOP", SETUP)
        self.assertIn('mkdir -p "$DESKTOP_DIR"', SETUP)
        self.assertIn('cp -f "$DESK_DIR/tlh.desktop" "$DESKTOP_DIR/tlh.desktop"', SETUP)
        self.assertIn("metadata::trusted", SETUP)
        self.assertIn('chmod +x "$ROOT/scripts/open-tlh.sh"', SETUP)

    def test_icon_is_the_app_icon_not_terminal(self):
        # 用户反馈：桌面图标显示成终端界面。入口必须用仓库里的 app.png（由 app.ico 转出）
        self.assertIn("Icon=@ROOT@/web/assets/app.png", self.desktop)
        self.assertNotIn("Icon=utilities-terminal", self.desktop)
        self.assertTrue((ROOT / "web" / "assets" / "app.png").exists(),
                        "web/assets/app.png 不见了")


if __name__ == "__main__":
    unittest.main()
