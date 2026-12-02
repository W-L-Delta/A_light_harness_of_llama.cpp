"""原子写 + 每文件锁：JSON sidecar 的统一写法。

写：同目录唯一临时名 → os.replace；读-改-写：同一把锁里完成，避免并发丢更新。
modelsidecar.py / modellook.py / panelsess.py 早就是这套写法，这里抽出来给 tuning / hwinfo 复用。
"""
from __future__ import annotations

import json
import os
import tempfile
import threading
from pathlib import Path

_LOCKS: dict[str, threading.RLock] = {}
_GUARD = threading.Lock()


def _lock_for(path: Path) -> threading.RLock:
    key = str(path)
    with _GUARD:
        return _LOCKS.setdefault(key, threading.RLock())


def _write_locked(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=1)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass


def write_json(path: Path, data) -> None:
    with _lock_for(path):
        _write_locked(path, data)


def update_json(path: Path, mutate, default=None):
    """读 → mutate(data) → 写，全程持锁。文件坏/不存在时用 default 起头。"""
    with _lock_for(path):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                data = {}
        except (OSError, ValueError):
            data = dict(default) if isinstance(default, dict) else {}
        mutate(data)
        _write_locked(path, data)
        return data
