# -*- coding: utf-8 -*-
"""SEC-01：审批弹窗「始终允许」只有在显式勾选时才算 remember。

旧实现 `remember: rb ? !!rb.checked : true`：没有复选框的模式（标准/宽松/从不）
一律返回 true，后端随即 grant（本会话永久放行该工具）或把同类高危写进 asked。
这里用 node + vm 直接跑 tools-ui.js 的 approveTool 行为断言；没装 node 时退化成
源码静态检查（那条旧写法绝不能再出现）。
"""
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "tests" / "js" / "approval_ui.test.cjs"
UI = ROOT / "web" / "assets" / "chat" / "tools-ui.js"


class ApprovalRememberJsTest(unittest.TestCase):
    def test_scripts_exist(self):
        self.assertTrue(UI.exists(), "web/assets/chat/tools-ui.js 不见了")
        self.assertTrue(SCRIPT.exists(), "tests/js/approval_ui.test.cjs 不见了")

    def test_remember_defaults_to_false(self):
        text = UI.read_text(encoding="utf-8")
        self.assertNotIn("remember: rb ? !!rb.checked : true", text,
                         "没有复选框时不能默认 remember=true（SEC-01）")
        self.assertIn("remember: rb ? !!rb.checked : false", text)

    def test_approve_tool_behavior(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("没有 node，跳过前端审批 remember 行为测试")
        proc = subprocess.run(
            [node, str(SCRIPT)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
        )
        self.assertEqual(
            proc.returncode, 0,
            f"前端审批 remember 测试失败：\n{proc.stdout}\n{proc.stderr}",
        )
        self.assertIn("全部通过", proc.stdout)


if __name__ == "__main__":
    unittest.main()
