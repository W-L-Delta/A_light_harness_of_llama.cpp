import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

import i18n  # noqa: E402


class I18nTests(unittest.TestCase):
    def test_normalize(self):
        self.assertEqual(i18n.normalize_lang("en-US"), "en")
        self.assertEqual(i18n.normalize_lang("zh-CN"), "zh")
        self.assertEqual(i18n.normalize_lang(None), "zh")

    def test_static_error(self):
        self.assertEqual(i18n.translate("缺少 path", "en"), "Missing path")
        self.assertEqual(i18n.translate("缺少 path", "zh"), "缺少 path")

    def test_dynamic_errors(self):
        self.assertEqual(i18n.translate("文件不存在：C:\\a.txt", "en"),
                         "File does not exist: C:\\a.txt")
        self.assertEqual(i18n.translate("工作区必须是绝对路径：foo", "en"),
                         "Workspace must be an absolute path: foo")
        self.assertEqual(i18n.translate("未知模型：qwen", "en"),
                         "Unknown model: qwen")

    def test_tool_result(self):
        result = {"ok": True, "result": "已写入 C:\\a.txt（3 字符）"}
        out = i18n.localize_tool_result("write", result, "en")
        self.assertTrue(out["result"].startswith("Wrote "))
        self.assertIn("C:\\a.txt", out["result"])
        # 读文件内容不翻译
        content = {"ok": True, "result": "已写入 只是文件内容"}
        self.assertEqual(i18n.localize_tool_result("read", content, "en")["result"],
                         "已写入 只是文件内容")


if __name__ == "__main__":
    unittest.main()
