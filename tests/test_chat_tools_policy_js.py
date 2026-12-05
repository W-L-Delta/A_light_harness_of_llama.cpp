# -*- coding: utf-8 -*-
"""P2-20 前端同步：聊天页风险判定也要先按 workspace 解析相对路径。

旧实现 ``outsideWorkspace()`` 对非绝对路径直接返回 false（视为工作区内），
``../../Windows/System32/x`` 这类相对穿越在「宽松 = 只问高危」模式下被算成
mid、不弹窗。后端 approval.py 已同步修正；这里用 node + vm 真跑
``tests/js/tools_policy.test.cjs`` 覆盖 Windows / POSIX 两套语义，
没装 node 时退化成源码静态检查。
"""
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
POLICY = ROOT / "web" / "assets" / "chat" / "tools-policy.js"
SCRIPT = ROOT / "tests" / "js" / "tools_policy.test.cjs"


class ToolsPolicyOutsideWorkspaceTest(unittest.TestCase):
    def test_scripts_exist(self):
        self.assertTrue(POLICY.exists(), "web/assets/chat/tools-policy.js 不见了")
        self.assertTrue(SCRIPT.exists(), "tests/js/tools_policy.test.cjs 不见了")

    def test_source_resolves_relative_paths(self):
        text = POLICY.read_text(encoding="utf-8")
        self.assertNotIn("相对路径一律视为工作区内", text,
                         "相对路径不能直接当成工作区内（P2-20）")
        self.assertIn("resolveAgainstWorkspace", text)

    def test_runtime_behavior(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("没有 node，跳过前端路径风险行为测试")
        proc = subprocess.run(
            [node, str(SCRIPT)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
        )
        self.assertEqual(
            proc.returncode, 0,
            f"前端路径风险测试失败：\n{proc.stdout}\n{proc.stderr}",
        )
        self.assertIn("全部通过", proc.stdout)


if __name__ == "__main__":
    unittest.main()
