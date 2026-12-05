# -*- coding: utf-8 -*-
"""守卫：安装器的「失败降级」契约（L-05）。

两个安装器都必须做到：**第 2 步拿不到 llama.cpp 时，不中断安装**——
配置、systemd 单元 / 计划任务、桌面入口 / 快捷方式照样装好，最后用非零退出码
提示「还差二进制」。用户实测时网络不通，旧版直接退出，结果连桌面图标都没有。

唯一例外：SHA-256 校验失败仍然立即中止（可能被篡改），不降级。
"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LINUX = ROOT / "scripts" / "setup-linux.sh"
WIN = ROOT / "setup.ps1"
DOC = ROOT / "docs" / "INSTALL.md"


@unittest.skipUnless(LINUX.exists(), "main 分支没有 Linux 安装脚本")
class LinuxInstallerTest(unittest.TestCase):
    def setUp(self):
        self.text = LINUX.read_text(encoding="utf-8")

    def test_has_skip_download_flag(self):
        self.assertIn("--skip-download", self.text)
        self.assertIn("SKIP_DOWNLOAD", self.text)

    def test_download_failure_does_not_abort(self):
        # 下载段整体放进子 shell（`( ... ) || {`），里面的 die 只结束子 shell
        self.assertIn("  (\n  command -v jq", self.text, "下载段应包在子 shell 里")
        self.assertIn("  ) || {", self.text, "子 shell 失败要降级而不是退出")
        self.assertIn("BIN_READY=0", self.text)

    def test_hash_mismatch_stays_fatal(self):
        # 校验失败不能降级：那是可能被篡改的包
        self.assertIn('die "SHA-256', self.text)

    def test_ends_with_nonzero_when_binary_missing(self):
        self.assertIn("exit 2", self.text)


class WindowsInstallerTest(unittest.TestCase):
    def setUp(self):
        self.text = WIN.read_text(encoding="utf-8")

    def test_download_failure_throws_instead_of_dying(self):
        self.assertNotIn('Die "下载失败（所有源都不可用）', self.text)
        self.assertIn('throw "下载失败（所有源都不可用）', self.text)

    def test_step2_catches_and_counts_failure(self):
        self.assertIn("$_.Exception.Message -like '下载失败*'", self.text)
        self.assertIn("$fail++", self.text)

    def test_ends_with_nonzero_when_failed(self):
        self.assertRegex(self.text, r"if \(\$fail -gt 0\) \{ exit 1 \}")


class ContractDocTest(unittest.TestCase):
    def test_contract_mentions_degradation(self):
        text = DOC.read_text(encoding="utf-8")
        self.assertIn("降级", text, "安装契约里要写明「下载失败不中断」")
        self.assertIn("SHA-256", text)


if __name__ == "__main__":
    unittest.main()
