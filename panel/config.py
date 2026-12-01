"""ini 配置读写（独立模块，供 app / models / trust 共用）。

保留注释、缩进、行内注释、BOM 与换行风格。
"""
from __future__ import annotations

import os
import re
import shutil
import threading
from datetime import datetime
from pathlib import Path

ROOT = Path(os.environ.get("LLAMA_CPP_ROOT", str(Path(__file__).resolve().parent.parent)))
CONF = Path(os.environ.get("LLAMA_PANEL_CONF", str(ROOT / "scripts" / "llama.conf.ini")))
PANEL_DIR = Path(__file__).resolve().parent
BACKUP_DIR = PANEL_DIR / "backups"

HEADER_RE = re.compile(r"^\s*\[([^\]]+)\]\s*$")
KV_RE = re.compile(r"^(\s*)([A-Za-z0-9_.\-]+)(\s*=\s*)(.*)$")
CONF_LOCK = threading.RLock()


def write_conf_bytes(data: bytes) -> None:
    """原子替换配置文件：同目录临时文件 + os.replace，失败保留原文件。"""
    with CONF_LOCK:
        CONF.parent.mkdir(parents=True, exist_ok=True)
        tmp = CONF.with_name(f".{CONF.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        try:
            tmp.write_bytes(data)
            os.replace(tmp, CONF)
        finally:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass


def parse_conf(path: Path | None = None) -> dict:
    path = path or CONF
    values: dict[str, dict[str, str]] = {}
    if not path.exists():
        return values
    try:
        raw = path.read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        # 文件存在但读不了（权限/是目录/被锁）时返回空配置，
        # 由调用方区分「不存在」与「存在但损坏」，不要把接口打成 500
        return values
    section = "global"
    for line in raw.splitlines():
        text = line.strip()
        if not text or text[0] in "#;":
            continue
        header = HEADER_RE.match(text)
        if header:
            section = header.group(1).strip().lower()
            continue
        if "=" in text:
            key, val = text.split("=", 1)
            hash_at = re.search(r"(?<=\s)#", val)
            if hash_at:
                val = val[:hash_at.start()]
            val = val.strip()
            values.setdefault(section, {})[key.strip().lower()] = val
    return values


def cfg_get(values: dict, section: str, key: str, default=""):
    section_values = values.get(section)
    if not section_values:
        return default
    value = section_values.get(key)
    return default if value in (None, "") else value


def backup_conf() -> None:
    with CONF_LOCK:
        if not CONF.exists():
            return
        BACKUP_DIR.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        shutil.copy2(CONF, BACKUP_DIR / f"llama.conf.{stamp}.ini")
        for old in sorted(BACKUP_DIR.glob("llama.conf.*.ini"))[:-20]:
            try:
                old.unlink()
            except OSError:
                pass


def update_conf(updates: dict[str, dict[str, str]]) -> None:
    """按 section/key 就地改值，保留缩进、行内注释、BOM 与换行符。"""
    with CONF_LOCK:
        _update_conf_locked(updates)


def _update_conf_locked(updates: dict[str, dict[str, str]]) -> None:
    raw = CONF.read_bytes()
    bom = raw.startswith(b"\xef\xbb\xbf")
    text = raw.decode("utf-8-sig")
    newline = "\r\n" if "\r\n" in text else "\n"

    for section, items in updates.items():
        for key, value in items.items():
            text_v = str(value)
            if any(ch in text_v for ch in ("\n", "\r")):
                raise ValueError(f"配置值不能包含换行：{section}.{key}")
    pending = {section: dict(items) for section, items in updates.items()}
    out: list[str] = []
    section = "global"

    def flush(name: str) -> None:
        items = pending.pop(name, None)
        if items:
            for key, value in items.items():
                out.append(f"{key} = {value}")

    for line in text.splitlines():
        header = HEADER_RE.match(line)
        if header:
            flush(section)
            section = header.group(1).strip().lower()
            out.append(line)
            continue
        match = KV_RE.match(line)
        if match and section in pending:
            key = match.group(2).strip().lower()
            if key in pending[section]:
                value = pending[section].pop(key)
                rest = match.group(4)
                hash_at = rest.find("#")
                if hash_at >= 0:
                    body = rest[:hash_at]
                    tail = rest[len(body.rstrip()):]
                else:
                    body, tail = rest, ""
                if not body.strip():
                    tail = rest
                out.append(f"{match.group(1)}{match.group(2)}{match.group(3)}{value}{tail}")
                if not pending[section]:
                    del pending[section]
                continue
        out.append(line)

    flush(section)
    for name, items in pending.items():
        out.append("")
        out.append(f"[{name}]")
        for key, value in items.items():
            out.append(f"{key} = {value}")

    body = newline.join(out)
    if text.endswith(("\n", "\r\n")):
        body += newline
    encoded = body.encode("utf-8")
    write_conf_bytes((b"\xef\xbb\xbf" + encoded) if bom else encoded)


def resolve_path(value: str) -> Path:
    path = Path(value)
    return path if path.is_absolute() else ROOT / path
