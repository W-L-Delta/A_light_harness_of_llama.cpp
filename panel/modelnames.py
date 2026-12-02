"""模型命名与文件信息（从 models.py 拆出的纯函数）。

文件名 → 家族 / 底模家族 / 去量化基名 / 量化格式 / 投影匹配 / 文件大小；
只依赖标准库，不读配置、不碰 sidecar，供 modelcards 复用。
"""
from __future__ import annotations

import re
from pathlib import Path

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


def image_size(path: Path):
    try:
        return path.stat().st_size
    except OSError:
        return 0


def quant_of(name: str) -> str:
    """从文件名里猜量化格式，例如 Q4_K_M / Q5_K_S / IQ4_XS / F16。"""
    m = re.search(r"(IQ\d[A-Z_]*|Q\d[_A-Z0-9]*|F16|F32|BF16)", name, re.I)
    return m.group(1).upper() if m else ""
