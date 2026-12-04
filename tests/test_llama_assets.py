# -*- coding: utf-8 -*-
"""资产选择规则：主包正则不能误匹配 cudart-*（GitHub API 里 cudart 排在前面）。"""
import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class LlamaAssetPatternTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = json.loads((ROOT / "scripts" / "llama-assets.json").read_text(encoding="utf-8"))

    def test_main_pattern_excludes_cudart(self):
        cases = {
            ("win", "cuda"): "llama-b12977-bin-win-cuda-13.5-x64.zip",
            ("linux", "cuda"): "llama-b12977-bin-ubuntu-cuda-13.5-x64.tar.gz",
            ("linux", "vulkan"): "llama-b12977-bin-ubuntu-vulkan-x64.tar.gz",
            ("linux", "cpu"): "llama-b12977-bin-ubuntu-x64.tar.gz",
        }
        for (platform, backend), main_name in cases.items():
            pat = self.data["backends"][platform][backend]["pattern"]
            self.assertTrue(re.search(pat, main_name), f"{platform}/{backend} 匹配不到主包 {main_name}")
            self.assertFalse(
                re.search(pat, "cudart-" + main_name),
                f"{platform}/{backend} 会把 cudart 包误当主包：{pat}")

    def test_aux_cudart_still_matches(self):
        pat = self.data["aux"]["cudart"]["pattern"]
        self.assertTrue(re.search(pat, "cudart-llama-b12977-bin-win-cuda-13.5-x64.zip"))
        pat = self.data["aux"]["cudart_linux"]["pattern"]
        self.assertTrue(re.search(pat, "cudart-llama-b12977-bin-ubuntu-cuda-13.5-x64.tar.gz"))


if __name__ == "__main__":
    unittest.main()
