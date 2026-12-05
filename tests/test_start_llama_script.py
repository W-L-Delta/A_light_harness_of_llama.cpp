# -*- coding: utf-8 -*-
"""守卫：启动脚本的三个关键行为（L-02 / L-03）。

只做静态断言，不跑 bash（Windows 开发机上没有 bash；行为测试留给真机）。
这些点都是「改回去就会重新出问题」的地方：

* ``--restart``——面板回退路径要靠它；
* ``--force``——单元卡 activating 时的手动逃生门；
* 前台启动写 PID + 重定向日志——否则面板的 PID / uptime / 上次生成速度全空；
* 判断单元状态时**先用户级**，避免被外来的同名系统级单元挡住。
"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "start-llama.sh"


@unittest.skipUnless(SCRIPT.exists(), "main 分支没有 Linux 启动脚本")
class StartLlamaTest(unittest.TestCase):
    def setUp(self):
        self.text = SCRIPT.read_text(encoding="utf-8")

    def test_restart_and_force_actions(self):
        self.assertIn('--restart|-Restart|restart)', self.text)
        self.assertIn('ACTION="restart"', self.text)
        self.assertIn('--force|-Force)', self.text)
        self.assertIn("FORCE=1", self.text)

    def test_foreground_writes_pid_and_logs(self):
        start = self.text.index("do_foreground()")
        body = self.text[start:start + 900]
        self.assertRegex(body, r'printf[^\n]*\$\$[^\n]*>\s*"\$PID_FILE"',
                         "前台启动必须写 PID，否则面板 PID/uptime 一直是 0")
        self.assertIn('exec >>"$OUT_LOG" 2>>"$ERR_LOG"', body,
                      "前台启动必须把输出落到 logs/，否则测速历史和日志都空")

    def test_user_scope_checked_before_system(self):
        start = self.text.index("systemd_unit_state()")
        body = self.text[start:self.text.index("\n}", start)]
        user_at = body.find("systemctl --user is-active")
        system_at = body.find('systemctl is-active "$UNIT_NAME"')
        self.assertNotEqual(user_at, -1, "应先查用户级单元")
        self.assertNotEqual(system_at, -1)
        self.assertLess(user_at, system_at, "用户级必须排在系统级前面")

    def test_activating_has_timeout(self):
        self.assertRegex(self.text, r"UNIT_START_TIMEOUT=\d+")
        self.assertIn("UNIT_STAMP", self.text)
        self.assertIn("不再静默等待", self.text,
                      "卡在 activating 超过阈值时必须报错，不能继续静默跳过")

    def test_no_plain_exec_without_redirect(self):
        # 旧写法：exec "$server" "${ARGS[@]}" —— 不带重定向、不写 PID
        self.assertNotRegex(self.text, re.compile(r'exec "\$server" "\$\{ARGS\[@\]\}"'))


if __name__ == "__main__":
    unittest.main()
