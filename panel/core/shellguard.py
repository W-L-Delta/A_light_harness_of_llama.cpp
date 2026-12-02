"""shell 工具的安全护栏：高危命令识别 + 审计日志。

**明确边界**：这不是沙箱。`full` 权限下模型仍然能在本机执行命令，
prompt injection 依然可能诱导它去做坏事。这里做两件事：

1. **不让「静默执行」存在**：`exec_tool` 对 shell 要求显式 `confirm`，
   前端在「完全权限 + 从不询问」下也会强制弹一次确认。
2. **留下可追溯的记录**：每次执行/被拒都写 `shell-audit.log`（JSONL）。

高危模式只用于「提高确认强度 / 打标签」，不是白名单——拦不住的东西不能假装拦住了。
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path

from core.panelpaths import DATA_DIR

AUDIT_FILE = DATA_DIR / "shell-audit.log"
AUDIT_MAX_BYTES = 4 * 1024 * 1024

# (标签, 正则, 说明)。覆盖 POSIX 与 PowerShell 两边常见的不可逆操作。
_RULES: list[tuple[str, re.Pattern, str]] = [
    ("rm-root", re.compile(r"\brm\s+-[A-Za-z]*[rf][A-Za-z]*\s+/(\s|$|\*)"), "递归删除根目录"),
    ("mkfs", re.compile(r"\bmkfs(\.\w+)?\b"), "格式化文件系统"),
    ("dd-device", re.compile(r"\bdd\b[^\n]*\bof=/dev/"), "直接写块设备"),
    ("fork-bomb", re.compile(r":\s*\(\s*\)\s*\{[^}]*\}\s*;\s*:"), "fork 炸弹"),
    ("shutdown", re.compile(r"\b(shutdown|reboot|poweroff|halt)\b", re.I), "关机 / 重启"),
    ("win-power", re.compile(r"\b(Stop-Computer|Restart-Computer)\b", re.I), "关机 / 重启（PowerShell）"),
    ("disk", re.compile(r"\b(Format-Volume|Clear-Disk|Remove-Partition|Initialize-Disk)\b", re.I), "磁盘操作"),
    ("reg-delete", re.compile(r"\breg(\.exe)?\s+delete\b", re.I), "删除注册表项"),
    ("win-system-write", re.compile(r">\s*[A-Za-z]:\\Windows\\", re.I), "覆盖系统目录文件"),
    ("posix-system-write", re.compile(r">\s*/etc/"), "覆盖 /etc 下的文件"),
    ("curl-pipe-sh", re.compile(r"\b(curl|wget)\b[^\n|]*\|\s*(sudo\s+)?(ba|z|da)?sh\b", re.I), "管道执行远程脚本"),
    ("ps-pipe-iex", re.compile(r"\b(iwr|Invoke-WebRequest|curl)\b[^\n|]*\|\s*(iex|Invoke-Expression)\b", re.I),
     "管道执行远程脚本（PowerShell）"),
    ("certutil-download", re.compile(r"\b(certutil|bitsadmin)\b[^\n]*-(urlcache|transfer)\b", re.I), "下载远程文件"),
    ("chmod-setuid", re.compile(r"\bchmod\s+[ugo\+]*s[ugo\+]*\b|\bchmod\s+4\d{3}\b"), "设置 setuid 位"),
    ("win-defender-off", re.compile(r"\b(Set-MpPreference|Add-MpPreference)\b[^\n]*-Disable", re.I), "关闭 Defender"),
    ("shadow-access", re.compile(r"/etc/shadow\b", re.I), "读取 /etc/shadow"),
]


def risk_reasons(command: str) -> list[str]:
    """返回命中的高危说明（空列表表示没有命中已知模式）。"""
    text = str(command or "")
    if not text.strip():
        return []
    out: list[str] = []
    for _tag, pattern, label in _RULES:
        if pattern.search(text) and label not in out:
            out.append(label)
    return out


def needs_confirm(tool: str, args: dict, confirmed: bool) -> bool:
    """shell 没有显式确认就不执行 —— 这是「静默执行不存在」的服务端保证。"""
    return str(tool or "") == "shell" and not confirmed


def _rotate_if_big() -> None:
    try:
        if AUDIT_FILE.exists() and AUDIT_FILE.stat().st_size > AUDIT_MAX_BYTES:
            backup = AUDIT_FILE.with_suffix(".log.1")
            if backup.exists():
                backup.unlink()
            AUDIT_FILE.rename(backup)
    except OSError:
        pass


def audit(event: dict) -> None:
    """追加一条 JSONL。任何失败都吞掉——审计不能反过来把工具调用搞崩。"""
    try:
        record = {"ts": round(time.time(), 3), "at": time.strftime("%Y-%m-%d %H:%M:%S")}
        record.update(event or {})
        _rotate_if_big()
        AUDIT_FILE.parent.mkdir(parents=True, exist_ok=True)
        with open(AUDIT_FILE, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    except Exception:  # noqa: BLE001
        pass


def tail(limit: int = 20) -> list[dict]:
    """读最近几条审计记录（给控制台/排障用）。"""
    if not AUDIT_FILE.exists():
        return []
    try:
        lines = AUDIT_FILE.read_text(encoding="utf-8", errors="replace").splitlines()[-limit:]
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out
