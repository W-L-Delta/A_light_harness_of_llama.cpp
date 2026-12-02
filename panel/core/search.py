"""搜索结果融合：引擎池与熔断、结果清洗打分、摘要抓取、web_search()。

依赖方向：search → net → webconf，search → htmltext。
本模块内部用裸名互调；跨模块一律 net.xxx / htmltext.xxx，
这样打补丁打在归属模块上才真正生效。
"""
from __future__ import annotations

import concurrent.futures
import html as html_mod
import re
import time
import urllib.parse

from core import htmltext, net, providers
from core.webconf import WEB
def _clean_snippet(text: str) -> str:
    text = html_mod.unescape(text or "")
    text = re.sub(r"<[^>]+>", "", text)
    text = text.replace("\u2002", " ").replace("\u2003", " ")
    return re.sub(r"\s+", " ", text).strip()


_SEARCH_CACHE: dict[str, tuple[float, str]] = {}


def clear_search_cache() -> None:
    _SEARCH_CACHE.clear()
SEARCH_CACHE_TTL = 600          # 同一查询 10 分钟内复用，减少被限流
RELEVANCE_FLOOR = 0.34          # 低于此值认为结果不可信


def _query_tokens(query: str) -> set[str]:
    tokens = {w.lower() for w in re.findall(r"[a-z0-9_.+#-]{2,}", query.lower())}
    # 中文按标点/空格切成词块，只在块内做 bigram，避免生成跨词伪 token
    for run in re.findall(r"[\u4e00-\u9fff]+", query):
        if len(run) == 1:
            tokens.add(run)
            continue
        for i in range(len(run) - 1):
            tokens.add(run[i:i + 2])
    return tokens


def _row_score(query: str, row: tuple[str, str, str]) -> float:
    tokens = _query_tokens(query)
    if not tokens:
        return 1.0
    blob = " ".join(row).lower()
    return sum(1 for t in tokens if t in blob) / len(tokens)


def _filter_rows(query: str, rows: list[tuple[str, str, str]]) -> list[tuple[str, str, str]]:
    """丢掉与该行内容无关的条目，同一域名最多留 2 条。"""
    scored = [(_row_score(query, r), i, r) for i, r in enumerate(rows)]
    keep = [x for x in scored if x[0] >= 0.20]
    if not keep:
        # 一条都不达标时保留得分最高的几条，让上层按 _relevance 决定要不要用，
        # 而不是直接丢掉（同义改写常被判低分但其实是正确答案）
        keep = sorted(scored, key=lambda x: -x[0])[:3]
        if keep and keep[0][0] <= 0:
            return []
    keep.sort(key=lambda x: (-x[0], x[1]))
    seen: dict[str, int] = {}
    out = []
    for _score, _i, r in keep:
        try:
            host = urllib.parse.urlsplit(r[1]).netloc.split(":")[0]
        except Exception:  # noqa: BLE001
            host = ""
        if seen.get(host, 0) >= 2:
            continue
        seen[host] = seen.get(host, 0) + 1
        out.append(r)
    return out


def _relevance(query: str, rows: list[tuple[str, str, str]]) -> float:
    tokens = _query_tokens(query)
    if not tokens or not rows:
        return 0.0
    blob = " ".join(f"{t} {u} {s}" for t, u, s in rows).lower()
    hit = sum(1 for t in tokens if t in blob)
    return hit / len(tokens)


def _parse_rss(body: str, n: int) -> list[tuple[str, str, str]]:
    rows = []
    for it in re.findall(r"<item>(.*?)</item>", body, re.S):
        t = re.search(r"<title>(.*?)</title>", it, re.S)
        l = re.search(r"<link>(.*?)</link>", it, re.S)
        d = re.search(r"<description>(.*?)</description>", it, re.S)
        title = _clean_snippet(t.group(1)) if t else ""
        link = (l.group(1) if l else "").strip()
        desc = _clean_snippet(d.group(1)) if d else ""
        if title and link.startswith("http"):
            rows.append((title, link, desc))
        if len(rows) >= n:
            break
    return rows


def _parse_html(body: str, n: int) -> list[tuple[str, str, str]]:
    rows = []
    for b in re.findall(r'<li class="b_algo".*?</li>', body, re.S):
        h2 = re.search(r"<h2[^>]*>(.*?)</h2>", b, re.S)
        if not h2:
            continue
        a = re.search(r'<a[^>]+href="([^"]+)"', h2.group(1), re.S)
        title = _clean_snippet(h2.group(1))
        link = a.group(1) if a else ""
        p = re.search(r"<p[^>]*>(.*?)</p>", b, re.S)
        desc = _clean_snippet(p.group(1)) if p else ""
        if title and link.startswith("http"):
            rows.append((title, link, desc))
        if len(rows) >= n:
            break
    return rows


CN_STOP = ("请问", "帮我", "查一下", "搜一下", "搜索", "一下", "怎么样", "怎么办",
           "为什么", "什么", "如何", "是否", "最新", "相关", "消息", "新闻")


YEAR_RE = re.compile(r"(?:19|20)\d{2}\s*年?|\d{2,4}\s*年")


def _variants(q: str) -> list[str]:
    """把长查询拆成更容易命中的短关键词组合。"""
    out: list[str] = []

    # 1) 去年份（含「2026年」这种紧跟中文的写法）
    v = YEAR_RE.sub(" ", q)
    v = re.sub(r"\s+", " ", v).strip(" ，,。.!?、")
    if v and v != q:
        out.append(v)

    # 2) 去掉疑问词/口语词
    v2 = v or q
    for w in CN_STOP:
        v2 = v2.replace(w, " ")
    v2 = re.sub(r"\s+", " ", v2).strip()
    if v2 and v2 not in out:
        out.append(v2)

    # 3) 长中文串：取「头 3 字 + 尾 3 字」，例如 黄仁勋离职英伟达 -> 黄仁勋 英伟达
    src = v2 or q
    made = []
    for run in re.findall(r"[\u4e00-\u9fff]{5,}", src):
        made.append(run[:3] + " " + run[-3:])
    if made:
        v3 = src
        for run in re.findall(r"[\u4e00-\u9fff]{5,}", src):
            v3 = v3.replace(run, run[:3] + " " + run[-3:])
        v3 = re.sub(r"\s+", " ", v3).strip()
        if v3 and v3 not in out:
            out.append(v3)
    parts = src.split()
    if len(parts) > 3:
        v3 = " ".join(parts[:3])
        if v3 not in out:
            out.append(v3)
    if len(parts) > 2:
        v4 = " ".join(parts[:2])
        if v4 not in out:
            out.append(v4)

    return [x for x in out if x and x != q][:4]


def _parse_360(body: str, n: int) -> list[tuple[str, str, str]]:
    rows = []
    for b in re.findall(r'<li class="res-list.*?</li>', body, re.S):
        t = re.search(r"<h3[^>]*>(.*?)</h3>", b, re.S)
        u = re.search(r'data-mdurl="([^"]+)"', b)
        if not (t and u):
            continue
        title = _clean_snippet(t.group(1))
        link = u.group(1).strip()
        d = re.search(r'class="res-desc"[^>]*>(.*?)</(?:p|div|span)>', b, re.S)
        desc = _clean_snippet(d.group(1)) if d else ""
        if title and link.startswith("http"):
            rows.append((title, link, desc))
        if len(rows) >= n:
            break
    return rows


def _rrf_merge(rankings: list[list[tuple[str, str, str]]], k: int = 60) -> list[tuple[str, str, str]]:
    """Reciprocal Rank Fusion：score = Σ 1/(k + 排名)。

    多个引擎的排序各自有效但不可比，RRF 只用「名次」就能稳定融合，
    比直接拼接或按各自分数相加更鲁棒。
    """
    scores: dict[str, float] = {}
    keep: dict[str, tuple[str, str, str]] = {}
    for rows in rankings:
        for rank, row in enumerate(rows, 1):
            key = row[1].split("#")[0]
            keep.setdefault(key, row)
            scores[key] = scores.get(key, 0.0) + 1.0 / (k + rank)
    order = sorted(scores, key=lambda u: scores[u], reverse=True)
    return [keep[u] for u in order]


def _fetch_360_pool(query: str, pages: int) -> tuple[list[tuple[str, str, str]], str]:
    q = urllib.parse.quote(query)
    seen: set[str] = set()
    pool: list[tuple[str, str, str]] = []
    final = ""
    errors: list[str] = []
    got = False
    for idx in range(max(1, int(pages))):
        url = f"https://www.so.com/s?q={q}&pn={idx + 1}"
        try:
            final_url, _ctype, body = net._http_get(url)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{type(exc).__name__}: {exc}"[:160])
            continue
        got = True
        if not final:
            final = final_url
        for row in _parse_360(body, 10):
            key = row[1].split("#")[0].split("?")[0]
            if key in seen:
                continue
            seen.add(key)
            pool.append(row)
    if not got and not pool:
        # 全部分页都请求失败：必须抛出原因，调用方才能区分「网络故障」和「没有结果」
        detail = "；".join(errors[-2:]) or "无响应"
        raise RuntimeError(f"360 请求失败：{detail}")
    return pool, final


_ENGINE_STATE: dict = {}   # 引擎健康度：fails / until(冷却到什么时候) / ok


def engine_pool() -> list[str]:
    """主引擎 + 兜底，去重后组成引擎池。"""
    main = str(WEB.get("engine") or "bing").strip().lower()
    fb = str(WEB.get("fallback") or "").strip().lower()
    pool = [main] if main else []
    if fb and fb not in ("none", "off", "") and fb not in pool:
        pool.append(fb)
    return pool


PROVIDER_LABELS = {
    "bing": "Bing",
    "360": "360",
    **providers.LABELS,
}


def engine_label_of(name: str) -> str:
    """引擎 / provider 的展示名。"""
    key = str(name or "").strip().lower()
    return PROVIDER_LABELS.get(key, str(name or "未知"))


def provider_chain(query: str = "") -> list[str]:
    """按优先级排出一条搜索链：

    自建 SearXNG → 自定义 JSON API → 垂类定向（百科/GitHub/arXiv/HN）→ 网页引擎主/兜底。
    用户没配前两级时，行为与旧版完全一致（只有 bing / 360）。
    """
    chain: list[str] = []
    chain += providers.configured()
    chain += providers.vertical_hits(query or "")
    chain += engine_pool()
    seen: set[str] = set()
    out: list[str] = []
    for name in chain:
        if name and name not in seen:
            seen.add(name)
            out.append(name)
    return out


def engine_ready(name: str) -> bool:
    st = _ENGINE_STATE.get(name) or {}
    return float(st.get("until", 0)) <= time.time()


def engine_note(name: str, ok: bool, error: str = "") -> None:
    """记录一次成败；连续失败达到阈值就冷却一段时间（熔断）。

    error：这次失败的简短原因（给控制台看，比如「SearXNG 403：settings.yml 未开 json」）。
    成功时清掉，避免界面一直挂着旧错误。
    """
    st = _ENGINE_STATE.setdefault(name, {"fails": 0, "until": 0.0, "ok": 0})
    st["lastAt"] = time.time()
    if ok:
        st["fails"] = 0
        st["until"] = 0.0          # 恢复正常就解除熔断
        st["ok"] = int(st.get("ok", 0)) + 1
        st.pop("lastError", None)
        return
    st["lastError"] = str(error or "")[:160]
    st["fails"] = int(st.get("fails", 0)) + 1
    limit = max(1, int(WEB.get("engine_fail_limit", 2)))
    if st["fails"] >= limit:
        st["until"] = time.time() + float(WEB.get("engine_cooldown", 300))
        st["fails"] = 0


def engine_status() -> dict:
    """引擎健康度：成功数 / 连续失败 / 是否熔断 / 最后一次失败的原因。

    SearXNG 即使**没配置**也会带一条 ``configured: False`` 的记录，
    否则控制台上「搜不到」和「根本没配」看起来一样。
    """
    now = time.time()
    out = {}
    chain = set(provider_chain(""))
    # 也要带上「有过健康记录但当前查询链里没有」的引擎（wiki/arxiv/hn 只在命中意图时才进链），
    # 否则它们的失败原因在界面上永远看不到。
    for name in sorted(chain | set(_ENGINE_STATE) | {"searxng"}):
        st = _ENGINE_STATE.get(name) or {}
        left = float(st.get("until", 0)) - now
        entry = {"ok": int(st.get("ok", 0)), "fails": int(st.get("fails", 0)),
                 "cooling": left > 0, "left": int(left) if left > 0 else 0,
                 # searxng 需要用户填地址，其它引擎是内置的
                 "configured": (name != "searxng") or (name in chain)}
        if st.get("lastError"):
            entry["lastError"] = st["lastError"]
        out[name] = entry
    return out


def _fetch_pool(query: str, pages: int, engine: str | None = None,
                note: bool = True, with_engine: bool = False):
    """按引擎翻多页抓候选（每页 10 条），按 URL 去重。

    默认返回 ``(rows, final_url)``；``with_engine=True`` 时多返回一个真实引擎名
    （调用方需要显示来源时用，别再拿 final_url 当引擎名）。
    """
    def _ret(rows, final, name):
        if with_engine:
            return rows, final, name
        return rows, final

    def _one(eng: str) -> tuple[list[tuple[str, str, str]], str]:
        if eng == "360":
            return _fetch_360_pool(query, pages)
        if eng in providers.PROVIDERS:
            # provider 只返回结果行、没有可展示的落地页；引擎名由上层补
            return providers.fetch(eng, query, max(10, int(pages) * 10)), ""
        q = urllib.parse.quote(query)
        seen: set[str] = set()
        rows: list[tuple[str, str, str]] = []
        final = ""
        got = False
        last_error = ""
        for idx in range(max(1, int(pages))):
            url = f"https://cn.bing.com/search?format=rss&q={q}&first={1 + idx * 10}"
            try:
                final_url, _ctype, body = net._http_get(url)
            except Exception as exc:  # noqa: BLE001
                # 以前这里引用的是 web_search.scan() 里的局部 last_error，直接 NameError
                last_error = f"{type(exc).__name__}: {exc}"[:160]
                continue
            got = True
            if not final:
                final = final_url
            for row in _parse_rss(body, 10):
                key = row[1].split("#")[0]
                if key in seen:
                    continue
                seen.add(key)
                rows.append(row)
        if not got and not rows:
            raise RuntimeError(f"{eng} 请求失败：{last_error or '无响应'}")
        return rows, final

    if engine:
        # 显式指定引擎：按池里的一员看待，同样记健康
        name = str(engine).lower()
        try:
            rows, final = _one(name)
        except Exception as exc:  # noqa: BLE001
            if note:
                engine_note(name, False, str(exc))
            raise
        if note:
            engine_note(name, bool(rows))
        return _ret(rows, final, name)

    names = engine_pool() or ["bing"]
    last_exc = None
    for name in names:
        if not engine_ready(name):
            continue                      # 熔断中，直接跳过
        try:
            rows, final = _one(name)
        except Exception as exc:  # noqa: BLE001
            if note:
                engine_note(name, False, str(exc))
            last_exc = exc
            continue
        if rows:
            if note:
                engine_note(name, True)
            return _ret(rows, final, name)
        if note:
            engine_note(name, False, "有响应但没有结果")   # 有响应但没结果，也算不健康
    if last_exc is not None:
        raise last_exc
    return _ret([], "", "")


def _fetch_rows(query: str, n: int) -> tuple[list[tuple[str, str, str]], str]:
    """先试 RSS，再试 HTML；两个市场各一次。返回 (rows, 最终 URL)。"""
    q = urllib.parse.quote(query)
    attempts = [
        ("https://cn.bing.com/search?format=rss&q=" + q, "rss"),
        ("https://www.bing.com/search?format=rss&q=" + q, "rss"),
        ("https://cn.bing.com/search?q=" + q + "&count=" + str(n + 3), "html"),
    ]
    best: tuple[list[tuple[str, str, str]], str] = ([], "")
    for url, kind in attempts:
        try:
            final, _ctype, body = net._http_get(url)
        except Exception:  # noqa: BLE001
            continue
        rows = _parse_rss(body, n) if kind == "rss" else _parse_html(body, n)
        if rows and (not best[0] or len(rows) > len(best[0])):
            best = (rows, final)
        if rows and _relevance(query, rows) >= RELEVANCE_FLOOR:
            return rows, final
    return best


def _excerpt(url: str, limit: int) -> str:
    """抓一页正文并截断，失败返回空串。"""
    try:
        final, ctype, body = net._http_get(url)
    except Exception as exc:  # noqa: BLE001
        return f"（抓取失败：{type(exc).__name__}）"
    is_html = "html" in (ctype or "").lower() or "<html" in body[:2000].lower()
    text = htmltext.extract_main_text(body) if is_html else body
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if len(text) > limit:
        text = text[:limit] + "…"
    return text


def _pick_excerpts(picked, want: int, limit: int) -> list[str]:
    """正文摘录：优先不同域名，避免全是同一篇文章的转载。"""
    out: list[str] = []
    used: dict[str, int] = {}
    for title, link, _desc in picked:
        if len(out) >= want:
            break
        try:
            host = urllib.parse.urlsplit(link).netloc.split(":")[0].lower()
        except Exception:  # noqa: BLE001
            host = ""
        if used.get(host, 0) >= 1:      # 同一域名只抓一篇
            continue
        body = _excerpt(link, limit)
        if not body or body.startswith("（抓取失败"):
            continue
        used[host] = used.get(host, 0) + 1
        out.append(f"— {title}\n  {link}\n{body}")
    return out


def web_search(query: str, count: int = 5) -> str:
    q = (query or "").strip()
    if not q:
        raise ValueError("搜索词为空")
    n = max(1, min(int(count or 5), int(WEB.get("max_results", 5))))
    pages = max(1, int(WEB.get("scan_pages", 3)))

    # 缓存 key 必须包含影响结果的参数，否则改 count / 引擎池后会命中旧结果
    cache_key = "|".join([
        q, str(n), str(pages), ",".join(provider_chain(q)),
        "1" if WEB.get("jina", True) else "0",
        "1" if WEB.get("site_api", True) else "0",
        str(WEB.get("searxng") or ""), str(WEB.get("custom_api") or ""),
    ])
    cached = _SEARCH_CACHE.get(cache_key)
    if cached and time.time() - cached[0] < SEARCH_CACHE_TTL:
        return cached[1]
    # 顺手清理过期条目与超量条目，避免长跑进程内存只涨不降
    if len(_SEARCH_CACHE) > 64:
        now = time.time()
        for k in [k for k, v in list(_SEARCH_CACHE.items()) if now - v[0] > SEARCH_CACHE_TTL]:
            _SEARCH_CACHE.pop(k, None)
        while len(_SEARCH_CACHE) > 64:
            _SEARCH_CACHE.pop(next(iter(_SEARCH_CACHE)))

    engines = provider_chain(q) or ["bing"]
    cooled = [e for e in engines if not engine_ready(e)]
    engines = [e for e in engines if engine_ready(e)]
    if not engines:                     # 全都在熔断：这次照旧试一遍
        engines = provider_chain(q) or ["bing"]
        cooled = []

    budget = float(WEB.get("search_budget", 90) or 90)
    deadline = time.time() + budget

    def scan(engine: str) -> dict:
        """单个引擎：主查询 + 若干关键词变体，返回该引擎最好的一批结果。"""
        best = {"rows": [], "final": "", "score": 0.0, "query": q, "pool": 0}
        tried: list[str] = []
        last_error = ""
        responded = False          # 该引擎是否至少成功完成过一次请求
        for k, alt in enumerate([q] + _variants(q)):
            if best["score"] >= RELEVANCE_FLOOR:
                break
            if time.time() > deadline:
                break
            if k:
                time.sleep(0.4)
            tried.append(alt)
            try:
                pool_rows, final = _fetch_pool(alt, pages if not k else max(1, pages - 1),
                                               engine, note=False)
            except Exception as exc:  # noqa: BLE001
                if not last_error:
                    last_error = f"{engine}: {type(exc).__name__}: {exc}"[:160]
                continue
            responded = True
            kept = _filter_rows(alt, pool_rows)
            sc = _relevance(alt, kept) if kept else 0.0
            if kept and sc > best["score"]:
                best = {"rows": kept, "final": final, "score": sc, "query": alt, "pool": len(pool_rows)}
        return {"engine": engine, **best, "tried": tried,
                "error": last_error, "responded": responded}

    # 引擎并行：谁慢都不拖累其它引擎
    results: list[dict] = []
    if len(engines) == 1:
        results = [scan(engines[0])]
    else:
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(4, len(engines))) as pool:
            for item in pool.map(scan, engines):
                results.append(item)

    for item in results:
        engine_note(item["engine"], bool(item["rows"]))
    tried_queries: list[str] = [tq for item in results for tq in item["tried"]]

    # RRF 融合：score = Σ 1/(k + 排名)，k 取 60（业界常用）
    rankings = [item["rows"] for item in results if item["rows"]]
    fused = _rrf_merge(rankings) if rankings else []
    fused_score = _relevance(q, fused) if fused else 0.0

    best = {"rows": [], "final": "", "score": 0.0, "engine": "", "query": q, "pool": 0}
    if fused and fused_score >= RELEVANCE_FLOOR:
        # 用融合结果；引擎归属取贡献最大的那个
        top_url = fused[0][1].split("#")[0]
        owner = ""
        for item in results:
            if any(r[1].split("#")[0] == top_url for r in item["rows"][:(n * 2)]):
                owner = item["engine"]
                break
        best = {"rows": fused, "final": (results[0]["final"] if results else ""),
                "score": fused_score, "engine": owner or (results[0]["engine"] if results else ""),
                "query": q, "pool": sum(item["pool"] for item in results)}
    else:
        # 融合后仍不够相关：退回「单引擎最好成绩」，保持旧行为
        for item in sorted(results, key=lambda x: x["score"], reverse=True):
            if item["rows"]:
                best = {"rows": item["rows"], "final": item["final"], "score": item["score"],
                        "engine": item["engine"], "query": item["query"], "pool": item["pool"]}
                break

    if not best["rows"] or best["score"] < RELEVANCE_FLOOR:
        tried = "、".join(dict.fromkeys(tried_queries))
        errs = [e for e in (item.get("error") for item in results) if e]
        responded = any(item.get("responded") for item in results)
        if results and not responded and errs:
            # 所有引擎都失败：这是网络/反爬故障，不能告诉模型"网上没有"
            raise ValueError("搜索引擎全部失败（网络或反爬故障，不是「网上没有」）："
                             + "；".join(str(e)[:100] for e in errs[:2]))
        text = (f"搜索：{q}\n"
                f"（已尝试「{tried}」，引擎有响应但没有足够相关的内容；结果已丢弃。"
                f"建议换「主体 事件」两个词再试，或直接说明无法核实）")
        _SEARCH_CACHE[cache_key] = (time.time(), text)
        return text

    picked = best["rows"][:n]
    label = engine_label_of(best["engine"])
    lines = []
    if best["query"] != q:
        lines.append(f"（原查询「{q}」相关性不足，已自动改用「{best['query']}」重试）")
    if best["engine"] != engines[0]:
        lines.append(f"（{engine_label_of(engines[0])} 无可用结果，已自动切到 {label}）")
    if cooled:
        cooled_note = "、".join(engine_label_of(c) for c in cooled)
        lines.append(f"（{cooled_note} 连续失败已临时停用，稍后自动恢复）")
    used = "、".join(dict.fromkeys([engine_label_of(x["engine"]) for x in results if x["rows"]]))
    fused_note = f"{used} 融合" if len([x for x in results if x["rows"]]) > 1 else label
    lines.append(f"搜索：{best['query']}（{fused_note}，候选 {best['pool']} 条，采用 {len(picked)} 条）")
    src = best["final"] or f"（{label} 接口）"
    lines.append(f"来源：{src}")
    lines.append("")
    for i, (title, link, desc) in enumerate(picked, 1):
        lines.append(f"{i}. {title}")
        lines.append(f"   {link}")
        if desc:
            lines.append(f"   {desc[:220]}")

    want = max(0, min(int(WEB.get("fetch_pages", 2)), len(picked)))
    if want:
        excerpts = _pick_excerpts(picked, want, int(WEB.get("fetch_chars", 1600)))
        if excerpts:
            lines.append("")
            lines.append("【正文摘录】")
            lines.extend(excerpts)
            lines.append("")

    text = "\n".join(lines).rstrip()
    _SEARCH_CACHE[cache_key] = (time.time(), text)
    return text
