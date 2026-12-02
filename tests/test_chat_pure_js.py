# -*- coding: utf-8 -*-
"""前端纯函数的可测层：把 tests/js/pure.test.cjs 接进 unittest。

背景（§11.2）：聊天前端是 classic script，平时只能靠 CDP 冒烟验证。
把不碰 DOM 的函数集中到 `web/assets/chat/pure.js` 之后，就可以像后端一样写断言、
在 CI 里跑（Windows runner 自带 node）。

这里只做一件事：调用 node 跑那个脚本，把失败信息透传出来。
没装 node 就跳过 —— 不能因为缺工具让整套测试红掉。
"""
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "tests" / "js" / "pure.test.cjs"
PURE = ROOT / "web" / "assets" / "chat" / "pure.js"


class ChatPureJsTest(unittest.TestCase):
    def test_pure_module_exists(self):
        self.assertTrue(PURE.exists(), "web/assets/chat/pure.js 不见了")
        self.assertTrue(SCRIPT.exists(), "tests/js/pure.test.cjs 不见了")

    def test_pure_helpers(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("没有 node，跳过前端纯函数测试")
        proc = subprocess.run(
            [node, str(SCRIPT)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180,
        )
        self.assertEqual(
            proc.returncode, 0,
            f"前端纯函数测试失败：\n{proc.stdout}\n{proc.stderr}",
        )
        self.assertIn("全部通过", proc.stdout)


if __name__ == "__main__":
    unittest.main()
