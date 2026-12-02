"""模型 sidecar 读写（从 models.py 拆出）：提示词 / 显示名 / 视觉开关 / 头像。

每个 JSON 文件一把锁 + 唯一临时名 + os.replace，并发写不丢条目、不写坏 JSON；
DATA_DIR 与四个文件路径常量也在这里定义（modelcards 再从本模块导出）。
"""
from __future__ import annotations

import json
import os
import re
import threading
import uuid
from pathlib import Path

from config import PANEL_DIR, parse_conf

DATA_DIR = Path(os.environ.get("LLAMA_PANEL_DATA", str(PANEL_DIR / "data")))


PROMPTS_FILE = DATA_DIR / "model-prompts.json"
NAMES_FILE = DATA_DIR / "model-names.json"
VISION_FILE = DATA_DIR / "model-vision.json"
AVATARS_FILE = DATA_DIR / "model-avatars.json"

# 每个 sidecar 文件一把锁：并发 POST（如 8 个标签页同时改头像）时
# 固定 .tmp 文件名会互相覆盖/写坏 JSON，锁 + 唯一临时名 + os.replace 才是原子的。
_SIDECAR_LOCKS: dict[str, threading.RLock] = {}
_SIDECAR_LOCKS_GUARD = threading.Lock()


def _sidecar_lock(path: Path) -> threading.RLock:
    key = str(path)
    with _SIDECAR_LOCKS_GUARD:
        lock = _SIDECAR_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _SIDECAR_LOCKS[key] = lock
        return lock


def _load_json_dict(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _write_json_atomic(path: Path, data: dict) -> None:
    """唯一临时文件名 + os.replace；调用方必须已持有该文件的 sidecar 锁。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    body = json.dumps(data, ensure_ascii=False, indent=1)
    tmp = path.with_name(
        f".{path.name}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        tmp.write_text(body, encoding="utf-8")
        os.replace(tmp, path)
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


def _update_sidecar(path: Path, mutate) -> dict:
    """每文件锁内「读-改-写」sidecar，避免并发丢条目 / 写坏 JSON。"""
    with _sidecar_lock(path):
        data = _load_json_dict(path)
        result = mutate(data)
        if isinstance(result, dict):
            data = result
        _write_json_atomic(path, data)
        return data


def _drop_role_from_sidecar(path: Path, role: str) -> bool:
    with _sidecar_lock(path):
        data = _load_json_dict(path)
        if role not in data:
            return False
        data.pop(role, None)
        _write_json_atomic(path, data)
        return True


def load_prompts() -> dict:
    try:
        data = json.loads(PROMPTS_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def load_names() -> dict:
    try:
        data = json.loads(NAMES_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def load_vision() -> dict:
    try:
        data = json.loads(VISION_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def save_vision(role: str, on: bool) -> dict:
    role = str(role or "").strip().lower()
    from models import all_roles  # 延迟 import：all_roles 在 modelcards，模块级导入会成环
    roles = set(all_roles(parse_conf()))
    if role not in roles:
        raise ValueError(f"未知模型：{role}")

    def mutate(data):
        data[role] = bool(on)

    return _update_sidecar(VISION_FILE, mutate)


def save_name(role: str, name: str) -> dict:
    role = str(role or "").strip().lower()
    from models import all_roles  # 延迟 import：all_roles 在 modelcards，模块级导入会成环
    roles = set(all_roles(parse_conf()))
    if role not in roles:
        raise ValueError(f"未知模型：{role}")
    name = str(name or "").strip()
    if len(name) > 40:
        raise ValueError("显示名最多 40 个字符")

    def mutate(data):
        if name:
            data[role] = name
        else:
            data.pop(role, None)

    return _update_sidecar(NAMES_FILE, mutate)


def load_avatars() -> dict:
    try:
        data = json.loads(AVATARS_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def save_avatar(role: str, data_url: str) -> dict:
    """保存/清除某个模型卡的自定义头像（data URL），返回全部头像表。"""
    role = str(role or "").strip().lower()
    from models import all_roles  # 延迟 import：all_roles 在 modelcards，模块级导入会成环
    if role not in all_roles(parse_conf()):
        raise ValueError(f"未知模型：{role}")
    url = str(data_url or "").strip()
    if url:
        if not re.match(r"^data:image/(png|jpeg|jpg|webp);base64,", url, re.I):
            raise ValueError("头像只支持 png/jpeg/webp 的 data URL")
        if len(url) > 600_000:
            raise ValueError("头像太大（压缩后应小于 450 KB）")

    def mutate(data):
        if url:
            data[role] = url
        else:
            data.pop(role, None)

    return _update_sidecar(AVATARS_FILE, mutate)


def save_prompt(role: str, text: str) -> dict:
    role = str(role or "").strip().lower()
    from models import all_roles  # 延迟 import：all_roles 在 modelcards，模块级导入会成环
    roles = set(all_roles(parse_conf()))
    if role not in roles:
        raise ValueError(f"未知模型：{role}")
    text = str(text or "").strip()

    def mutate(data):
        if text:
            data[role] = text
        else:
            data.pop(role, None)

    return _update_sidecar(PROMPTS_FILE, mutate)


def drop_role_data(role: str) -> dict:
    """删模型卡时清理四类 sidecar 里的条目；返回 {sidecar: 是否删到了}。"""
    role = str(role or "").strip().lower()
    if not role:
        return {}
    files = {
        "prompts": PROMPTS_FILE,
        "names": NAMES_FILE,
        "vision": VISION_FILE,
        "avatars": AVATARS_FILE,
    }
    return {key: _drop_role_from_sidecar(path, role) for key, path in files.items()}
