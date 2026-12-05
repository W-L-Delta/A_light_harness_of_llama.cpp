# -*- coding: utf-8 -*-
"""内存通道探测 + 专家下 CPU 的 roofline 估算。

背景：用户的机器只插了一条内存（实测 Win32_PhysicalMemory 1 条 / 5600 MT/s /
44.8 GB/s），专家走内存时单通道就是瓶颈。双通道同参数应快接近一倍。
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core.panelhwinfo import memory_channels  # noqa: E402
from core.recommend import estimate_tps  # noqa: E402

ACTIVE_MB = 3e9 * 0.58 / (1024 * 1024)      # Qwen4 A3B 在 Q4 下的激活权重


class MemoryChannelTest(unittest.TestCase):
    def test_shape(self):
        ch = memory_channels(force=True)
        for key in ("count", "speed_mts", "bandwidth_gbs", "source"):
            self.assertIn(key, ch)
        self.assertGreaterEqual(int(ch["count"]), 0)
        if ch["count"] and ch["speed_mts"]:
            expect = round(ch["speed_mts"] * 8 * ch["count"] / 1000.0, 1)
            self.assertEqual(ch["bandwidth_gbs"], expect)


class RooflineTest(unittest.TestCase):
    def _qwen4(self, bw):
        return estimate_tps(33555, "RTX 5060 Laptop", 41, 41, 38,
                            active_mb=ACTIVE_MB, ram_bw_gbs=bw)[0]

    def test_single_channel_hits_measured_range(self):
        self.assertGreaterEqual(self._qwen4(38.4), 8)
        self.assertLessEqual(self._qwen4(38.4), 20)

    def test_dual_channel_is_much_faster(self):
        single, dual = self._qwen4(38.4), self._qwen4(76.8)
        self.assertGreater(dual, single * 1.7)

    def test_unknown_bandwidth_falls_back(self):
        tps, src = estimate_tps(33555, "RTX 5060 Laptop", 41, 41, 38,
                                active_mb=ACTIVE_MB, ram_bw_gbs=0)
        self.assertIn("激活", src)
        self.assertGreater(tps, 0)


if __name__ == "__main__":
    unittest.main()
