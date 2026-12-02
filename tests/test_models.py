# -*- coding: utf-8 -*-
"""模型命名/槽位/扫描的单元测试。"""
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "panel"))
import modelcards  # noqa: E402
import models  # noqa: E402
import modelsidecar  # noqa: E402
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


class ScanMmprojOwnershipTest(unittest.TestCase):
    """扫描页的「已配置 → 哪张卡」必须和 build_models 里模型卡的 mmproj 完全一致。"""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="panel-scan-"))
        self.addCleanup(lambda: shutil.rmtree(self.dir, ignore_errors=True))
        self.models_dir = self.dir / "models"
        self.models_dir.mkdir()
        self.base = self.models_dir / "Qwen3.5-9B-Q4_K_M.gguf"
        self.base_mm = self.models_dir / "Qwen3.5-9B-mmproj-F16.gguf"
        self.custom = self.models_dir / "My-Model-Q4_K_M.gguf"
        self.custom_mm = self.models_dir / "My-Model-mmproj-F16.gguf"
        for path in (self.base, self.base_mm, self.custom, self.custom_mm):
            path.write_bytes(b"GGUF")
        # 拆分后 ROOT 在 modelcards、sidecar 文件常量在 modelsidecar
        self._saved = {name: getattr(modelsidecar, name) for name in
                       ("PROMPTS_FILE", "NAMES_FILE", "VISION_FILE", "AVATARS_FILE")}
        self._saved_root = modelcards.ROOT
        modelcards.ROOT = self.dir
        for name in ("PROMPTS_FILE", "NAMES_FILE", "VISION_FILE", "AVATARS_FILE"):
            setattr(modelsidecar, name, self.dir / f"{name.lower()}.json")
        self.addCleanup(self._restore)

    def _restore(self):
        modelcards.ROOT = self._saved_root
        for name, value in self._saved.items():
            setattr(modelsidecar, name, value)

    def _scan_file(self, scan, path):
        target = str(path.resolve()).lower()
        for item in scan["files"]:
            if str((modelcards.ROOT / item["rel"]).resolve()).lower() == target:
                return item
        self.fail(f"{path} 不在扫描结果里")

    def test_base_uses_gpu_section_like_model_card(self):
        values = {
            "model": {"model": str(self.base), "mycard": str(self.custom)},
            "server": {"alias": "x", "alias_mycard": "My Card"},
            "gpu": {"mmproj": str(self.base_mm)},
        }
        build = models.build_models(values)
        self.assertEqual(build["base"]["mmproj"], str(self.base_mm))
        self.assertEqual(build["mycard"]["mmproj"], "")
        scan = models.scan_models(values)
        self.assertEqual(self._scan_file(scan, self.base_mm)["configured_as"], "base:mmproj")
        self.assertEqual(self._scan_file(scan, self.base)["configured_as"], "base")
        # 未配置投影的自建卡不能被 [gpu] 的投影「顺带领养」
        self.assertEqual(self._scan_file(scan, self.base_mm)["role_label"], "Qwen3.5 9B")

    def test_legacy_model_mmproj_stays_with_base(self):
        values = {
            "model": {"model": str(self.base), "mycard": str(self.custom),
                      "mmproj": str(self.base_mm)},
            "server": {"alias": "x", "alias_mycard": "My Card"},
        }
        build = models.build_models(values)
        self.assertEqual(build["base"]["mmproj"], str(self.base_mm))
        self.assertEqual(build["mycard"]["mmproj"], "")
        scan = models.scan_models(values)
        self.assertEqual(self._scan_file(scan, self.base_mm)["configured_as"], "base:mmproj")

    def test_custom_card_own_mmproj_is_attributed(self):
        values = {
            "model": {"model": str(self.base), "mycard": str(self.custom)},
            "server": {"alias": "x", "alias_mycard": "My Card"},
            "gpu": {"mmproj": str(self.base_mm)},
            "mycard": {"mmproj": str(self.custom_mm)},
        }
        build = models.build_models(values)
        self.assertEqual(build["mycard"]["mmproj"], str(self.custom_mm))
        self.assertTrue(build["mycard"]["vision_ok"], build["mycard"]["vision_reason"])
        scan = models.scan_models(values)
        self.assertEqual(self._scan_file(scan, self.custom_mm)["configured_as"], "mycard:mmproj")


if __name__ == "__main__":
    unittest.main()
