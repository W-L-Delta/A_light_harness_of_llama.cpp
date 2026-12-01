# -*- coding: utf-8 -*-
"""模型命名/槽位的单元测试。"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "panel"))
from models import (all_roles, base_family_of, family_of, mmproj_matches,
                    model_base_name, strip_quant)  # noqa: E402


class NamingTest(unittest.TestCase):
    def test_family(self):
        self.assertEqual(family_of("DeepSeek-R1-Qwen-7B.gguf"), "deepseek")
        self.assertEqual(family_of("Qwen3.5-9B.gguf"), "qwen")
        self.assertEqual(family_of("llama-3-8b.gguf"), "other")

    def test_base_family_prefers_later_name(self):
        self.assertEqual(base_family_of("DeepSeek-V4-Pro-Qwen3.5-9B.gguf"), "qwen")
        self.assertEqual(base_family_of("Qwen-DeepSeek-Distill.gguf"), "deepseek")

    def test_strip_quant(self):
        self.assertEqual(strip_quant("Qwen3.5-9B-Q4_K_M"), "Qwen3.5-9B")
        self.assertEqual(model_base_name("Qwen3.5-9B-Q4_K_M.gguf"), "Qwen3.5-9B")

    def test_mmproj_matches(self):
        self.assertTrue(mmproj_matches("Qwen3.5-9B-Q4_K_M.gguf", "Qwen3.5-9B-mmproj-F16.gguf"))
        self.assertTrue(mmproj_matches("Qwen3.5-9B-Q4_K_M.gguf", "Qwen3.5-9B-UD-mmproj.gguf"))
        self.assertFalse(mmproj_matches("Qwen3.5-9B-Q4_K_M.gguf",
                                        "DeepSeek-V4-Pro-Qwen3.5-9B-mmproj.gguf"))


class RolesTest(unittest.TestCase):
    def test_builtin_and_custom(self):
        values = {
            "model": {"model": "models/base.gguf", "mycard": "models/mine.gguf"},
            "server": {"alias": "base-alias", "alias_mycard": "My Card"},
        }
        roles = all_roles(values)
        self.assertIn("base", roles)
        self.assertIn("mycard", roles)
        self.assertTrue(roles["base"]["builtin"])
        self.assertFalse(roles["mycard"]["builtin"])
        self.assertEqual(roles["mycard"]["label"], "My Card")

    def test_reserved_and_bad_keys_ignored(self):
        values = {"model": {"model": "models/base.gguf", "tools": "x.gguf", "BAD!": "y.gguf"}}
        roles = all_roles(values)
        self.assertEqual(set(roles), {"base"})


if __name__ == "__main__":
    unittest.main()
