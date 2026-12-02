"""调参基准（bench.json）读写：从 core/tuning.py 拆出，由 tuning 再导出保持原接口。"""
from __future__ import annotations

import json

from core import atomicfile
from core.panelpaths import BENCH_FILE


def load_bench() -> dict:
    try:
        data = json.loads(BENCH_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_bench(role: str, entry: dict) -> None:
    # 读-改-写要在一把锁里完成：两个标签页同时测速会互相覆盖；
    # 就地 write_text 被中断还会把整个 bench.json 写空（历史实测速度全丢）。
    try:
        atomicfile.update_json(BENCH_FILE, lambda data: data.__setitem__(role, entry))
    except OSError:
        pass
