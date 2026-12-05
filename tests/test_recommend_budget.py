# -*- coding: utf-8 -*-
"""一键推荐的显存预算：其它程序要扣、本卡自己要加回（F-01 的 bug A）。

实测场景（2026-12）：服务已跑 46 分钟、占 5988/8151 MiB，推荐却写「其它实例占 0 → 可用 7751」。
现在口径是「总 − 别的常驻实例 − 非 llama 进程 − 预留」，llama-server 自己的占用天然被排除。
"""
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))

from core import tuning  # noqa: E402


class ForeignVramTest(unittest.TestCase):
    def test_ignores_llama_server(self):
        total, names = tuning.foreign_vram_mb(
            {"llama-server.exe": 5988, "chrome.exe": 800, "game.exe": 400})
        self.assertEqual(total, 1200)
        self.assertEqual(names[0]["name"], "chrome.exe")

    def test_empty(self):
        self.assertEqual(tuning.foreign_vram_mb({}), (0, []))

    def test_name_variants_of_llama_server(self):
        for name in ("llama-server", "llama_server", "/usr/bin/llama-server", "LLAMA-SERVER.EXE"):
            self.assertEqual(tuning.foreign_vram_mb({name: 100})[0], 0, name)

    def test_ignores_zero_and_negative(self):
        self.assertEqual(tuning.foreign_vram_mb({"a.exe": 0, "b.exe": -5})[0], 0)


class SnapshotBudgetTest(unittest.TestCase):
    def _hw(self, procs, pool=False, others=None):
        with mock.patch.object(tuning, "parse_conf", return_value={}), \
             mock.patch.object(tuning, "pool_cfg", return_value={"enabled": pool}), \
             mock.patch.object(tuning, "pool_instance_info", return_value=others or {}), \
             mock.patch.object(tuning, "gpu_info",
                               return_value={"total_mb": 8151, "used_mb": 5988}), \
             mock.patch.object(tuning, "gpu_process_mem", return_value=procs), \
             mock.patch.object(tuning, "memory_info", return_value={}), \
             mock.patch.object(tuning, "ROOT", ROOT):
            return tuning.hardware_snapshot()

    def test_own_instance_is_added_back(self):
        # 只跑着本卡的 llama-server：可用应当接近满卡，不被自己挤掉
        hw = self._hw({"llama-server.exe": 5988})
        self.assertEqual(hw["vram_foreign_mb"], 0)
        self.assertEqual(hw["vram_free_mb"], 8151 - 400)

    def test_other_programs_are_subtracted(self):
        hw = self._hw({"llama-server.exe": 5988, "chrome.exe": 800})
        self.assertEqual(hw["vram_foreign_mb"], 800)
        self.assertEqual(hw["vram_free_mb"], 8151 - 800 - 400)
        self.assertEqual(hw["vram_foreign_procs"][0]["name"], "chrome.exe")

    def test_pool_instances_and_foreign_both_subtracted(self):
        hw = self._hw({"llama-server.exe": 12000, "chrome.exe": 500},
                      pool=True,
                      others={"other": {"running": True, "vram_measured_mb": 5000}})
        self.assertEqual(hw["vram_others_mb"], 5000)
        self.assertEqual(hw["vram_free_mb"], 8151 - 5000 - 500 - 400)


if __name__ == "__main__":
    unittest.main()
