"""一键推荐的纯计算：KV 字节、显存占用、层卸载、速度/质量估算。

不碰配置、不碰进程、不碰硬件探测——这些留在 ctl.py / ops.py 里，纯函数放这里方便单测。
"""
from __future__ import annotations

import re

KV_BYTES = {"f16": 2.0, "bf16": 2.0, "q8_0": 1.0625, "q5_1": 0.75, "q5_0": 0.6875,
            "q4_1": 0.625, "q4_0": 0.5625, "iq4_nl": 0.5625}
QUANT_BPP = (("q2", 0.36), ("q3", 0.45), ("q4", 0.58), ("q5", 0.72),
             ("q6", 0.85), ("q8", 1.10), ("f16", 2.0), ("bf16", 2.0))


def kv_cache_mb(meta: dict, ctx: int, ctk: str, ctv: str) -> float:
    """KV cache 显存：ctx × KV 层数 × KV 头 × 每头维度 × (K字节 + V字节)。

    两个容易估错的地方（2026-12-05 用 llama.cpp 实测校准）：
    * 每头维度不一定是 embd/heads——Qwen3.5/3.6 的 attention.key_length 是 256，
      而 embd/heads 只有 128；有 key_length/value_length 时优先用它们；
    * 混合注意力模型（如 qwen35moe，full_attention_interval=4）只有每 N 层里的一层
      存 KV，其余是线性/SSM 层。按全层算会把 KV 放大好几倍。
    """
    layers = int(meta.get("layers") or 0)
    heads = int(meta.get("heads") or 0)
    embd = int(meta.get("embd") or 0)
    hkv = int(meta.get("heads_kv") or heads)
    if not (layers and heads and embd):
        # 退回经验公式：0.45 MiB /（1024 ctx × 1 层）
        return (ctx / 1024.0) * max(1, layers or 32) * 0.45
    k_dim = int(meta.get("key_len") or 0) or max(1, round(embd / heads))
    v_dim = int(meta.get("value_len") or 0) or k_dim
    interval = int(meta.get("full_attn_interval") or 0)
    kv_layers = max(1, layers // interval) if interval > 1 else layers
    per_token = hkv * (k_dim * KV_BYTES.get(ctk, 1.0) + v_dim * KV_BYTES.get(ctv, 1.0))
    return ctx * kv_layers * per_token / (1024 * 1024)


def compute_buffer_mb(ctx: int) -> float:
    """计算缓冲（batch/ubatch/graph）：ctx 越大留得越多，经验值。"""
    return 320.0 + (ctx / 1024.0) * 6.0


def gpu_share(ngl: int, layers: int, *, nmoe: int = 0, experts: int = 0) -> float:
    """权重/KV 落在 GPU 上的比例。

    - MoE 把专家放 CPU 时，只剩注意力/输出层按 nmoe 比例缩减
    - 普通模型按上卡层数比例
    """
    if experts and nmoe:
        return max(0.05, 1.0 - 0.9 * (nmoe / max(1, layers)))
    if ngl < layers:
        return max(0.02, ngl / layers)
    return 1.0


def need_mb(weights_mb: float, kv_total_mb: float, ngl: int, layers: int, *,
            nmoe: int = 0, experts: int = 0, buffer_mb: float = 0.0,
            mmproj_mb: float = 0.0) -> float:
    """GPU 侧占用：权重（按上卡比例）+ 对应层 KV + 计算缓冲 + 投影。"""
    share = gpu_share(ngl, layers, nmoe=nmoe, experts=experts)
    return weights_mb * share + kv_total_mb * share + buffer_mb + mmproj_mb


def pick_offload(weights_mb: float, kv_total_mb: float, layers: int, experts: int,
                 avail_mb: float, buffer_mb: float, mmproj_mb: float,
                 allow_offload: bool) -> dict | None:
    """在给定预算下挑卸载方案：MoE 优先专家下 CPU，否则从满层往下降。

    返回 {"ngl": int, "nmoe": int}；装不下返回 None（调用方决定缩 ctx 还是放弃）。
    """
    def fits(ngl: int, nmoe: int) -> bool:
        return need_mb(weights_mb, kv_total_mb, ngl, layers, nmoe=nmoe,
                       experts=experts, buffer_mb=buffer_mb, mmproj_mb=mmproj_mb) <= avail_mb

    # MoE 优先「专家放 CPU」：注意力层全留 GPU 比砍 ngl 快得多
    if experts and allow_offload:
        for nmoe_try in range(1, layers + 1):
            if fits(layers, nmoe_try):
                return {"ngl": layers, "nmoe": nmoe_try}
    for ngl_try in range(layers, -1, -1):
        if fits(ngl_try, 0):
            return {"ngl": ngl_try, "nmoe": 0}
    return None


def estimate_tps(weights_mb: float, gpu_name: str, ngl: int, layers: int,
                 nmoe: int, active_mb: float = 0.0,
                 ram_bw_gbs: float = 0.0) -> tuple[float, str]:
    """按显存/内存带宽粗估 tok/s；返回 (tps, 来源说明)。

    MoE 每个 token 只读「激活权重」，但**没上卡的那部分层（以及 nmoe 下 CPU 的专家）
    要从内存读**——以前只要给了 active_mb 就按全 GPU 带宽算，ngl=7/41、nmoe=0 的
    方案也能算出 170 tok/s（用户实测同一张卡只有 19–21）。现在按上卡份额拆成
    显存/内存两段串行相加。
    """
    bw = 320.0 if "5060" in (gpu_name or "") else 300.0
    if active_mb and active_mb > 0:
        if nmoe:
            # 专家下 CPU：GPU 只剩注意力/输出层，按 gpu_share 的同一口径折
            share = max(0.02, 1.0 - 0.9 * (nmoe / max(1, layers)))
            src = "按激活参数 + 显存/内存带宽粗估（专家下 CPU）"
        else:
            share = min(1.0, (ngl / layers) if layers else 0.0)
            src = "按激活参数 + 显存/内存带宽粗估"
            if share < 0.9:
                src += "（部分层上卡）"
        share = min(1.0, share)
        cpu_gb = active_mb / 1024 * (1.0 - share)
        gpu_gb = active_mb / 1024 * share
        ram = ram_bw_gbs if ram_bw_gbs > 0 else 40.0
        if cpu_gb > 0 and ram_bw_gbs <= 0:
            src += "，内存带宽按默认 40 GB/s"
        sec = cpu_gb / ram + gpu_gb / bw
        # 实测利用率：纯 GPU 约 0.55；有 CPU 段时约 0.5（内存带宽吃不满）
        util = 0.55 if cpu_gb <= 0 else 0.50
        return (round(util / max(1e-6, sec), 1), src)
    # 部分上卡不该一刀切 0.5：按实际上卡比例打折；>=90% 视为全上卡
    share = min(1.0, ngl / layers) if layers else 0.0
    if share >= 0.9:
        share = 1.0
    eff = 0.85 * max(0.15, share)
    tps = round(bw / max(0.1, weights_mb / 1024) * eff, 1)
    src = "按带宽粗估"
    if nmoe:
        tps = round(tps * 0.55, 1)
        src += "（含专家下 CPU）"
    return tps, src


_ACTIVE_RE = re.compile(r"[Aa](\d+(?:\.\d+)?)[Bb](?![a-zA-Z0-9])")


def active_params_b(text: str) -> float:
    """从名字里解析「激活参数量」：Qwen4-35B-A3B → 3.0。

    有些量化版 GGUF 不写 expert_used_count，但社区命名里 A3B 就是激活 3B，
    比「读不到就按全量权重算」靠谱得多。
    """
    m = _ACTIVE_RE.search(str(text or ""))
    return float(m.group(1)) if m else 0.0


def quant_bpp(quant: str) -> float:
    qtext = str(quant or "").lower()
    for pref, v in QUANT_BPP:
        if pref in qtext:
            return v
    return 0.58


def params_b(weights_mb: float, quant: str) -> float:
    """按权重体积与量化 bpp 反推参数量（十亿）。"""
    if not weights_mb:
        return 0.0
    return (weights_mb * 1024 * 1024) / (quant_bpp(quant) * 1e9)


def active_weights_mb(weights_mb: float, experts: int, experts_used: int,
                      label: str, quant: str) -> float:
    """每 token 实际要读的权重（MB）。

    两个来源取大的：`总权重 × 激活专家比例` 与「名字里的 A3B × 量化 bpp」。
    只看比例会漏掉共享专家/注意力那部分——Qwen4 35B-A3B 的 8/256 只折出 ~1.0 GB，
    而 A3B 实际约 3B 参数（~1.7 GB），把速度估高 70%。
    """
    ratio = (weights_mb * experts_used / experts) if (experts and experts_used) else 0.0
    ab = active_params_b(label)
    named = (ab * 1e9 * quant_bpp(quant) / (1024 * 1024)) if ab else 0.0
    return max(ratio, named)


def quality_tier(params_billions: float) -> str:
    if params_billions >= 30:
        return "高"
    if params_billions >= 10:
        return "中高"
    if params_billions >= 4:
        return "中"
    if params_billions > 0:
        return "低"
    return "未知"
