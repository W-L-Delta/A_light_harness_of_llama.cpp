"""模型卡：槽位、命名、GGUF 扫描、按卡参数、显示名/提示词/视觉开关。

从 app.py 抽出，供 app 与 trust/recommend 共用；只依赖 config/core，不碰 HTTP。
"""
from __future__ import annotations

import json
import os
import re
import threading
import uuid
from pathlib import Path

from config import (CONF, CONF_LOCK, HEADER_RE, KV_RE, PANEL_DIR, ROOT, cfg_get,
                    parse_conf, resolve_path, write_conf_bytes)
from trust import trust_policy

DATA_DIR = Path(os.environ.get("LLAMA_PANEL_DATA", str(PANEL_DIR / "data")))


SAMPLING_KEYS = (
    "temp", "top_p", "top_k", "min_p",
    "presence_penalty", "frequency_penalty",
    "repeat_penalty", "repeat_last_n", "dry_multiplier",
)

TOOL_LEVELS = ("off", "read", "write", "full")


ROLES = [
    ("base", "Qwen3.5 9B", "-Base"),
]
ROLE_FILE_KEY = {
    "base": "model",
}
ROLE_ALIAS_KEY = {
    "base": "alias",
}
ROLE_KEY_RE = re.compile(r"^[a-z0-9_]{2,32}$")
# 这些是全局段名，不能被自建卡占用（否则新建/删除会写坏或整段删掉全局配置）
RESERVED_SECTIONS = {
    "server", "models", "model", "gpu", "vision", "sampling", "chat",
    "web", "tools", "extra", "global", "mmproj",
    # 全局段：漏掉它们就能建一张同名卡，删卡时整段被 drop_sections 删掉
    # （"panel" 会清掉访问口令，"pool" 清常驻池，"shell" 清白名单）
    "panel", "pool", "shell",
}


def _norm_name(t: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(t or "").lower())


def family_of(name: str) -> str:
    """展示用家族（决定皮肤/图标）：文件名同时含两家时优先 deepseek，
    保持 DeepSeek-R1-* 这类蒸馏模型仍用 deepseek 皮肤。"""
    low = str(name or "").lower()
    if "deepseek" in low:
        return "deepseek"
    if "qwen" in low:
        return "qwen"
    return "other"


def base_family_of(name: str) -> str:
    """底模家族：蒸馏模型形如 DeepSeek-V4-Pro-Qwen3.5-9B-…，
    底模是更靠后出现的那个名字（这里应为 qwen）。仅作技术信息展示。"""
    low = str(name or "").lower()
    pq, pd = low.find("qwen"), low.find("deepseek")
    if pq >= 0 and (pd < 0 or pq > pd):
        return "qwen"
    if pd >= 0:
        return "deepseek"
    return "other"


QUANT_RE = re.compile(r"[._\-]?(I?Q\d[\w]*|F16|F32|BF16|F8|MXFP4)$", re.I)


def strip_quant(stem: str) -> str:
    return QUANT_RE.sub("", str(stem or ""))


def model_base_name(filename: str) -> str:
    """从文件名里去掉量化段，得到「模型名+版本」：
    Qwen3.5-9B-Q4_K_M.gguf -> Qwen3.5-9B
    DeepSeek-V4-Pro-Qwen3.5-9B-UNCENSORED-heretic.Q4_K_M.gguf
        -> DeepSeek-V4-Pro-Qwen3.5-9B-UNCENSORED-heretic
    """
    return strip_quant(Path(str(filename or "")).stem)


def mmproj_matches(model_file: str, mmproj_file: str) -> bool:
    """视觉投影是否「就是」这个模型的投影。

    判定用名字+版本相等，或只差一个很短的尾巴（如 -UD / -INSTRUCT）。
    不能用「互相包含」：Qwen3.5-9B 的投影会被
    DeepSeek-V4-Pro-Qwen3.5-9B-...mmproj 误判为匹配（那其实是微调版的投影）。
    """
    base = _norm_name(model_base_name(model_file))
    if not base:
        return False
    mm_stem = re.sub(r"mmproj|projector", "", Path(str(mmproj_file or "")).stem, flags=re.I)
    mm = _norm_name(strip_quant(mm_stem))
    if not mm:
        return False
    if base == mm:
        return True
    if mm.startswith(base):                      # 投影名多带了后缀
        return True
    if base.startswith(mm) and len(base) - len(mm) <= 6:   # 模型名多带了 -UD 之类
        return True
    return False


def conf_delete(section_keys: dict, drop_sections=()) -> None:
    """删掉配置里的若干键 / 整段。"""
    with CONF_LOCK:
        _conf_delete_locked(section_keys, drop_sections)


def _conf_delete_locked(section_keys: dict, drop_sections=()) -> None:
    raw = CONF.read_bytes()
    bom = raw.startswith(b"\xef\xbb\xbf")
    text = raw.decode("utf-8-sig")
    newline = "\r\n" if "\r\n" in text else "\n"
    drops = {str(x).strip().lower() for x in (drop_sections or ())}
    targets = {str(k).strip().lower(): {str(x).strip().lower() for x in v}
               for k, v in (section_keys or {}).items()}
    out, cur = [], "global"
    for line in text.splitlines():
        h = HEADER_RE.match(line)
        if h:
            cur = h.group(1).strip().lower()
            if cur in drops:
                continue          # 整段删除：段头也一起删掉，别留空段
            out.append(line)
            continue
        if cur in drops:
            continue
        m = KV_RE.match(line)
        if m and cur in targets and m.group(2).strip().lower() in targets[cur]:
            continue
        out.append(line)
    body = newline.join(out)
    if not body.endswith(newline):
        body += newline
    write_conf_bytes((b"\xef\xbb\xbf" if bom else b"") + body.encode("utf-8"))


def all_roles(values: dict) -> dict:
    """全部模型槽位：内置三个 + 配置里额外的 [model] 键（用户自建的模型卡）。

    返回 {role: {label, switch, file_key, alias_key, builtin}}
    """
    roles = {}
    for r, label, sw in ROLES:
        roles[r] = {"label": label, "switch": sw, "file_key": ROLE_FILE_KEY[r],
                    "alias_key": ROLE_ALIAS_KEY[r], "builtin": True}
    model_sec = values.get("model") or {}
    # [model] 段里既有 base 的 model=...，也有 qwen36/deepseek/自建卡的条目，
    # 所以要把「内置键名」和「内置值名」都排除，否则会多出一个叫 model 的假槽位
    builtin_keys = set(ROLE_FILE_KEY) | set(ROLE_FILE_KEY.values())
    for key, rel in model_sec.items():
        k = str(key).strip().lower()
        if not rel or k in builtin_keys or k in RESERVED_SECTIONS or k in roles:
            continue
        if not ROLE_KEY_RE.match(k):
            continue
        alias = cfg_get(values, "server", "alias_" + k, "") or ""
        stem = Path(str(rel).replace("\\", "/").split("/")[-1]).stem
        nice = strip_quant(stem) or k
        # alias 通常是模型 id（全小写带横线），不是给人看的名字；
        # 只有用户手动改过（含空格/大写）才当作显示名
        label = alias if (alias and ((" " in alias) or alias != alias.lower())) else nice
        roles[k] = {"label": label, "switch": k, "file_key": k,
                    "alias_key": "alias_" + k, "builtin": False}
    return roles




def model_section(role: str) -> str:
    """模型卡参数所在的配置段：内置 base 用 [gpu]，自建卡用自己的 [<role>] 段。"""
    return "gpu" if role == "base" else str(role or "")


def effective_mmproj(values: dict, role: str) -> str:
    """这张卡实际使用的视觉投影（--mmproj）。

    规则只有一个，扫描页/模型卡/启动脚本都用它：
    * 先看这张卡自己的段（base 是 [gpu]，自建卡是 [<role>]）；
    * base 再兼容旧版单模型配置的 [model] mmproj（老配置升级过来还在用）；
    * 自建卡不回落 [model] mmproj，否则所有卡都会认领 base 的那一份投影。
    """
    rel = cfg_get(values, model_section(role), "mmproj", "")
    if not rel and role == "base":
        rel = cfg_get(values, "model", "mmproj", "")
    return str(rel or "").strip()


def as_int(value, default: int) -> int:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default

def image_size(path: Path):
    try:
        return path.stat().st_size
    except OSError:
        return 0



def quant_of(name: str) -> str:
    """从文件名里猜量化格式，例如 Q4_K_M / Q5_K_S / IQ4_XS / F16。"""
    m = re.search(r"(IQ\d[A-Z_]*|Q\d[_A-Z0-9]*|F16|F32|BF16)", name, re.I)
    return m.group(1).upper() if m else ""




def scan_models(values: dict) -> dict:
    """扫描 models/ 目录（含子目录），列出所有 gguf 及它们是否已配置。

    归属判定只走 build_models/effective_mmproj 这一套逻辑，
    保证扫描页显示的「已配置 → 哪张卡」和模型卡上的 mmproj 完全一致。
    """
    models_dir = ROOT / "models"
    models_info = build_models(values)
    roles = all_roles(values)
    configured = {}
    for role, info in models_info.items():
        if info.get("path"):
            try:
                configured[str(Path(info["path"]).resolve()).lower()] = role
            except OSError:
                pass
        mm_rel = str(info.get("mmproj") or "")
        if mm_rel:
            try:
                key = str(resolve_path(mm_rel).resolve()).lower()
                # 同一份投影被多张卡引用时保留第一张（base 优先），不来回覆盖
                configured.setdefault(key, role + ":mmproj")
            except Exception:  # noqa: BLE001
                pass
    # 除了 ROOT/models，还要扫「配置里引用的模型所在目录」
    # Linux 上模型常常放在 Windows 盘的挂载点里，不在 ROOT 下
    scan_dirs = []
    if models_dir.is_dir():
        scan_dirs.append(models_dir)
    for _role, _info in models_info.items():
        dirs_for_role = []
        _path = str(_info.get("path") or "")
        if _path:
            dirs_for_role.append(Path(_path).parent)
        mm_rel = str(_info.get("mmproj") or "")
        if mm_rel:
            # 视觉投影可能放在另一个目录（Linux 上模型常跨挂载点），也要扫到
            try:
                dirs_for_role.append(resolve_path(mm_rel).parent)
            except Exception:  # noqa: BLE001
                pass
        for parent in dirs_for_role:
            try:
                if parent.is_dir() and parent not in scan_dirs:
                    scan_dirs.append(parent)
            except OSError:
                continue

    files = []
    seen_paths = set()
    for scan_dir in scan_dirs:
        for item in sorted(scan_dir.rglob("*.gguf"), key=lambda x: str(x).lower()):
            _key = str(item.resolve()).lower()
            if _key in seen_paths:
                continue
            seen_paths.add(_key)
            try:
                rel = str(item.relative_to(ROOT)).replace("\\", "/")
            except ValueError:
                rel = str(item)
            low = item.name.lower()
            is_mm = ("mmproj" in low) or ("projector" in low) or (".mmproj." in low)
            configured_as = configured.get(str(item.resolve()).lower(), "")
            files.append({
                "name": item.name,
                "rel": rel,
                "size": image_size(item),
                "mmproj": is_mm,
                "quant": quant_of(item.name),
                "family": family_of(item.name),
                "base_family": base_family_of(item.name),
                "configured_as": configured_as,
                "role_label": (roles.get(configured_as.split(":")[0], {}) or {}).get("label", ""),
            })
    return {
        "root": str(models_dir),
        "files": files,
        "slots": [{"role": r, "label": i["label"]} for r, i in roles.items()],
    }


def build_models(values: dict) -> dict:
    gpu_defaults = {
        "ngl": as_int(cfg_get(values, "gpu", "n_gpu_layers", "99"), 99),
        "ctx": as_int(cfg_get(values, "gpu", "ctx_size", "8192"), 8192),
        "ctk": cfg_get(values, "gpu", "cache_type_k", "q8_0"),
        "ctv": cfg_get(values, "gpu", "cache_type_v", "q8_0"),
    }
    prompts = load_prompts()
    names = load_names()
    vision_wanted = load_vision()
    avatars = load_avatars()

    # 视觉投影（mmproj）只对支持多模态的模型有意义，且必须真的存在投影文件

    models = {}
    for role, _info in all_roles(values).items():
        label = _info["label"]
        section = model_section(role)
        rel = cfg_get(values, "model", _info["file_key"], "")
        path = resolve_path(rel) if rel else None
        low = rel.lower()
        # 注意顺序：DeepSeek-R1 的权重是 Qwen3 蒸馏，文件名里同时含 qwen，必须先判 deepseek
        family = family_of(rel)
        mmproj_rel = effective_mmproj(values, role)
        mmproj_path = resolve_path(mmproj_rel) if mmproj_rel else None
        mmproj_ok = bool(mmproj_path and mmproj_path.exists())
        # 不再按「家族」一刀切：只要该槽位配了 mmproj 且文件存在，就允许开启。
        # （用户可能给非 Qwen 模型强行配投影；能不能真的看图由模型本身决定，
        #   这里只负责不挡路，并在提示里说明风险）
        if not mmproj_rel:
            vision_ok, vision_reason = False, "没有与模型匹配的投影文件（新建卡时会自动配对）"
        elif not mmproj_ok:
            vision_ok, vision_reason = False, "投影文件不存在：" + mmproj_rel
        elif not mmproj_matches(rel, mmproj_rel):
            # 交叉配置一律禁用：投影的隐层维度对不上，启动必失败
            vision_ok, vision_reason = False, ("投影与模型名不匹配，已禁用："
                                               + os.path.basename(mmproj_rel))
        else:
            vision_ok = True
            vision_reason = "视觉可用（" + os.path.basename(mmproj_rel) + "）"
        # ---- 按卡策略（卡段没写就回落全局，老配置行为不变）----
        vflag = cfg_get(values, section, "vision", "").strip().lower()
        vision_on = (vflag in ("true", "1", "yes", "on") if vflag
                     else cfg_get(values, "vision", "enabled", "false").strip().lower() == "true")
        wflag = cfg_get(values, section, "web", "").strip().lower()
        web_on = (wflag in ("true", "1", "yes", "on") if wflag
                  else cfg_get(values, "web", "enabled", "false").strip().lower() == "true")
        tlevel = cfg_get(values, section, "tools_level", "").strip().lower()
        if tlevel not in TOOL_LEVELS:
            # 卡上没写上限时，用「本机允许的上限」而不是「默认权限」：
            # 默认权限（level=read）只决定新会话从哪一档起步，不该把菜单夹死
            tlevel = cfg_get(values, "tools", "ceiling", "full").strip().lower()
        if tlevel not in TOOL_LEVELS:
            tlevel = "full"
        par_card = max(1, min(16, as_int(
            cfg_get(values, section, "parallel", cfg_get(values, "server", "parallel", "1")), 1)))
        fa_card = cfg_get(values, section, "flash_attn",
                          cfg_get(values, "gpu", "flash_attn", "on")).strip().lower()
        tp = trust_policy(values, role)
        models[role] = {
            "role": role,
            "builtin": bool(_info.get("builtin", True)),
            "base_family": base_family_of(rel),
            "family": family,
            "system_prompt": prompts.get(role, ""),
            "display_name": names.get(role, ""),
            "avatar": avatars.get(role, ""),
            "vision_wanted": bool(vision_wanted.get(role, False)),
            "label": label,
            "file": rel,
            "path": str(path) if path else "",
            "exists": bool(path and path.exists()),
            "empty": not str(rel or "").strip(),
            "size": image_size(path) if (path and path.exists()) else 0,
            "alias": cfg_get(values, "server", _info["alias_key"], "") or role,
            "section": section,
            "ngl": as_int(cfg_get(values, section, "n_gpu_layers", gpu_defaults["ngl"]), gpu_defaults["ngl"]),
            "ctx": as_int(cfg_get(values, section, "ctx_size", gpu_defaults["ctx"]), gpu_defaults["ctx"]),
            "ctk": cfg_get(values, section, "cache_type_k", gpu_defaults["ctk"]),
            "ctv": cfg_get(values, section, "cache_type_v", gpu_defaults["ctv"]),
            "sampling": {k: cfg_get(values, section, k, cfg_get(values, "sampling", k, "")) for k in SAMPLING_KEYS},
            "max_tokens": as_int(cfg_get(values, section, "max_tokens", "4096"), 4096),
            "vision_ok": vision_ok,
            "vision_reason": vision_reason,
            "mmproj": mmproj_rel,
            # 按卡策略：视觉/联网/工具上限/并发/FA（回落全局）
            "vision": bool(vision_on and vision_ok),
            "web": bool(web_on),
            "tools_level": tlevel,
            "parallel": par_card,
            "flash_attn": fa_card in ("on", "true", "1", "yes"),
            "extra_args": cfg_get(values, section, "extra_args", ""),
            # 信任等级：问不问 / 问多细 / 能连用几步
            "trust": tp["level"],
            "trust_ask": tp["ask"],
            "trust_steps": tp["steps"],
            "trust_explicit": tp["explicit"],
        }
    return models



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
    roles = set(all_roles(parse_conf()))
    if role not in roles:
        raise ValueError(f"未知模型：{role}")

    def mutate(data):
        data[role] = bool(on)

    return _update_sidecar(VISION_FILE, mutate)


def save_name(role: str, name: str) -> dict:
    role = str(role or "").strip().lower()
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





def card_settings(values: dict, role: str) -> dict:
    """这张卡的「策略类」设置：视觉 / 联网 / 工具上限 / 并发 / FA。

    统一从 build_models 取（卡段没写就回落全局），避免两处各算一套。
    """
    info = build_models(values).get(role) or {}
    return {
        "role": role,
        "section": info.get("section") or ("gpu" if role == "base" else role),
        "vision": bool(info.get("vision")),
        "vision_ok": bool(info.get("vision_ok")),
        "vision_reason": info.get("vision_reason") or "",
        "web": bool(info.get("web")),
        "tools_level": info.get("tools_level") or "off",
        "parallel": int(info.get("parallel") or 1),
        "flash_attn": bool(info.get("flash_attn")),
        "extra_args": info.get("extra_args") or "",
    }
