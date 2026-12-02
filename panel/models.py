"""模型卡：槽位、命名、GGUF 扫描、按卡参数、显示名/提示词/视觉开关。

从 app.py 抽出，供 app 与 trust/recommend 共用；只依赖 config/core，不碰 HTTP。
按功能拆成 modelnames / modelsidecar / modelcards 三个实现模块，本文件只是 facade：
把拆分前 models 模块级暴露的名字全部重新导出，调用方（app/ctl/ops/api/tests）不用改。
"""
from __future__ import annotations

# 拆分前这些 config/trust 的名字就在 models 的命名空间里（tests 会改 models.ROOT /
# models.parse_conf 做隔离），原样保留，保证 `from models import X` 的旧调用方不破。
from config import (CONF, CONF_LOCK, HEADER_RE, KV_RE, PANEL_DIR, ROOT, cfg_get,
                    parse_conf, resolve_path, write_conf_bytes)
from trust import trust_policy  # noqa: F401

from modelnames import (
    QUANT_RE,
    _norm_name,
    base_family_of,
    family_of,
    image_size,
    mmproj_matches,
    model_base_name,
    quant_of,
    strip_quant,
)
from modelsidecar import (
    AVATARS_FILE,
    NAMES_FILE,
    PROMPTS_FILE,
    VISION_FILE,
    _SIDECAR_LOCKS,
    _SIDECAR_LOCKS_GUARD,
    _drop_role_from_sidecar,
    _load_json_dict,
    _sidecar_lock,
    _update_sidecar,
    _write_json_atomic,
    drop_role_data,
    load_avatars,
    load_names,
    load_prompts,
    load_vision,
    save_avatar,
    save_name,
    save_prompt,
    save_vision,
)
from modelcards import (
    DATA_DIR,
    RESERVED_SECTIONS,
    ROLE_ALIAS_KEY,
    ROLE_FILE_KEY,
    ROLE_KEY_RE,
    ROLES,
    SAMPLING_KEYS,
    TOOL_LEVELS,
    _conf_delete_locked,
    all_roles,
    as_int,
    build_models,
    card_settings,
    conf_delete,
    effective_mmproj,
    model_section,
    scan_models,
)

