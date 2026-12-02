# -*- coding: utf-8 -*-
"""26-update-ui.sh 的同步清单必须是「运行时按目录生成」，不能是手写清单。

背景：这份脚本以前手写要同步的文件列表，模块一拆就漏文件（漏拷 panel/core 的新模块
直接导致目标机 import 失败）。现在改成 find 生成，这里防止有人改回硬编码。
"""
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "linux" / "26-update-ui.sh"


class UpdateUiScriptTest(unittest.TestCase):
    def setUp(self):
        self.text = SCRIPT.read_text(encoding="utf-8")

    def test_syntax(self):
        bash = shutil.which("bash")
        if not bash:
            self.skipTest("没有 bash")
        proc = subprocess.run([bash, "-n", str(SCRIPT)], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_manifest_is_generated_not_hardcoded(self):
        self.assertIn("find panel web", self.text, "同步清单必须由 find 生成")
        self.assertNotIn("for rel in panel/app.py", self.text,
                         "不要改回手写清单（拆模块后必然漏文件）")

    def test_never_syncs_user_data(self):
        self.assertIn("! -path 'panel/data/*'", self.text, "不能覆盖用户的会话/外观数据")
        self.assertIn("! -path 'panel/backups/*'", self.text, "不能覆盖配置备份")

    def test_syncs_both_loops_from_same_list(self):
        self.assertEqual(self.text.count("done <<EOF"), 2, "备份和复制都应遍历同一份清单")


if __name__ == "__main__":
    unittest.main()
