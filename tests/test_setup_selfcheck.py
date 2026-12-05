# -*- coding: utf-8 -*-
"""守卫：setup.ps1 的 llama-server 自检不能误报「起不来」。

坑：`$v = (cmd /c "… --version 2>&1" | Select-Object -First 1)` —— `Select-Object`
吃到第一行就结束管道，cmd 被提前终止，`$LASTEXITCODE` 变成 -1，于是「版本明明
打印出来了」也被判成起不来（现场实测 piped_exit=-1 / plain_exit=0）。
修法：先接住完整输出和退出码，再取首行；判据是「退出码为 0 且输出里有 version」。
"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SETUP = ROOT / "setup.ps1"
SRC = SETUP.read_text(encoding="utf-8")


class SetupSelfCheckTest(unittest.TestCase):
    def test_captures_output_before_exit_code(self):
        self.assertIn("$verOut = cmd /c", SRC)
        self.assertIn("$verCode = $LASTEXITCODE", SRC)
        out_at = SRC.index("$verOut = cmd /c")
        code_at = SRC.index("$verCode = $LASTEXITCODE")
        self.assertLess(out_at, code_at, "先接输出，再读退出码")

    def test_no_early_terminated_pipeline(self):
        self.assertNotRegex(SRC, r"\$v\s*=\s*\(cmd /c")
        self.assertNotIn("| Select-Object -First 1)", SRC.split("$verOut = cmd /c")[1].split("$verCode")[0],
                         "cmd 的管道里不能有 -First 1（会改写 $LASTEXITCODE）")

    def test_requires_version_line(self):
        # 缺 DLL 时 exe 会在、但 --version 不打印 version；只看退出码会漏
        self.assertIn("$verCode -ne 0 -or -not ($v -match 'version')", SRC)


if __name__ == "__main__":
    unittest.main()
