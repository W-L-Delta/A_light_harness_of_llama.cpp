"""会话 / 资料持久化与 ini 视图（从 app.py 抽出）。"""
from __future__ import annotations

import json
import os
import shutil
import threading
import time
from pathlib import Path

import tools as local_tools
from config import CONF, ROOT, parse_conf, cfg_get, resolve_path
from core.panelpaths import DATA_DIR, SESS_FILE, log, IS_WIN
from core.workspace import normalize_workspace
from models import as_int


def load_sessions():
    try:
        return json.loads(SESS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None

SESS_BACKUP_DIR = DATA_DIR / "backups"
BACKUP_KEEP = 30


def backup_sessions() -> None:
    """每次写盘前留一份快照，最多保留 BACKUP_KEEP 份。"""
    if not SESS_FILE.exists():
        return
    try:
        SESS_BACKUP_DIR.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        target = SESS_BACKUP_DIR / f"chat-sessions-{stamp}.json"
        if not target.exists():
            shutil.copy2(SESS_FILE, target)
        files = sorted(SESS_BACKUP_DIR.glob("chat-sessions-*.json"))
        for old in files[:-BACKUP_KEEP]:
            old.unlink(missing_ok=True)
    except Exception as exc:  # noqa: BLE001
        log(f"备份会话失败：{exc}")


_SESS_LOCK = threading.Lock()


def save_sessions(payload) -> int:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    body = json.dumps(payload, ensure_ascii=False, indent=1)
    with _SESS_LOCK:                      # 多标签页并发保存会互相截断临时文件
        backup_sessions()
        tmp = SESS_FILE.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_text(body, encoding="utf-8")
        os.replace(tmp, SESS_FILE)
    return SESS_FILE.stat().st_size


def web_cfg(values: dict) -> dict:
    return {
        "enabled": cfg_get(values, "web", "enabled", "false").strip().lower() in ("true", "1", "yes", "on"),
        "engine": cfg_get(values, "web", "engine", "bing").strip().lower() or "bing",
        "fallback": cfg_get(values, "web", "fallback", "360").strip().lower(),
        "max_results": as_int(cfg_get(values, "web", "max_results", "5"), 5),
        "scan_pages": as_int(cfg_get(values, "web", "scan_pages", "3"), 3),
        "fetch_pages": as_int(cfg_get(values, "web", "fetch_pages", "2"), 2),
        "fetch_chars": as_int(cfg_get(values, "web", "fetch_chars", "1600"), 1600),
        "max_chars": as_int(cfg_get(values, "web", "max_chars", "8000"), 8000),
        "timeout": as_int(cfg_get(values, "web", "timeout", "15"), 15),
        "block_private": cfg_get(values, "web", "block_private", "true").strip().lower() in ("true", "1", "yes", "on"),
        "render": (cfg_get(values, "web", "render", "auto").strip().lower() or "auto"),
        "render_timeout": as_int(cfg_get(values, "web", "render_timeout", "45"), 45),
        "render_max_kb": as_int(cfg_get(values, "web", "render_max_kb", "4096"), 4096),
        "site_api": cfg_get(values, "web", "site_api", "true").strip().lower() in ("true", "1", "yes", "on"),
        "search_fallback": cfg_get(values, "web", "search_fallback", "true").strip().lower() in ("true", "1", "yes", "on"),
        "use_system_proxy": cfg_get(values, "web", "use_system_proxy", "false").strip().lower() in ("true", "1", "yes", "on"),
        "engine_fail_limit": as_int(cfg_get(values, "web", "engine_fail_limit", "2"), 2),
        "engine_cooldown": as_int(cfg_get(values, "web", "engine_cooldown", "300"), 300),
        "jina": cfg_get(values, "web", "jina", "true").strip().lower() in ("true", "1", "yes", "on"),
        "jina_base": cfg_get(values, "web", "jina_base", "https://r.jina.ai/"),
        "searxng": cfg_get(values, "web", "searxng", "").strip(),
        "custom_api": cfg_get(values, "web", "custom_api", "").strip(),
        "custom_api_headers": cfg_get(values, "web", "custom_api_headers", "").strip(),
    }


def chat_cfg(values: dict) -> dict:
    threshold = cfg_get(values, "chat", "sum_threshold", "0.5")
    try:
        th = float(threshold)
    except ValueError:
        th = 0.5
    th = min(0.95, max(0.1, th))
    return {
        "summarize": cfg_get(values, "chat", "summarize", "true").strip().lower() in ("true", "1", "yes", "on"),
        "sum_threshold": th,
        "sum_keep": max(1, min(50, as_int(cfg_get(values, "chat", "sum_keep", "4"), 4))),
    }


def tools_state() -> dict:
    values = parse_conf()
    local_tools.set_web_config(web_cfg(values))
    level = cfg_get(values, "tools", "level", "off").strip().lower()
    if level not in local_tools.LEVELS:
        level = "off"
    workspace = cfg_get(values, "tools", "workspace", "") or str(ROOT / "workspace")
    workspace, workspace_note = normalize_workspace(workspace, ROOT, IS_WIN)
    rounds = as_int(cfg_get(values, "tools", "max_rounds", "8"), 8)
    ceiling = cfg_get(values, "tools", "ceiling", "full").strip().lower()
    if ceiling not in local_tools.LEVELS:
        ceiling = "full"
    return {
        "level": level,
        "web": web_cfg(parse_conf()),
        "ceiling": ceiling,
        "levels": [
            {"id": "off", "label": "关闭"},
            {"id": "read", "label": "只读"},
            {"id": "write", "label": "工作区可写"},
            {"id": "full", "label": "完全访问"},
        ],
        "workspace": workspace,
        "workspace_note": workspace_note,
        "max_rounds": rounds,
        "tools": local_tools.catalog(level),
    }
