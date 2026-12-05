# -*- coding: utf-8 -*-
"""速度估算校准（F-01 bug B 收尾）。

实测夹具（这台机器）：
- Qwen3.5-9B Q4，全部层上卡 → **约 50 tok/s**
- Qwen4 35B A3B Q4，专家下 CPU → **12–18 tok/s**
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core.recommend import active_params_b, estimate_tps  # noqa: E402


class DenseCalibrationTest(unittest.TestCase):
    def test_9b_all_layers_on_gpu(self):
        tps, _ = estimate_tps(5417, "RTX 5060 Laptop", 35, 35, 0)
        self.assertGreaterEqual(tps, 45)
        self.assertLessEqual(tps, 60)

    def test_partial_offload_scales_with_layers(self):
        full, _ = estimate_tps(5417, "RTX 5060 Laptop", 35, 35, 0)
        half, _ = estimate_tps(5417, "RTX 5060 Laptop", 18, 35, 0)
        self.assertLess(half, full * 0.7)

    def test_near_full_counts_as_full(self):
        a, _ = estimate_tps(5417, "RTX 5060 Laptop", 35, 36, 0)
        b, _ = estimate_tps(5417, "RTX 5060 Laptop", 36, 36, 0)
        self.assertAlmostEqual(a, b, delta=4)


class MoeActiveParamsTest(unittest.TestCase):
    def test_parse_a3b(self):
        self.assertEqual(active_params_b("Qwen4-35B-A3B-Q4_K_M.gguf"), 3.0)
        self.assertEqual(active_params_b("Qwen3.6-35B-A3B"), 3.0)

    def test_no_marker(self):
        self.assertEqual(active_params_b("Qwen3.5-9B-Q4_K_M"), 0.0)
        self.assertEqual(active_params_b(""), 0.0)

    def test_qwen4_moe_estimate_hits_measured_range(self):
        active_mb = 3e9 * 0.58 / (1024 * 1024)      # Q4 下的激活权重
        tps, src = estimate_tps(33555, "RTX 5060 Laptop", 41, 41, 38, active_mb=active_mb)
        self.assertGreaterEqual(tps, 9)
        self.assertLessEqual(tps, 20)
        self.assertIn("激活", src)


if __name__ == "__main__":
    unittest.main()
