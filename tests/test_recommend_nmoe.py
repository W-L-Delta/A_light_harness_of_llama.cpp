# -*- coding: utf-8 -*-
"""REC-01 / REC-02 回归：``--n-cpu-moe`` 的 extra_args 清理与显存/内存估算。

REC-01：``_extra_without_nmoe`` 以前只删 flag 不删值，``--n-cpu-moe 37`` 会留下孤立的
``37``，第二次推荐写出 ``"37 --n-cpu-moe 37"``，llama-server 直接报未知参数退出。
REC-02：``_cpu_moe`` 不认 ``--n-cpu-moe``，8GB 卡上把 30GB 的 MoE 模型估成满卡显存
（33702 MiB）；现在按 nmoe/层数 把专家分到内存侧。
"""
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core import panelhwinfo, tuning  # noqa: E402

SIZE_BYTES = 30 * 1024 ** 3
LAYERS = 48
KV_8192_48 = (8192 / 1024.0) * LAYERS * 0.45  # 172.8 MiB
SIZE_MB = 30 * 1024.0  # 30720 MiB


class ExtraWithoutNmoeTest(unittest.TestCase):
    def test_space_separated_value_removed(self):
        self.assertEqual(tuning._extra_without_nmoe("--n-cpu-moe 37"), "")

    def test_equals_value_removed(self):
        self.assertEqual(tuning._extra_without_nmoe("--n-cpu-moe=37"), "")

    def test_other_args_preserved(self):
        self.assertEqual(
            tuning._extra_without_nmoe("--threads 8 --n-cpu-moe 37 --ctx-size 4096"),
            "--threads 8 --ctx-size 4096")
        self.assertEqual(
            tuning._extra_without_nmoe("--flash-attn on --n-cpu-moe=37"),
            "--flash-attn on")

    def test_cpu_moe_flag_removed(self):
        self.assertEqual(tuning._extra_without_nmoe("--cpu-moe --threads 8"),
                         "--threads 8")

    def test_broken_flag_without_value_keeps_following_args(self):
        self.assertEqual(tuning._extra_without_nmoe("--n-cpu-moe --threads 8"),
                         "--threads 8")

    def test_second_recommend_no_orphan_or_duplicate(self):
        first = tuning._extra_with_moe("--threads 8 --n-cpu-moe 37", 24)
        self.assertEqual(first, "--threads 8 --n-cpu-moe 24")
        second = tuning._extra_with_moe(first, 16)
        tokens = second.split()
        self.assertEqual(tokens.count("--n-cpu-moe"), 1)
        self.assertEqual(tokens[-2:], ["--n-cpu-moe", "16"])
        self.assertNotIn("37", tokens)
        self.assertNotIn("24", tokens)

    def test_zero_nmoe_drops_old_flag(self):
        self.assertEqual(
            tuning._extra_with_moe("--n-cpu-moe 37 --threads 8", 0), "--threads 8")


class RecommendCardIdempotentTest(unittest.TestCase):
    """连着点两次「一键推荐」不能把上一轮的 nmoe 值/flag 重复写进去。"""

    INFO = {
        "path": "", "size": SIZE_BYTES, "ngl": LAYERS, "ctx": 32768,
        "ctk": "q8_0", "ctv": "q8_0", "label": "测试 MoE", "file": "test.gguf",
        "quant": "Q4_K_M", "vision_ok": False, "max_tokens": 4096, "sampling": {},
    }
    META = {"layers": LAYERS, "experts": 256, "experts_used": 8, "ctx_train": 131072}
    HW = {
        "gpu_name": "RTX 5060", "vram_total_mb": 8151, "vram_used_mb": 0,
        "vram_others_mb": 0, "vram_foreign_mb": 0, "vram_foreign_procs": [],
        "vram_free_mb": 7000, "ram_total_gb": 32, "ram_used_gb": 8,
        "ram_channels": 2, "ram_bw_gbs": 50.0, "cpu_threads": 16, "disk_free_gb": 100,
    }
    ANSWERS = {"purposes": ["chat"], "quality": 60, "ctx_per": 32768, "sessions": 1,
               "offload": True, "vision": False, "web": False}

    def _recommend(self, extra):
        cur = {"parallel": 1, "flash_attn": True, "vision": False, "web": False,
               "extra_args": extra}
        with mock.patch.object(tuning, "parse_conf", return_value={}), \
             mock.patch.object(tuning, "all_roles", return_value=["base"]), \
             mock.patch.object(tuning, "build_models", return_value={"base": self.INFO}), \
             mock.patch.object(tuning, "gguf_meta", return_value=self.META), \
             mock.patch.object(tuning, "card_settings", return_value=cur), \
             mock.patch.object(tuning, "hardware_snapshot", return_value=self.HW), \
             mock.patch.object(tuning, "load_bench", return_value={}):
            return tuning.recommend_card({"model": "base", "answers": self.ANSWERS})

    def test_old_nmoe_value_is_consumed(self):
        result = self._recommend("--threads 8 --n-cpu-moe 37")
        tokens = result["proposed"]["extra_args"].split()
        # 旧值 37 只能作为新 flag 的值出现，不能当孤立参数留在前面
        self.assertEqual(tokens.count("--n-cpu-moe"), 1)
        self.assertEqual(tokens[:2], ["--threads", "8"])
        self.assertNotIn("37", tokens[:-1])

    def test_recommend_twice_is_idempotent(self):
        first = self._recommend("--threads 8 --n-cpu-moe=37")["proposed"]["extra_args"]
        second = self._recommend(first)["proposed"]["extra_args"]
        self.assertEqual(second, first)
        tokens = second.split()
        self.assertEqual(tokens.count("--n-cpu-moe"), 1)
        self.assertEqual(tokens.count(tokens[-1]), 1, "nmoe 值不能重复出现")


class CpuMoeEstimateTest(unittest.TestCase):
    INFO = {"ctx": 8192, "ngl": LAYERS, "size": SIZE_BYTES, "layers": LAYERS, "path": ""}

    def _est(self, extra):
        values = {"gpu": {"extra_args": extra}}
        return (panelhwinfo.estimate_vram_mb(values, "base", self.INFO),
                panelhwinfo.estimate_ram_mb(values, "base", self.INFO))

    def test_cpu_moe_recognizes_n_cpu_moe_both_forms(self):
        self.assertTrue(panelhwinfo._cpu_moe(
            {"gpu": {"extra_args": "--n-cpu-moe 37"}}, "base"))
        self.assertTrue(panelhwinfo._cpu_moe(
            {"gpu": {"extra_args": "--n-cpu-moe=37"}}, "base"))
        self.assertFalse(panelhwinfo._cpu_moe(
            {"gpu": {"extra_args": "--threads 8"}}, "base"))

    def test_full_offload_baseline(self):
        vram, ram = self._est("")
        self.assertEqual(vram, int(SIZE_MB + KV_8192_48))
        self.assertEqual(ram, int(SIZE_MB * 0.1))

    def test_n_cpu_moe_space_splits_experts_to_ram(self):
        full_vram, _ = self._est("")
        vram, ram = self._est("--n-cpu-moe 37")
        self.assertLess(vram, full_vram * 0.5, "37/48 层专家下 CPU 后显存应远小于满卡")
        self.assertGreater(ram, SIZE_MB * 0.5, "专家权重应明显挪到内存侧（>50%）")

    def test_n_cpu_moe_equals_form_is_same_estimate(self):
        self.assertEqual(self._est("--n-cpu-moe 37"), self._est("--n-cpu-moe=37"))

    def test_cpu_moe_behavior_unchanged(self):
        vram, ram = self._est("--cpu-moe")
        self.assertEqual(vram, int(SIZE_MB * 0.05 + KV_8192_48))
        # ngl=48：没上 GPU 的层为 0，内存里只有 90% 专家权重
        self.assertEqual(ram, int(SIZE_MB * 0.9))

    def test_override_tensor_behavior_unchanged(self):
        self.assertEqual(self._est("--override-tensor exps=CPU"), self._est("--cpu-moe"))

    def test_layers_from_gguf_when_info_has_no_layers(self):
        info = {"ctx": 8192, "ngl": LAYERS, "size": SIZE_BYTES, "path": "dummy.gguf"}
        values = {"gpu": {"extra_args": "--n-cpu-moe 37"}}
        with mock.patch.object(panelhwinfo, "gguf_meta", return_value={"layers": LAYERS}):
            vram = panelhwinfo.estimate_vram_mb(values, "base", info)
            ram = panelhwinfo.estimate_ram_mb(values, "base", info)
        self.assertLess(vram, SIZE_MB * 0.5)
        self.assertGreater(ram, SIZE_MB * 0.5)


if __name__ == "__main__":
    unittest.main()
