# -*- coding: utf-8 -*-
"""速度估算：MoE 要按「激活权重」算，不能按全量权重（F-01 的 bug B）。

实测：Qwen4 35B A3B（Q4，41 层，256 专家）在这台 5060 Laptop 上 12–18 tok/s，
旧公式按 33.5 GB 全量算，给出 2.7 tok/s——差的就是「每 token 只读激活专家」这一项。
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core.recommend import estimate_tps  # noqa: E402


class EstimateTpsTest(unittest.TestCase):
    def test_moe_uses_active_weights(self):
        # 激活权重 1.7 GB、专家下 CPU → 应落在实测区间附近，而不是 2.7
        tps, src = estimate_tps(33555, "RTX 5060 Laptop", 41, 41, 39, active_mb=1700)
        self.assertGreaterEqual(tps, 8)
        self.assertLessEqual(tps, 25)
        self.assertIn("激活", src)

    def test_moe_active_all_on_gpu(self):
        tps, _ = estimate_tps(33555, "RTX 5060 Laptop", 41, 41, 0, active_mb=1700)
        self.assertGreater(tps, 30)

    def test_dense_falls_back_to_old_formula(self):
        tps, src = estimate_tps(5000, "RTX 5060 Laptop", 32, 32, 0)
        self.assertGreater(tps, 40)
        self.assertIn("带宽", src)

    def test_zero_active_uses_dense_path(self):
        a, _ = estimate_tps(5000, "RTX 5060 Laptop", 32, 32, 0, active_mb=0)
        b, _ = estimate_tps(5000, "RTX 5060 Laptop", 32, 32, 0)
        self.assertEqual(a, b)


class GgufMetaTest(unittest.TestCase):
    def test_reader_accepts_expert_used_count(self):
        src = (ROOT / "panel" / "core" / "gguf.py").read_text(encoding="utf-8")
        self.assertIn(".expert_used_count", src)
        # 不能把两个后缀塞进同一个 endswith 的位置参数里
        self.assertNotIn('endswith(".expert_count", ".expert_used_count")', src)


if __name__ == "__main__":
    unittest.main()
