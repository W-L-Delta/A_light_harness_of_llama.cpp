# -*- coding: utf-8 -*-
"""守卫：install-linux.sh 更新后必须停在分支上（L-12），Linux 脚本语法可解析。

旧写法 `git checkout FETCH_HEAD` 会把 `~/llama-local` 变成 detached HEAD，
之后 `git pull` / `git status` 都提示 not on any branch，下次同步容易懵。
"""
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LINUX = ROOT / "scripts" / "install-linux.sh"
SCRIPTS = ("install-linux.sh", "setup-linux.sh", "start-llama.sh", "open-panel.sh")


def _find_bash():
    found = shutil.which("bash")
    if found:
        return found
    cands = []
    git = shutil.which("git")
    if git:
        g = Path(git).resolve()
        # <git>\cmd\git.exe、<git>\bin\git.exe 两种布局都要覆盖
        cands += [g.parent / "bash.exe",
                  g.parent.parent / "usr" / "bin" / "bash.exe",
                  g.parent.parent / "bin" / "bash.exe"]
    cands.append(Path(r"C:\Program Files\Git\usr\bin\bash.exe"))
    for cand in cands:
        if cand.exists():
            return str(cand)
    return ""


@unittest.skipUnless(LINUX.exists(), "main 分支没有 Linux 安装脚本")
class InstallLinuxTest(unittest.TestCase):
    def setUp(self):
        self.text = LINUX.read_text(encoding="utf-8")

    def test_update_lands_on_branch(self):
        self.assertIn('git -C "$DIR" checkout -q -B "$BRANCH" FETCH_HEAD', self.text)
        self.assertNotIn('git -C "$DIR" checkout -q FETCH_HEAD', self.text,
                         "不能再 checkout FETCH_HEAD，否则是 detached HEAD")

    def test_fetch_uses_ref(self):
        self.assertIn('git -C "$DIR" fetch origin "$REF" --depth 1', self.text)


class LinuxScriptSyntaxTest(unittest.TestCase):
    def test_bash_n(self):
        bash = _find_bash()
        if not bash:
            self.skipTest("没有 bash，跳过 Linux 脚本语法检查")
        checked = 0
        for name in SCRIPTS:
            path = ROOT / "scripts" / name
            if not path.exists():
                continue
            proc = subprocess.run([bash, "-n", str(path)], capture_output=True,
                                  text=True, encoding="utf-8", errors="replace", timeout=60)
            self.assertEqual(proc.returncode, 0,
                             f"{name} 语法错误：{proc.stderr[-500:]}")
            checked += 1
        if not checked:
            self.skipTest("当前分支没有 Linux 脚本（main）")


if __name__ == "__main__":
    unittest.main()
