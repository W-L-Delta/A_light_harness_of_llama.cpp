(() => {
  const $ = (id) => document.getElementById(id);
  const CACHE_KEY = "llama-chat-cache-v3";
  const DEF_SETTINGS = { base: "http://127.0.0.1:8080",
                         system: "", temp: 0.7, topp: 0.8, maxtok: 4096, maxtokFor: {}, showSpaces: true, skin: "auto", accent: "", trustSig: "" };

  const uid = () => Math.random().toString(36).slice(2, 10);
  let state = null, modelId = "", busy = false, ctrl = null;
  // 服务地址在运行期算：单实例＝面板报告的 server.base，常驻＝本会话模型所在实例的端口。
  // 以前把 base 存进 settings 并落盘，换个端口/关掉常驻后就成了死地址。
  let panelBase = DEF_SETTINGS.base;
let accentCustom = false;   // 用户是否手选了强调色（否则跟随皮肤）

function currentAccent() {
  const v = getComputedStyle(document.documentElement).getPropertyValue("--accent").trim();
  return /^#[0-9a-f]{6}$/i.test(v) ? v : "#4c8dff";
}

// 把外观设置交给皮肤引擎（它在另一个 script 作用域里）
function syncSkinCfg() {
  const st = state && state.settings ? state.settings : {};
  window.__skinCfg = { skin: st.skin || "auto", accent: st.accent || "" };
  if (typeof window.__skinRefresh === "function") window.__skinRefresh();
}
  let streamingConv = null;   // 正在流式输出的会话 id
  let saveTimer = null, dirty = false;

  // ---------------- 工具 ----------------
  function toast(text) {
    const t = $("toast");
    t.textContent = text; t.classList.add("on");
    clearTimeout(t._h); t._h = setTimeout(() => t.classList.remove("on"), 2200);
  }
  function esc(s) {
    return String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
  }
  // ---- 数学公式：$...$ 行内，$$...$$ 块级 ----
  const MATH_ENTITIES = { "&lt;": "<", "&gt;": ">", "&amp;": "&", "&quot;": '"', "&#39;": "'" };
  function unescMath(t) {
    return t.replace(/&lt;|&gt;|&amp;|&quot;|&#39;/g, (m) => MATH_ENTITIES[m]);
  }
  function renderMath(tex, display) {
    if (!window.katex) return null;
    try {
      return window.katex.renderToString(unescMath(tex), {
        displayMode: !!display, throwOnError: false, strict: false,
      });
    } catch (e) { return null; }
  }
  function stashMath(h, stash) {
    // 块级优先，避免 $$..$$ 被行内规则先吃掉
    h = h.replace(/\$\$([\s\S]+?)\$\$/g, (all, tex) => {
      const html = renderMath(tex, true);
      return html ? stash(html) : all;
    });
    // 行内：开头 $ 后不是数字/空白，结尾 $ 前不是空白，结尾后不跟数字（避开 $5 这种金额）
    // 行内：$ 后不能是空白、$ 前不能是空白；结尾后不跟数字（避开 $5 这种金额）。
    // 注意：不能要求开头不是数字，否则 "$1 + x + \frac{...}$" 这种公式会被漏掉，
    // 所以改成在回调里排除「纯金额」的情况。
    h = h.replace(/(^|[^\\$])\$(?![\s])([^$\n]+?)(?<!\s)\$(?!\d)/g,
      (all, pre, tex) => {
        if (/^\d[\d.,]*\s*$/.test(tex)) return all;   // $5 / $1,200 当金额，不渲染
        if (/^[A-Za-z_][A-Za-z0-9_]*:?$/.test(tex)) return all;   // $PATH: 这类环境变量
        const html = renderMath(tex, false);
        return html ? pre + stash(html) : all;
      });
    return h;
  }

  // 思考过程块的 HTML（Markdown + 公式）
  function buildThink(text) {
    return '<details class="think"><summary>思考过程（' + text.length + ' 字）</summary><div class="body">'
      + md(text) + '</div></details>';
  }

  // 模型经常直接输出裸 LaTeX（没有 $ 包裹），这里按"片段像不像公式"自动补 $
  // 规则收紧：只认白名单宏，且排除路径 / URL / $VAR / snake_case，避免把
  // C:\Users\a_b\model.gguf、q4_K_M、export PATH=$PATH:$HOME/bin 当成公式
  const LATEX_CMD = /\\\\?(frac|sum|int|iint|oint|sqrt|cdot|cdots|ldots|infty|alpha|beta|gamma|delta|theta|lambda|mu|pi|sigma|omega|phi|partial|nabla|times|div|leq|geq|neq|approx|equiv|rightarrow|leftarrow|Rightarrow|left|right|begin|end|lim|log|ln|sin|cos|tan|exp|quad|qquad|mathbb|mathbf|mathrm|text|overline|underline|hat|vec|prod|binom)\b/;

  function looksLikePath(seg) {
    if (/^[A-Za-z]:[\\/]/.test(seg)) return true;              // C:\ 或 C:/
    if (/[\\/][A-Za-z0-9_.-]+[\\/]/.test(seg)) return true;    // a\b\c 或 /a/b
    if (/\\\\[A-Za-z]+\\\\/.test(seg)) return true;            // \Users\
    if (/^(https?|ftp|file):/i.test(seg)) return true;
    if (/\$[A-Za-z_{]/.test(seg)) return true;                 // $HOME / ${x}
    if (/=[A-Za-z]:[\\/]/.test(seg)) return true;              // PATH=C:\...
    return false;
  }

  function autoWrapBareMath(h, stash) {
    if (!window.katex) return h;
    const CJK = /[\u3400-\u9fff\u3000-\u303f\uff01-\uff60]/;
    const tryWrap = (seg) => {
      if (!seg || seg.indexOf("\u0000") >= 0) return seg;
      if (/\*\*|__|\]\s*\(|<|&|`/.test(seg)) return seg;
      if (looksLikePath(seg)) return seg;
      const cmd = LATEX_CMD.test(seg);
      const snake = /[A-Za-z0-9]_[A-Za-z0-9]/.test(seg);       // q4_K_M / n_ctx
      const caret = /\^/.test(seg) && !snake && seg.length <= 24;
      if (!cmd && !caret) return seg;
      const html = renderMath(seg, false);
      return html ? stash(html) : seg;
    };
    return h.split("\n").map((line) => {
      if (!line.trim() || line.indexOf("\u0000") >= 0) return line;
      // 整行都是公式：没有中文、不像路径、含强力命令或等号
      const strong = /\\\\(frac|sum|int|sqrt|lim|begin)\b/.test(line);
      if (!CJK.test(line) && !looksLikePath(line) && (strong || (LATEX_CMD.test(line) && /=/.test(line)))) {
        const html = renderMath(line.trim(), true);
        if (html) return stash(html);
      }
      const parts = line.split(/([\u3400-\u9fff\u3000-\u303f\uff01-\uff60]+)/);
      return parts.map((seg, idx) => (idx % 2 === 1 ? seg : tryWrap(seg))).join("");
    }).join("\n");
  }

  function md(s, opts) {
    // 统一换行：CRLF 和单独的 CR 都归一成 LF，
    // 否则块级正则（如标题的 (.*)$）不命中，而段落循环又不消费该行 → 死循环
    let h = esc(String(s || "").replace(/\r\n?/g, "\n"));
    const store = [];
    const stash = (html) => { store.push(html); return "\u0000" + (store.length - 1) + "\u0000"; };

    // 代码块（先抽出来，避免里面的 ** 被当成粗体）
    h = h.replace(/```(\w*)\n([\s\S]*?)```/g, (_, l, code) => {
      let body = code.replace(/\n$/, "").split("\t").join("    ");
      const showSp = !(state && state.settings && state.settings.showSpaces === false);
      if (showSp && body.length < 20000) body = body.replace(/ /g, '<span class="sp"> </span>');
      return stash("<pre><code>" + body + "</code></pre>");
    });
    // 行内代码
    h = h.replace(/`([^`\n]+)`/g, (_, c) => stash("<code>" + c + "</code>"));
    // 数学公式（代码块与行内代码已抽走，所以 $HOME / $1 不会被误伤）
    if (!(opts && opts.noMath)) {
      h = stashMath(h, stash);
      h = autoWrapBareMath(h, stash);   // 兜底：模型输出的裸 LaTeX
    }

    const inline = (t) => t
      .replace(/\*\*([^*\n]+)\*\*/g, "<strong>$1</strong>")
      .replace(/__([^_\n]+)__/g, "<strong>$1</strong>")
      .replace(/~~([^~\n]+)~~/g, "<del>$1</del>")
      .replace(/(^|[^\w*])\*([^*\n]+)\*/g, "$1<em>$2</em>");

    const isBlock = (l) => /^\s*(#{1,6}\s|>|&gt;|[-*+]\s|\d+\.\s)/.test(l) || /^\s*(---+|\*\*\*+|___+)\s*$/.test(l);
    const lines = h.split("\n");
    const isTableStart = (k) => {
      const head = lines[k] || "";
      const sep = lines[k + 1] || "";
      return /^\s*\|.*\|\s*$/.test(head)
        && /^\s*\|?[\s:\-|]+\|?\s*$/.test(sep)
        && sep.indexOf("-") >= 0;
    };
    const out = [];
    let i = 0;
    while (i < lines.length) {
      const line = lines[i];
      if (!line.trim()) { i++; continue; }
      if (/^\u0000\d+\u0000$/.test(line.trim())) { out.push(line.trim()); i++; continue; }
      if (/^\s*(---+|\*\*\*+|___+)\s*$/.test(line)) { out.push("<hr>"); i++; continue; }
      let m = line.match(/^\s*(#{1,6})\s+(.*)$/);
      if (m) {
        const lv = Math.min(6, m[1].length);
        out.push("<h" + lv + ">" + inline(m[2]) + "</h" + lv + ">");
        i++; continue;
      }
      if (/^\s*(&gt;|>)\s?/.test(line)) {
        const buf = [];
        while (i < lines.length && /^\s*(&gt;|>)\s?/.test(lines[i])) {
          buf.push(lines[i].replace(/^\s*(&gt;|>)\s?/, "")); i++;
        }
        out.push("<blockquote>" + inline(buf.join("<br>")) + "</blockquote>");
        continue;
      }
      if (/^\s*[-*+]\s+/.test(line)) {
        const items = [];
        while (i < lines.length && /^\s*[-*+]\s+/.test(lines[i])) {
          items.push(inline(lines[i].replace(/^\s*[-*+]\s+/, ""))); i++;
        }
        out.push("<ul>" + items.map((x) => "<li>" + x + "</li>").join("") + "</ul>");
        continue;
      }
      if (/^\s*\d+\.\s+/.test(line)) {
        const items = [];
        while (i < lines.length && /^\s*\d+\.\s+/.test(lines[i])) {
          items.push(inline(lines[i].replace(/^\s*\d+\.\s+/, ""))); i++;
        }
        out.push("<ol>" + items.map((x) => "<li>" + x + "</li>").join("") + "</ol>");
        continue;
      }
      // 表格：| a | b | 且下一行是 |---|---|
      if (isTableStart(i)) {
        const splitRow = (row) => row.trim().replace(/^\|/, "").replace(/\|$/, "")
          .split("|").map((c) => inline(c.trim()));
        const head = splitRow(line);
        i += 2;
        const body = [];
        while (i < lines.length && /^\s*\|.*\|\s*$/.test(lines[i])) {
          body.push(splitRow(lines[i])); i++;
        }
        out.push("<table><thead><tr>" + head.map((c) => "<th>" + c + "</th>").join("") + "</tr></thead><tbody>"
          + body.map((r) => "<tr>" + r.map((c) => "<td>" + c + "</td>").join("") + "</tr>").join("")
          + "</tbody></table>");
        continue;
      }
      const buf = [];
      while (i < lines.length && lines[i].trim() && !isBlock(lines[i])
             && !isTableStart(i)
             && !/^\u0000\d+\u0000$/.test(lines[i].trim())) {
        buf.push(lines[i]); i++;
      }
      if (!buf.length) {
        // 保险：任何分支谓词与 isBlock 不一致时，至少消费一行，绝不空转
        out.push("<p>" + inline(line) + "</p>");
        i++;
        continue;
      }
      out.push("<p>" + inline(buf.join("<br>")) + "</p>");
    }
    let html = out.join("");
    html = html.replace(/\u0000(\d+)\u0000/g, (_, n) => store[+n]);
    return html;
  }

  async function apiGet(url) {
    const r = await fetch(url, { cache: "no-store" });
    if (!r.ok) {
      let msg = "HTTP " + r.status;
      try { const j = await r.json(); if (j.error) msg = j.error; } catch (e) {}
      throw new Error(msg);
    }
    return r.json();
  }

  // ---------------- 弹窗 ----------------
  function dialog({ title, body, ok = "确定", cancel = "取消", danger = false, onOpen }) {
    return new Promise((resolve) => {
      const mask = document.createElement("div");
      mask.className = "dlg-mask";
      mask.innerHTML = `<div class="dlg"><div class="dlg-h">${esc(title)}</div>
        <div class="dlg-b">${body}</div>
        <div class="dlg-f">
          <button class="ghost" data-no="1">${esc(cancel)}</button>
          <button class="${danger ? "danger" : "primary"}" data-yes="1">${esc(ok)}</button>
        </div></div>`;
      document.body.appendChild(mask);
      const box = mask.querySelector(".dlg");
      let done = false;
      const close = (v) => { if (done) return; done = true; mask.remove(); document.removeEventListener("keydown", onKey); resolve(v); };
      const onKey = (e) => { if (e.key === "Escape") close(null); };
      document.addEventListener("keydown", onKey);
      mask.addEventListener("mousedown", (e) => { if (e.target === mask) close(null); });
      box.querySelector("[data-no]").onclick = () => close(null);
      const yes = box.querySelector("[data-yes]");
      yes.onclick = () => close(box);
      if (onOpen) onOpen(box, close);
      const first = box.querySelector("input,textarea");
      if (first) setTimeout(() => { first.focus(); first.select && first.select(); }, 30);
    });
  }
  function fieldHTML(f) {
    return `<div class="fld"><label>${esc(f.label)}</label>
      <div class="rowline"><input id="${f.id}" value="${esc(f.value || "")}" placeholder="${esc(f.placeholder || "")}">
      ${f.button ? `<button data-act="${f.button.act}">${esc(f.button.text)}</button>` : ""}</div>
      ${f.hint ? `<div class="hintx">${esc(f.hint)}</div>` : ""}</div>`;
  }
  async function confirmDlg(title, text, danger = true) {
    const box = await dialog({ title, body: `<div class="dlg-tip">${esc(text)}</div>`,
                               ok: danger ? "删除" : "确定", danger });
    return !!box;
  }

  // ---------------- 文件夹选择 ----------------
  async function pickFolder(start) {
    let cur = start || "";
    let chosen = null;
    const box = await dialog({
      title: "选择工作区文件夹",
      body: `<div class="pick-path"><input id="pkPath" value="${esc(start || "")}" placeholder="留空可浏览磁盘">
               <button id="pkGo">转到</button></div>
             <div class="pick-list" id="pkList"><div class="pick-empty">正在读取…</div></div>
             <div class="hintx">只读浏览，不会修改目录内容。双击进入子目录。</div>`,
      ok: "选择此文件夹",
      onOpen(b, close) {
        const list = b.querySelector("#pkList");
        const input = b.querySelector("#pkPath");
        const bind = (el, fn) => { el.onclick = fn; el.ondblclick = fn; };

        async function show(p) {
          list.innerHTML = '<div class="pick-empty">读取中…</div>';
          try {
            const j = await apiGet("/api/fs?path=" + encodeURIComponent(p || ""));
            cur = j.path || "";
            chosen = cur;
            input.value = cur;
            const rows = [];
            if (!p) {
              (j.roots || []).forEach((r) => rows.push({ label: r, go: r }));
            } else {
              if (j.parent) rows.push({ label: "..", go: j.parent });
              // 分隔符跟随当前路径：POSIX 用 /，Windows 用 \
              const sep = cur.startsWith("/") ? "/" : "\\";
              (j.entries || []).filter((e) => e.dir).forEach((e) => {
                const base = cur.replace(/[\\/]+$/, "");
                rows.push({ label: e.name + sep, go: base + sep + e.name });
              });
            }
            if (!rows.length) { list.innerHTML = '<div class="pick-empty">（没有子文件夹）</div>'; return; }
            list.innerHTML = "";
            rows.forEach((r) => {
              const it = document.createElement("div");
              it.className = "pick-item";
              it.innerHTML = '<span class="ico">▸</span><span></span>';
              it.querySelector("span:last-child").textContent = r.label;
              bind(it, () => show(r.go));
              list.appendChild(it);
            });
          } catch (e) {
            list.innerHTML = `<div class="pick-err">${esc(e.message)}</div>`;
          }
        }
        b.querySelector("#pkGo").onclick = () => show(input.value.trim());
        input.addEventListener("keydown", (e) => { if (e.key === "Enter") show(input.value.trim()); });
        b.querySelector("[data-yes]").onclick = () => close(chosen ? { path: chosen } : null);
        show(start || "");
      },
    });
    return box && box.path ? box.path : null;
  }

  // ---------------- 状态 ----------------
  function newConv(title) { return { id: uid(), title: title || "新会话", createdAt: Date.now(), perm: null, autoApprove: [], trustAsked: [], ctxUsed: 0, messages: [], draft: "" }; }
  function newWs(name, folder) {
    return { id: uid(), name: name || "工作区", folder: folder || "", includeListing: false, convs: [newConv()] };
  }
  function normalize(raw) {
    const s = Object.assign({}, DEF_SETTINGS, raw.settings || {});
    // base 是运行期算出来的（面板地址 / 常驻实例端口），旧版本存进会话文件的值直接丢掉
    delete s.base;
    if (!s.maxtokFor || typeof s.maxtokFor !== "object") s.maxtokFor = {};
    const list = Array.isArray(raw.workspaces) ? raw.workspaces : [];
    const workspaces = list.map((w) => ({
      id: w.id || uid(),
      name: w.name || "工作区",
      folder: w.folder || "",
      includeListing: !!w.includeListing,
      convs: (Array.isArray(w.convs) ? w.convs : []).map((c) => ({
        id: c.id || uid(), title: c.title || "新会话", createdAt: c.createdAt || Date.now(), perm: c.perm || null,
  autoApprove: Array.isArray(c.autoApprove) ? c.autoApprove : [],
  trustAsked: Array.isArray(c.trustAsked) ? c.trustAsked : [],
  draft: typeof c.draft === "string" ? c.draft : "",
  model: c.model || "",
  userPick: !!c.userPick,     // 用户是否在右上角下拉框里主动选过模型
  ctxUsed: Number(c.ctxUsed) || 0,
  summary: c.summary || "",
  summaryUpTo: Number(c.summaryUpTo) || 0,
        messages: Array.isArray(c.messages) ? c.messages.filter((x) => x && x.role !== "system") : [],
      })),
    }));
    if (!workspaces.length) workspaces.push(newWs("默认工作区", ""));
    workspaces.forEach((w) => { if (!w.convs.length) w.convs.push(newConv()); });
    let activeWs = raw.activeWs;
    if (!workspaces.some((w) => w.id === activeWs)) activeWs = workspaces[0].id;
    const ws = workspaces.find((w) => w.id === activeWs);
    let activeConv = raw.activeConv;
    if (!ws.convs.some((c) => c.id === activeConv)) activeConv = ws.convs[0].id;
    return { v: 3, settings: s, workspaces, activeWs, activeConv };
  }
  async function loadState() {
    let remote = null, err = null;
    try {
      const j = await apiGet("/api/sessions");
      if (j.exists && j.data) remote = j.data;
    } catch (e) { err = e; }

    if (remote) { setSync("已从服务端加载"); return normalize(remote); }

    // 服务端还没有：迁移旧数据（含上一版的 localStorage）
    let local = null;
    try { local = JSON.parse(localStorage.getItem(CACHE_KEY) || "null"); } catch (e) {}
    if (!local) {
      let old = null;
      try { old = JSON.parse(localStorage.getItem("llama-chat-v2") || "null"); } catch (e) {}
      if (old) local = old;
      else {
        let v1 = null;
        try { v1 = JSON.parse(localStorage.getItem("llama-chat-settings-v1") || "null"); } catch (e) {}
        if (v1) local = { settings: v1 };
      }
    }
    const st = normalize(local || {});
    state = st;
    await flush(true);
    setSync(err ? "服务端不可用，已用本地缓存" : "已创建服务端会话文件", !!err);
    return st;
  }
  function setSync(text, bad) {
    const el = $("sync");
    el.textContent = text;
    el.classList.toggle("bad", !!bad);
  }
  function save() {
    dirty = true;
    clearTimeout(saveTimer);
    saveTimer = setTimeout(() => flush(), 500);
  }
  async function flush(immediate) {
    if (!dirty && !immediate) return;
    dirty = false;
    const snapshot = stateSnapshot();
    try { localStorage.setItem(CACHE_KEY, JSON.stringify(snapshot)); } catch (e) {}
    try {
      const r = await fetch("/api/sessions", {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(snapshot),
      });
      if (!r.ok) throw new Error("HTTP " + r.status);
      setSync("已保存 · " + new Date().toLocaleTimeString());
    } catch (e) {
      setSync("服务端写入失败，数据只在本地缓存", true);
    }
  }
  window.addEventListener("beforeunload", () => {
    if (!dirty) return;
    try { navigator.sendBeacon("/api/sessions", new Blob([JSON.stringify(stateSnapshot())], { type: "application/json" })); } catch (e) {}
  });

  const ws = () => state.workspaces.find((w) => w.id === state.activeWs);
  const conv = () => ws().convs.find((c) => c.id === state.activeConv);

  // 会话模型 → 常驻实例地址；没开常驻或实例没跑就返回空
  function baseForModel(alias) {
    if (!poolCfg.enabled || !alias) return "";
    const inst = (poolCfg.instances || {})[roleOfAlias(alias)] || null;
    return inst && inst.running && inst.base ? inst.base : "";
  }
  function currentBase() {
    let model = modelId;
    try { const c = conv(); if (c && c.model) model = c.model; } catch (e) {}
    return baseForModel(model) || panelBase;
  }
  // 落盘前把 base 摘掉：它是派生值，写进会话文件只会在下次打开时误导 boot
  function stateSnapshot() {
    if (!state || !state.settings) return state;
    const copy = Object.assign({}, state, { settings: Object.assign({}, state.settings) });
    delete copy.settings.base;
    return copy;
  }

  // ---------------- 渲染 ----------------
  function renderWs() {
    const box = $("wsList");
    box.innerHTML = "";
    state.workspaces.forEach((w) => {
      const el = document.createElement("div");
      el.className = "ws" + (w.id === state.activeWs ? " active" : "");
      el.innerHTML = '<span>▣</span><span class="nm"></span>'
        + '<span class="ren" title="重命名工作区">✎</span>'
        + '<span class="del" title="删除工作区">×</span>';
      el.querySelector(".nm").textContent = w.name;
      el.title = w.folder || w.name;
      el.addEventListener("click", (e) => {
        if (e.target.classList.contains("del") || e.target.classList.contains("ren")) return;
        if (w.id === state.activeWs) return;
        saveDraft();
        stopStream();
        state.activeWs = w.id;
        state.activeConv = w.convs[0].id;
        save(); renderAll(); applyDraft();
        $("input").focus();
      });
      el.querySelector(".ren").addEventListener("click", (e) => {
        e.stopPropagation();
        renameWs(w);
      });
      el.addEventListener("contextmenu", (e) => {
        e.preventDefault();
        renameWs(w);
      });
      el.querySelector(".del").addEventListener("click", async (e) => {
        e.stopPropagation();
        const ok = await confirmDlg("删除工作区", `删除「${w.name}」及其 ${w.convs.length} 个会话？此操作不可撤销。`);
        if (!ok) return;
        state.workspaces = state.workspaces.filter((x) => x.id !== w.id);
        if (!state.workspaces.length) state.workspaces.push(newWs("默认工作区", ""));
        if (!state.workspaces.some((x) => x.id === state.activeWs)) {
          state.activeWs = state.workspaces[0].id;
          state.activeConv = state.workspaces[0].convs[0].id;
        }
        save(); renderAll(); applyDraft();
      });
      box.appendChild(el);
    });
    $("convHead").textContent = "会话 · " + ws().name;
  }
  async function renameConv(c) {
    const box = await dialog({
      title: "重命名会话",
      body: '<div class="fld"><label>名称</label><input id="rnName" maxlength="60" placeholder="会话名称"></div>' +
            '<div class="hintx">留空则恢复为「新会话」，下次发消息会自动取首条内容命名。</div>',
      ok: "保存",
      onOpen(b, close) {
        const input = b.querySelector("#rnName");
        input.value = c.title === "新会话" ? "" : c.title;
        const submit = () => close({ name: input.value.trim() });
        b.querySelector("[data-yes]").onclick = submit;
        input.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); submit(); } });
      },
    });
    if (!box) return;
    c.title = box.name || "新会话";
    save(); renderConvs(); renderHeader();
  }

  async function renameWs(w) {
    const box = await dialog({
      title: "重命名工作区",
      body: '<div class="fld"><label>名称</label><input id="rwName" maxlength="40" placeholder="工作区名称"></div>' +
            '<div class="hintx">只改显示名，不影响文件夹路径。</div>',
      ok: "保存",
      onOpen(b, close) {
        const input = b.querySelector("#rwName");
        input.value = w.name;
        const submit = () => close({ name: input.value.trim() });
        b.querySelector("[data-yes]").onclick = submit;
        input.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); submit(); } });
      },
    });
    if (!box) return;
    w.name = box.name || "工作区";
    save(); renderWs(); renderConvs(); renderHeader();
  }

  // 每个会话自己的草稿：切走时存，切回时恢复
  function saveDraft() {
    const c = conv();
    if (c) c.draft = $("input").value;
  }
  function applyDraft() {
    const c = conv();
    $("input").value = (c && typeof c.draft === "string") ? c.draft : "";
    autoGrow();
  }

  function renderConvs() {
    const box = $("convList");
    box.innerHTML = "";
    ws().convs.forEach((c) => {
      const el = document.createElement("div");
      el.className = "conv" + (c.id === state.activeConv ? " active" : "");
      el.innerHTML = '<span>💬</span><span class="t"></span>' +
        '<span class="ren" title="重命名">✎</span><span class="del" title="删除会话">×</span>';
      el.querySelector(".t").textContent = c.title || "新会话";
      el.addEventListener("click", (e) => {
        if (e.target.classList.contains("del") || e.target.classList.contains("ren")) return;
        if (c.id === state.activeConv) return;
        saveDraft();
        stopStream();
        state.activeConv = c.id;
        save(); renderAll(); applyDraft();
        $("input").focus();
      });
      // 双击标题也能改名
      el.addEventListener("dblclick", (e) => {
        if (e.target.classList.contains("del")) return;
        renameConv(c);
      });
      el.querySelector(".ren").addEventListener("click", (e) => { e.stopPropagation(); renameConv(c); });
      el.querySelector(".del").addEventListener("click", async (e) => {
        e.stopPropagation();
        const ok = await confirmDlg("删除会话", `删除「${c.title || "新会话"}」？此操作不可撤销。`);
        if (streamingConv === c.id) stopStream();
        if (!ok) return;
        const w = ws();
        w.convs = w.convs.filter((x) => x.id !== c.id);
        if (!w.convs.length) w.convs.push(newConv());
        if (!w.convs.some((x) => x.id === state.activeConv)) state.activeConv = w.convs[0].id;
        save(); renderAll(); applyDraft();
      });
      box.appendChild(el);
    });
  }
  // 线条风格文件夹图标（跟随文字颜色，透明背景）
  const ICON_FOLDER =
    '<svg viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" ' +
    'stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
    '<path d="M3 7.5A1.5 1.5 0 0 1 4.5 6h4l1.8 2.2h7.2A1.5 1.5 0 0 1 19 9.7v7.8A1.5 1.5 0 0 1 17.5 19h-13A1.5 1.5 0 0 1 3 17.5z"/>' +
    '</svg>';


  function renderHeader() {
    const w = ws(), c = conv();
    $("convTitle").textContent = c.title || "新会话";
    $("chipFolder").innerHTML = ICON_FOLDER + "<span>" + esc(w.folder || "未设置") + "</span>";
    $("chipFolder").title = w.folder || "点击设置工作区文件夹";
    $("chipListing").textContent = w.includeListing ? "清单 开" : "清单 关";
    $("chipListing").classList.toggle("on", !!w.includeListing);
    $("chipListing").title = w.includeListing
      ? "sent 时会把该目录的顶层清单放进系统提示词" : "点击开关：把目录清单放进上下文";

    // 会话绑定的模型 vs 服务端当前模型
    const sel = $("model");
    const warn = $("modelWarn");
    const bound = c.model || "";
    if (sel && bound) {
      const has = Array.prototype.some.call(sel.options, (o) => o.value === bound);
      if (has && !busy) sel.value = bound;
      if (bound && modelId && bound !== modelId) {
        warn.style.display = "";
        warn.textContent = "≠ 原用 " + bound;
        warn.title = "本会话之前用的是「" + bound + "」，当前服务端加载的是「" + modelId + "」";
      } else {
        warn.style.display = "none";
      }
    } else if (warn) {
      warn.style.display = "none";
    }
    updatePermChip();   // 换模型后工具上限/联网跟着这张卡变
  }
  // ---------------- 上下文占用环 ----------------
  let ctxLimit = 0;
  const CTX_C = 47.12;

  function setCtx(used) {
    const fg = document.querySelector("#mCtx .fg");
    if (!fg) return;
    const raw = ctxLimit ? Math.min(100, (used / ctxLimit) * 100) : 0;
    const pct = Math.round(raw);
    const arc = raw > 0 ? Math.max(raw, 2) : 0;
    fg.style.strokeDashoffset = String(CTX_C * (1 - arc / 100));
    $("ctxPct").textContent = pct + "%";
    const el = $("mCtx");
    el.classList.toggle("warn", pct >= 70 && pct < 90);
    el.classList.toggle("danger", pct >= 90);
    el.title = ctxLimit
      ? "上下文占用：" + Math.round(used).toLocaleString() + " / " + ctxLimit.toLocaleString() +
        " tokens（" + pct + "%）· 点击看明细"
      : "上下文占用：未知（未连接）";
  }

  function estimateTokens(convRef) {
    let chars = 0;
    ((convRef && convRef.messages) || []).forEach((m) => {
      chars += (m.content || "").length;
      (m.images || []).forEach(() => { chars += 800; });
      (m.tool_calls || []).forEach((tc) => { chars += ((tc.function || {}).arguments || "").length + 40; });
    });
    return Math.round(chars / 1.6);
  }

  function refreshCtx() {
    const c = conv();
    setCtx(c && c.ctxUsed ? c.ctxUsed : estimateTokens(c));
  }

  // ---- 点圆环弹明细（对齐 DSH：系统提示词 / 工具定义 / 对话消息）----
  function ctxSyncSystemTokens() {
    let text = ((cfgPrompt[modelId] || "").trim() + "\n" + (state.settings.system || "")).trim();
    try {
      const w = ws();
      if (w && w.folder) text += "\n当前工作区目录：" + w.folder;
    } catch (e) { /* 没有工作区时忽略 */ }
    return Math.round(text.length / 1.6);
  }
  function paintCtxPop(sysTok) {
    const pop = $("ctxPop");
    if (!pop) return;
    let toolTok = 0;
    try { toolTok = Math.round(JSON.stringify(permTools() || []).length / 3.5); } catch (e) { /* 忽略 */ }
    const msgTok = estimateTokens(conv());
    const c = conv();
    const used = Math.max(Number(c && c.ctxUsed) || 0, sysTok + toolTok + msgTok);
    const limit = ctxLimit || 0;
    const pct = limit ? Math.min(100, Math.round((used / limit) * 100)) : 0;
    $("ctxPopPct").textContent = pct + "%";
    $("ctxPopTotal").textContent = "~" + fmtTok(used) + " / " + (limit ? fmtTok(limit) : "—");
    const base = limit || used || 1;
    const seg = (cls, v) => {
      const el = pop.querySelector(".ctx-pop-bar ." + cls);
      if (!el) return;
      // 占比很小时给个最小宽度，不然一圈下来根本看不见
      const w = v > 0 ? Math.max(0.8, Math.min(100, (v / base) * 100)) : 0;
      el.style.width = w + "%";
    };
    seg("sys", sysTok); seg("tool", toolTok); seg("msg", msgTok);
    $("ctxSys").textContent = "~" + fmtTok(sysTok);
    $("ctxTool").textContent = "~" + fmtTok(toolTok);
    $("ctxMsg").textContent = "~" + fmtTok(msgTok);
  }
  function placeCtxPop() {
    const pop = $("ctxPop"), ring = $("mCtx");
    if (!pop || !ring || pop.hidden) return;
    const r = ring.getBoundingClientRect();
    const pw = pop.offsetWidth || 330, ph = pop.offsetHeight || 150;
    const left = Math.max(8, Math.min(r.left - 10, window.innerWidth - pw - 8));
    let top = r.top - ph - 10;
    if (top < 8) top = r.bottom + 10;      // 上面放不下就翻到下面
    pop.style.left = Math.round(left) + "px";
    pop.style.top = Math.round(top) + "px";
  }
  function closeCtxPop() {
    const pop = $("ctxPop");
    if (pop) pop.hidden = true;
  }
  async function openCtxPop() {
    const pop = $("ctxPop");
    if (!pop) return;
    paintCtxPop(ctxSyncSystemTokens());   // 先用同步估算立刻显示（buildSystem 可能要去读目录）
    pop.hidden = false;
    placeCtxPop();
    try {
      const sys = await buildSystem();
      paintCtxPop(Math.round((sys || "").length / 1.6));
    } catch (e) { /* 构建失败就保留同步估算 */ }
  }
  function toggleCtxPop() {
    const pop = $("ctxPop");
    if (pop && !pop.hidden) { pop.hidden = true; return; }
    openCtxPop();
  }

  // 模型 id → 显示名（控制台「显示名」里配的，没配就用 id）
  function nameFor(id) {
    const t = String(id || "").trim();
    if (!t) return "";
    return cfgNames[t] || t;
  }

  // 模型有时会把历史里的 [标识] 学过去，或把 </think> 漏进正文，这里清掉
  function sanitizeAnswer(text) {
    let t = String(text || "");
    let guard = 0;
    // 开头的 think 残片
    while (guard++ < 4) {
      const m = /^\s*<\/?think>\s*/i.exec(t);
      if (!m) break;
      t = t.slice(m[0].length);
    }

    return t.replace(/^\s+/, "");
  }

  // 头像上显示模型短名（长名截断，悬停看全称）
  function shortModel(m) {
    const t = nameFor(m);
    if (!t) return "AI";
    return t.length > 16 ? t.slice(0, 15) + "…" : t;
  }

  function addRow(role, text, images, files, reasoning, model) {
    const row = document.createElement("div");
    row.className = "row " + role;
    const isUser = role === "user";
    const label = isUser ? "我" : shortModel(model);
    row.innerHTML = '<div class="av' + (isUser ? "" : " model") + '" title="'
      + esc(isUser ? "我" : (nameFor(model) || "AI") + (model && nameFor(model) !== model ? "（" + model + "）" : ""))
      + '">' + esc(label) + '</div><div class="bub"></div>';
    const bub = row.querySelector(".bub");
    bub.innerHTML = md(text || "");
    enhanceCode(bub);   // 代码块加复制按钮
    // 思考过程：只用于显示，绝不回传给模型（见 toApiMessage）
    if (role === "assistant" && reasoning) {
      bub.insertAdjacentHTML("afterbegin", buildThink(reasoning));
    }
    if (files && files.length) {
      const fbox = document.createElement("div");
      fbox.className = "msg-files";
      files.forEach((f) => {
        const c = document.createElement("span");
        c.className = "file-chip";
        c.textContent = "📄 " + f.name + "（" + f.chars + " 字）";
        fbox.appendChild(c);
      });
      bub.appendChild(fbox);
    }
    if (images && images.length) {
      const box = document.createElement("div");
      box.className = "msg-imgs";
      images.forEach((u) => {
        const im = document.createElement("img");
        im.src = u;
        im.addEventListener("click", () => showImage(u));
        box.appendChild(im);
      });
      bub.appendChild(box);
    }
    $("thread").appendChild(row);
    scrollBottom();
    return bub;
  }

  // 注意：reasoning（思考过程）只存不传。回传会白吃几百到上千 token，
  // 且 DeepSeek 官方建议 reasoning_content 不放进后续 messages。
  // 思考过程落盘上限：避免把超长推演写进会话文件
  const MAX_REASONING = 20000;
  function capReasoning(s) {
    const t = s || "";
    return t.length > MAX_REASONING ? (t.slice(0, MAX_REASONING) + "\n…（思考过长，已截断）") : t;
  }

  // ---------------- 每条回答的用量条 ----------------
  // meta = { p: prompt, c: completion, t: 合计, ms: 本轮耗时, at: 完成时间戳 }
  // 跟 reasoning 一样存进消息对象 → 随会话落盘，刷新/换设备后还在；不会回传给模型
  function fmtTok(n) {
    const v = Math.max(0, Number(n) || 0);
    if (v >= 1e6) return (v / 1e6).toFixed(1) + "M";
    if (v >= 1e4) return Math.round(v / 1e3) + "K";
    if (v >= 1e3) return (v / 1e3).toFixed(1) + "K";
    return String(v);
  }
  function fmtClock(at) {
    const d = new Date(Number(at) || Date.now());
    return String(d.getHours()).padStart(2, "0") + ":" + String(d.getMinutes()).padStart(2, "0");
  }
  async function copyText(text) {
    const t = String(text || "");
    if (!t) return false;
    try { await navigator.clipboard.writeText(t); return true; } catch (e) { /* 回退 */ }
    try {
      const ta = document.createElement("textarea");
      ta.value = t;
      ta.style.cssText = "position:fixed;left:-9999px;top:0;opacity:0";
      document.body.appendChild(ta);
      ta.select();
      const ok = document.execCommand("copy");
      document.body.removeChild(ta);
      return !!ok;
    } catch (e) { return false; }
  }
  function appendMsgMeta(bub, meta, text, isLast) {
    if (!bub || !meta) return;
    const tok = Math.max(0, Number(meta.t) || 0);
    const ms = Math.max(0, Number(meta.ms) || 0);
    const speed = (Number(meta.c) > 0 && ms > 0) ? (Number(meta.c) / (ms / 1000)) : 0;
    const box = document.createElement("div");
    box.className = "amsg-meta";
    box.innerHTML =
      '<button class="copy" type="button" title="复制这条回答的原文">⧉ 复制</button>'
      // 只有最后一条回答能重新生成/删除：中间的轮次一改，后面的对话和工具调用就接不上了
      + (isLast ? '<button class="act regen" type="button" title="重新生成这条回答">↻ 重新生成</button>'
                + '<button class="act del" type="button" title="删除这一轮（提问+回答）">✕ 删除本轮</button>' : "")
      + (tok ? '<span class="tok" title="prompt ' + (Number(meta.p) || 0)
              + " · completion " + (Number(meta.c) || 0) + '">⚡ ' + fmtTok(tok) + " tok</span>" : "")
      + (speed ? '<span class="spd" title="completion ÷ 本轮耗时">' + speed.toFixed(1) + " tok/s</span>" : "")
      + '<span class="spacer"></span>'
      + (meta.at ? '<span class="atime" title="回答完成时间">' + fmtClock(meta.at) + "</span>" : "");
    const btn = box.querySelector(".copy");
    if (btn) {
      btn.addEventListener("click", async () => {
        const ok = await copyText(text);
        btn.classList.toggle("ok", ok);
        btn.textContent = ok ? "✓ 已复制" : "× 复制失败";
        clearTimeout(btn._t);
        btn._t = setTimeout(() => { btn.textContent = "⧉ 复制"; btn.classList.remove("ok"); }, 1500);
      });
    }
    const regen = box.querySelector(".regen");
    if (regen) regen.addEventListener("click", () => regenerateAnswer());
    const del = box.querySelector(".del");
    if (del) del.addEventListener("click", () => deleteRound());
    bub.appendChild(box);
  }

  // 给渲染出来的代码块加「复制」按钮（hover 出现；innerHTML 重绘后要重新加）
  function enhanceCode(root) {
    if (!root || !root.querySelectorAll) return;
    root.querySelectorAll("pre").forEach((pre) => {
      if (pre.querySelector(".code-copy")) return;
      const code = pre.querySelector("code");
      if (!code || !code.textContent.trim()) return;
      const btn = document.createElement("button");
      btn.className = "code-copy";
      btn.type = "button";
      btn.textContent = "复制";
      btn.title = "复制这段代码";
      btn.addEventListener("click", async (ev) => {
        ev.stopPropagation();
        const ok = await copyText(code.textContent.replace(/\n$/, ""));
        btn.classList.toggle("ok", ok);
        btn.textContent = ok ? "已复制" : "失败";
        clearTimeout(btn._t);
        btn._t = setTimeout(() => { btn.textContent = "复制"; btn.classList.remove("ok"); }, 1400);
      });
      pre.appendChild(btn);
    });
  }

  // 单轮工具输出总预算：小模型上下文有限，工具结果堆太多会把问题和历史挤掉
  let toolBudgetLeft = 20000;
  function clipToolOutput(text) {
    const cap = Math.min(8000, Math.max(0, toolBudgetLeft));
    if (text.length <= cap) { toolBudgetLeft -= text.length; return text; }
    toolBudgetLeft -= cap;
    return text.slice(0, cap) + "\n…（本轮工具输出已达上限，需要细节请缩小范围再查）";
  }

  // 「重新生成」和「删除本轮」都只作用于最后一轮：中间的轮次一动，后面的 tool_calls 配对就断了
  function lastUserIndex(c) {
    for (let i = c.messages.length - 1; i >= 0; i--) {
      if (c.messages[i].role === "user") return i;
    }
    return -1;
  }
  async function regenerateAnswer() {
    if (busy) return;
    const c = conv();
    const ui = lastUserIndex(c);
    if (ui < 0) return;
    c.messages.splice(ui + 1);      // 丢掉这轮的回答（含工具消息），提问保留
    save();
    renderChat();
    await send({ regen: true });
  }
  async function deleteRound() {
    if (busy) return;
    const c = conv();
    const ui = lastUserIndex(c);
    if (ui < 0) return;
    const ok = await confirmDlg("删除这一轮", "删掉这一轮的提问和回答？此操作不可撤销。");
    if (!ok) return;
    c.messages.splice(ui);
    save();
    renderChat();
    toast("已删除这一轮");
  }

  // 这个会话里参与过的模型（去重，含当前选中的）

  // 多模型会话：给每条助手消息加 [模型名] 前缀，让当前模型知道哪句是谁说的
  function toApiMessage(m, tag) {
    const withTag = (msg) => {
      // 已移除多模型会话：不再给助手消息加 [模型名] 前缀
      return msg;
    };
    if (m.role === "tool") return { role: "tool", tool_call_id: m.tool_call_id, content: m.content };
    if (m.role === "tool") return { role: "tool", tool_call_id: m.tool_call_id, content: m.content };
    if (m.role === "assistant" && m.tool_calls) {
      return { role: "assistant", content: m.content || "", tool_calls: m.tool_calls };
    }
    if (!m.images || !m.images.length) {
      const msg = { role: m.role, content: m.content };
      return withTag(msg);
    }
    const parts = [];
    if (m.content) parts.push({ type: "text", text: m.content });
    m.images.forEach((u) => parts.push({ type: "image_url", image_url: { url: u } }));
    return withTag({ role: m.role, content: parts });
  }
  function renderChat() {
    // 流式输出期间不要重建线程，否则实时气泡会被销毁
    if (streamingConv && conv().id === streamingConv) return;
    const box = $("thread");
    box.innerHTML = "";
    const c = conv();
    if (!c.messages.length) {
      box.innerHTML = '<div class="empty"><b>开始新的对话</b></div>';
      return;
    }
    c.messages.forEach((m, i) => {
      if (m.role === "tool" || m.role === "system") return;
      const hasText = !!(m.content && m.content.trim());
      const bub = (m.tool_calls && !hasText && !m.reasoning)
        ? null : addRow(m.role, m.content, m.images, m.files, m.reasoning, m.model || c.model || "");
      // 历史回答：用量条跟思考过程一样从消息里恢复（只有最后一条显示重新生成/删除）
      if (bub && m.role === "assistant" && m.meta) {
        appendMsgMeta(bub, m.meta, m.content, i === c.messages.length - 1);
      }
      if (m.role === "assistant" && Array.isArray(m.created)) m.created.forEach((f) => renderFilePill($("thread"), f));
      if (m.tool_calls) {
        m.tool_calls.forEach((tc) => {
          const tr = c.messages.slice(i + 1).find((x) => x.role === "tool" && x.tool_call_id === tc.id);
          renderTrace(bub, tc, tr ? tr.content : "");
        });
      }
    });
  }
  function scrollBottom() { const c = $("chatScroll"); if (c) c.scrollTop = c.scrollHeight; }
  function renderAll() { renderWs(); renderConvs(); renderHeader(); renderChat(); fillSettings(); updatePermChip(); refreshCtx(); }

  // ---------------- 连接 ----------------
  let modelMisses = 0;
  async function connect() {
    try {
      const j = await apiGet(currentBase() + "/v1/models");
      const list = j.data || [];
      const sel = $("model");
      // 单模型模式：status 只用来判断是否已载入
      loadedIds = new Set(
        list.filter((m) => !m.status || m.status.value === "loaded").map((m) => m.id)
      );
      const keep = sel.value;
      sel.innerHTML = "";
      const seen = new Set();
      // 先是所有配置过的模型（标注载入状态），再补上服务端额外暴露的
      modelCatalog.forEach((c) => {
        const o = document.createElement("option");
        o.value = c.id;
        const loaded = loadedIds.has(c.id);
        const inst = (poolCfg.instances || {})[c.role] || null;
        const resident = !!(inst && inst.running);
        const poolTag = poolCfg.enabled ? (resident ? "（常驻）" : "（未常驻）") : "";
        o.textContent = (cfgNames[c.id] || c.id) + poolTag + (loaded && !poolCfg.enabled ? "" : (resident ? "" : (poolCfg.enabled ? "" : "（未载入）")));
        o.title = resident ? ("常驻实例：端口 " + inst.port + "（切换不用重启）")
          : (poolCfg.enabled ? ("未常驻：" + c.id + " —— 去控制台「加载的模型」勾选常驻")
             : (loaded ? ("已载入：" + c.id) : ("未载入：" + c.id + " —— 需要先在控制台切换")));
        o.dataset.loaded = loaded ? "1" : "0";
        seen.add(c.id);
        sel.appendChild(o);
      });
      list.forEach((m) => {
        if (seen.has(m.id)) return;
        const o = document.createElement("option");
        o.value = m.id; o.textContent = m.id; o.dataset.loaded = "1";
        sel.appendChild(o);
      });
      if (keep) sel.value = keep;
      const c0 = conv();
      // 优先用「这个会话选中的模型」（右上角下拉的值），其次当前值，最后列表第一个
      const want = (c0 && c0.model) || modelId;
      const cur = list.find((m) => m.id === want) || list[0] || {};
      // 常驻模式下当前 base 只暴露它自己那一个模型，不能因为「列表里没有」
      // 就把会话模型静默改写成别的（那是单实例重启换模型时才需要的跟随）
      const adopted = !!(!poolCfg.enabled && c0 && c0.model && cur.id && cur.id !== c0.model);
      modelId = (poolCfg.enabled && want) ? want : (cur.id || "");
      if (adopted) {
        // 服务端已经不忍这个模型（重启换了），静默跟随，不当成用户切换
        c0.model = modelId;
        c0.userPick = false;
        save();
      }
      window.__modelHints = list.map((m) => m.id).concat([modelId]).filter(Boolean);
      if (modelId) sel.value = modelId;
      updatePermChip();   // modelId 定了之后按这张卡刷新权限/信任提示
      // 常驻实例知道自己真实的 ctx，比从 /v1/models 猜更准
      const instCtx = ((poolCfg.instances || {})[roleOfAlias(modelId)] || {}).ctx;
      const ctx = instCtx || (cur.meta || {}).n_ctx;
      ctxLimit = ctx ? Number(ctx) : 0;
      refreshCtx();
      $("dot").classList.add("on"); $("stat").textContent = "已连接";
      modelMisses = 0;
    } catch (e) {
      $("dot").classList.remove("on"); $("stat").textContent = "未连接";
      modelMisses++;
      // 连续两次拿不到模型（服务停了 / 没加载模型）→ 清空下拉，皮肤回落成全黑
      if (modelMisses >= 2 && !poolCfg.enabled) {
        const sel = $("model");
        if (sel) sel.innerHTML = "";
        modelId = "";
        ctxLimit = 0; refreshCtx();
      } else if (poolCfg.enabled) {
        // 常驻模式：8080 通常是停的，当前会话的模型也可能没常驻 —— 下拉框照样
        // 用配置里的模型目录填满，不然页面一打开就没有任何可选项
        const sel = $("model");
        if (sel && !sel.options.length && modelCatalog.length) {
          const wanted = (conv() && conv().model) || modelId;
          modelCatalog.forEach((c) => {
            const o = document.createElement("option");
            o.value = c.id;
            const inst = (poolCfg.instances || {})[c.role] || null;
            o.textContent = (cfgNames[c.id] || c.id) + (inst && inst.running ? "（常驻）" : "（未常驻）");
            o.dataset.loaded = "0";
            sel.appendChild(o);
          });
          if (wanted) { sel.value = wanted; modelId = wanted; }
        }
      }
    }
  }

  // ---------------- 设置（工作区 + 全局）----------------
  let cfgMaxTok = {};
  let cfgVision = {};
  let cfgPrompt = {};
  let poolCfg = { enabled: false, models: [], instances: {} };
  let cfgNames = {};      // 模型 id → 控制台里设置的显示名
  let modelCatalog = [];  // 所有配置过的模型：[{id, label}]，不区分是否已载入
  let trustSig = "";      // 信任等级签名：变了就清空本会话「已问过」
  let loadedIds = new Set(); // 服务端当前真的载入了哪些
  let chatCfg = { summarize: true, sum_threshold: 0.5, sum_keep: 4 };
  async function loadPanelDefaults() {
    try {
      const j = await apiGet("/api/state");
      // 服务端口可能被改过：以面板返回的 server.base 为准，别写死 8080
      if (j && j.server && j.server.base) panelBase = j.server.base;
      // 多模型常驻：base 由 currentBase() 按当前会话的模型现算，这里只刷新实例信息
      poolCfg = (j && j.pool) || { enabled: false, models: [], instances: {} };
      const map = {}, vis = {}, prompts = {}, names = {};
      Object.keys(j.models || {}).forEach((k) => {
        const m = j.models[k];
        if (!m || !m.alias) return;
        if (m.max_tokens) map[m.alias] = Number(m.max_tokens);
        vis[m.alias] = !!m.vision;
        prompts[m.alias] = m.system_prompt || "";
        if (m.display_name) names[m.alias] = m.display_name;
      });
      cfgMaxTok = map; cfgVision = vis; cfgPrompt = prompts; cfgNames = names;
      // 收集所有配置过的模型，供下拉框列全（已载入/未载入）
      const cat = [];
      Object.keys(j.models || {}).forEach((k) => {
        const m = j.models[k];
        if (!m || !m.alias) return;
        cat.push({ id: m.alias, label: m.label || m.alias, role: k, exists: !!m.exists,
                   vision: !!m.vision, web: m.web !== false,
                   tools_level: m.tools_level || "off", parallel: m.parallel || 1,
                   trust: m.trust || "standard", trust_ask: m.trust_ask || "kind",
                   trust_steps: Number(m.trust_steps) || 8 });
      });
      // 信任等级变了（可能改了卡）→ 本会话「已问过」记录作废，免得上一条的批准沿用到新等级。
      // 签名要持久化：只在内存里比较的话，每次刷新首次拉状态都会误判成“变了”，
      // 把本会话已批准的记录清空（表现为“同类只问一次”刷新后就失效）。
      const sig = cat.map((c) => c.id + ":" + c.trust + ":" + c.trust_ask + ":" + c.trust_steps).join("|");
      if (sig !== trustSig) {
        trustSig = sig;
        if (conv()) conv().trustAsked = [];
        if (state && state.settings) { state.settings.trustSig = sig; save(); }
      }
      modelCatalog = cat;
      updatePermChip();   // 卡信息（信任/上限/联网）到位后重刷一次
      if (j.chat) chatCfg = j.chat;
    } catch (e) {}
  }
  function ownMaxTok(model) {
    const m = state.settings.maxtokFor || {};
    const v = Number(m[model]);
    return v >= 16 ? v : 0;
  }
  function maxtokFor(model) {
    const own = ownMaxTok(model);
    if (own) return own;
    const fromCfg = Number(cfgMaxTok[model]);
    if (fromCfg >= 16) return fromCfg;
    return state.settings.maxtok;
  }

  function fillSettings() {
    const s = state.settings, w = ws();
    accentCustom = !!(s.accent && s.accent.length);
    $("sSkin").value = s.skin || "auto";
    $("sAccent").value = s.accent || currentAccent();
    $("accentHint").textContent = s.accent ? "自定义颜色" : "未自定义";
    $("sSystem").value = s.system;
    const mp = (cfgPrompt[modelId] || "").trim();
    $("modelPromptHint").textContent = mp
      ? "当前模型提示词：" + (mp.length > 60 ? mp.slice(0, 60) + "…" : mp) + "（在控制台改）"
      : "当前模型没有专属提示词（可在控制台「模型提示词」里添加）";
    $("sToolLevel").value = toolCfg.level || "off";
    updateToolHint();
    $("sMaxtok").value = maxtokFor(modelId);
    $("sShowSpaces").checked = s.showSpaces !== false;
    $("sumHint").textContent = chatCfg.summarize === false
      ? "历史摘要：已关闭（在控制台开启）"
      : "历史摘要：占用超过 " + Math.round((chatCfg.sum_threshold || 0.5) * 100) +
        "% 时压缩旧对话，保留最近 " + (chatCfg.sum_keep || 4) + " 轮（在控制台调整）";
    $("maxtokLbl").textContent = modelId
      ? ("max_tokens（" + modelId + (ownMaxTok(modelId) ? "" : "，控制台默认") + "）")
      : "max_tokens";
    $("sWsName").value = w.name;
    $("sWsFolder").value = w.folder || "";
    $("sWsListing").checked = !!w.includeListing;
  }

  // ---------------- 发送 ----------------
  let listingCache = { path: "", at: 0, text: "" };
  async function dirListing(path) {
    const now = Date.now();
    if (listingCache.path === path && now - listingCache.at < 20000) return listingCache.text;
    const j = await apiGet("/api/fs?path=" + encodeURIComponent(path));
    const dirs = (j.entries || []).filter((e) => e.dir).map((e) => e.name + "\\");
    const files = (j.entries || []).filter((e) => !e.dir).map((e) => e.name);
    const text = [].concat(dirs.slice(0, 40), files.slice(0, 40)).join("\n");
    listingCache = { path, at: now, text };
    return text;
  }
  async function buildSystem() {
    const w = ws();
    const parts = [];
    // 模型自己的提示词（控制台里配）在前，用户设置里的系统提示词在后，两者叠加
    const modelPrompt = (cfgPrompt[modelId] || "").trim();
    if (modelPrompt) parts.push(modelPrompt);
    if (state.settings.system) parts.push(state.settings.system);
    if (w.folder) {
      let extra = "当前工作区目录（也是文件工具的沙箱根）：" + w.folder;
      if (w.includeListing) {
        try {
          const t = await dirListing(w.folder);
          if (t) extra += "\n目录内容（顶层，最多 80 项）：\n" + t;
        } catch (e) {}
      }
      parts.push(extra);
    }

    // 有写权限时，提示长文分章 + 已在磁盘的内容不会留在上下文里
    if (["write", "full"].includes(convPerm())) {
      parts.push([
        "写长文（小说、报告等）请分章：先用 write 写第一章，之后用 write 的 append=true 追加后续章节，不要一次写完整篇。",
        "已写入文件的内容不会保留在对话上下文里；需要引用前面章节时，用 read 读回相关部分。",
      ].join("\n"));
    }
    // 没设工作区文件夹时才回落到控制台默认沙箱根；有文件夹就不该再出现第二套路径
    if (!w.folder) {
      const sandbox = (toolCfg.workspace || "").trim();
      if (sandbox) {
        let s = "文件工具的沙箱根目录：" + sandbox + "（未设置工作区文件夹，使用控制台的默认值）";
        if (toolCfg.workspace_note) s += "\n注意：" + toolCfg.workspace_note;
        parts.push(s);
      }
    }
    return parts.join("\n\n");
  }

  // ---------------- 旧历史自动摘要 ----------------
  function countTurns(msgs) {
    return msgs.filter((m) => m.role === "user").length;
  }

  // 返回要保留的起点下标（从这个下标往后的消息原样发送）
  function splitIndex(msgs, keepTurns) {
    let seen = 0;
    for (let i = msgs.length - 1; i >= 0; i--) {
      if (msgs[i].role === "user") {
        seen++;
        if (seen > keepTurns) return i + 1;
      }
    }
    return 0;
  }

  async function summarizeHistory(convRef, upto) {
    const older = convRef.messages.slice(0, upto).filter((m) => m.role === "user" || m.role === "assistant");
    if (!older.length) return "";
    const lines = older.map((m) => (m.role === "user" ? "用户：" : "助手：") + (m.content || "").slice(0, 1200));
    const payload = {
      model: modelId,
      messages: [
        { role: "system", content: "你是一个对话压缩器。把下面的对话压缩成要点，要求：保留事实、数字、结论、用户的偏好和明确要求；保留未完成的任务；删掉寒暄和重复。用中文，条目式，不超过 200 字。" },
        { role: "user", content: lines.join("\n\n") },
      ],
      max_tokens: 900,      // 要留够空间：思考模式会先吃掉几百 token
      temperature: 0.3,
      stream: false,
    };
    const r = await fetch(currentBase() + "/v1/chat/completions", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    if (!r.ok) throw new Error("HTTP " + r.status);
    const j = await r.json();
    return ((j.choices || [])[0] || {}).message?.content?.trim() || "";
  }

  function ctxRatio(convRef) {
    const used = convRef.ctxUsed || estimateTokens(convRef);
    if (!ctxLimit) return 0;
    return used / ctxLimit;
  }

  async function summarizeNow() {
    const convRef = conv();
    if (busy) { toast("等这轮回答结束再摘要"); return; }
    const keep = Math.max(1, Number(chatCfg.sum_keep) || 4);
    const cut = splitIndex(convRef.messages, keep);
    if (!cut) { toast("没有可摘要的旧内容（保留最近 " + keep + " 轮）"); return; }
    const btn = $("btnSum");
    btn.classList.add("busy");
    btn.textContent = "摘要中…";
    try {
      const sum = await summarizeHistory(convRef, cut);
      if (!sum) { toast("摘要结果为空，稍后再试"); return; }
      convRef.summary = sum;
      convRef.summaryUpTo = cut;
      save();
      await flush(true);
      refreshCtx();
      toast("已压缩前 " + cut + " 条消息（" + sum.length + " 字）");
    } catch (e) {
      toast("摘要失败：" + e.message);
    } finally {
      btn.classList.remove("busy");
      btn.textContent = "摘要";
    }
  }

  async function maybeSummarize(convRef) {
    if (chatCfg.summarize === false) return "";
    const keep = Math.max(1, Number(chatCfg.sum_keep) || 4);
    const need = Number(chatCfg.sum_threshold) || 0.5;
    if (ctxRatio(convRef) < need) return convRef.summary || "";
    const cut = splitIndex(convRef.messages, keep);
    if (!cut) return convRef.summary || "";
    // 已经摘要过这段就复用
    if (convRef.summary && convRef.summaryUpTo === cut) return convRef.summary;
    try {
      const sum = await summarizeHistory(convRef, cut);
      if (sum) {
        convRef.summary = sum;
        convRef.summaryUpTo = cut;
        save();
        try { await flush(true); } catch (e) {}   // 摘要立即落盘，不等 500ms 防抖
      }
      return sum || convRef.summary || "";
    } catch (e) {
      return convRef.summary || "";
    }
  }

  function autoTitle(c, text) {
    if (c.title === "新会话") {
      c.title = text.replace(/\s+/g, " ").slice(0, 24) || "新会话";
      renderConvs(); renderHeader();
    }
  }
  function setBusy(on) {
    busy = on;
    $("btnSend").disabled = on; $("btnStop").disabled = !on; $("input").disabled = on;
  }
  function stopStream() { if (ctrl) ctrl.abort(); }

  // ---------------- 图片附件 ----------------
  let pendingAtts = [];

  let lightboxBound = false;
  function showImage(url) {
    const lb = $("lightbox");
    if (!lb) return;
    lb.querySelector("img").src = url;
    lb.classList.add("show");
    if (!lightboxBound) {
      lightboxBound = true;
      lb.addEventListener("click", () => lb.classList.remove("show"));
      document.addEventListener("keydown", (e) => { if (e.key === "Escape") lb.classList.remove("show"); });
    }
  }

  // ---------------- 附件（图片 + 文本） ----------------

  function attachLabel(att) {
    if (att.kind === "image") return att.name + "（图片）";
    const n = att.text.length;
    return att.name + "（" + (n > 2048 ? (n / 1024).toFixed(1) + " KB" : n + " 字") + "）";
  }

  function renderAttach() {
    const strip = $("attachStrip");
    strip.innerHTML = "";
    if (!pendingAtts.length) { strip.style.display = "none"; return; }
    strip.style.display = "flex";
    pendingAtts.forEach((att, i) => {
      const d = document.createElement("div");
      if (att.kind === "image") {
        d.className = "thumb";
        d.innerHTML = '<img><span class="x" title="移除">×</span>';
        d.querySelector("img").src = att.url;
        d.querySelector("img").addEventListener("click", () => showImage(att.url));
      } else {
        d.className = "chip";
        d.innerHTML = '<span class="n"></span><span class="x" title="移除">×</span>';
        d.querySelector(".n").textContent = "📄 " + attachLabel(att);
      }
      d.querySelector(".x").addEventListener("click", () => { pendingAtts.splice(i, 1); renderAttach(); });
      strip.appendChild(d);
    });
  }

  function downscale(file) {
    return new Promise((resolve) => {
      const fr = new FileReader();
      fr.onload = () => {
        const img = new Image();
        img.onload = () => {
          const max = 1280;
          const scale = Math.min(1, max / Math.max(img.width, img.height));
          const c = document.createElement("canvas");
          c.width = Math.round(img.width * scale);
          c.height = Math.round(img.height * scale);
          c.getContext("2d").drawImage(img, 0, 0, c.width, c.height);
          resolve(c.toDataURL("image/jpeg", 0.82));
        };
        img.onerror = () => resolve(null);
        img.src = fr.result;
      };
      fr.onerror = () => resolve(null);
      fr.readAsDataURL(file);
    });
  }

  const TEXT_EXT = /\.(txt|md|markdown|json|jsonl|csv|tsv|log|ini|conf|cfg|yaml|yml|toml|xml|html|css|js|ts|jsx|tsx|py|ps1|sh|bat|cmd|c|h|cpp|hpp|java|go|rs|sql|properties)$/i;

  // 调试上报：把粘贴/拖放时浏览器给的数据写到面板日志，便于定位
  function uiLog(msg) {
    try {
      fetch("/api/debug/log", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ msg: String(msg) }),
      }).catch(() => {});
    } catch (e) {}
  }

  // 从 file:// URI 或纯路径里取出本地图片路径
  function localImagePath(raw) {
    let t = String(raw || "").trim();
    if (!t) return "";
    t = t.split(/\r?\n/)[0].trim();
    if (t.startsWith("file://")) {
      try { t = decodeURIComponent(t.slice(7)); } catch (e) { t = t.slice(7); }
    }
    if (!t.startsWith("/")) return "";
    return /\.(png|jpe?g|webp|gif|bmp)$/i.test(t) ? t : "";
  }

  // 面板代读回来的 data URL 可能很大（上限 12MB），先缩到长边 1600 / JPEG 0.82，
  // 否则整个会话 JSON 会超过服务端 body 上限、保存直接失败
  async function shrinkDataUrl(url, maxSide = 1600, quality = 0.82) {
    try {
      if (!url || url.length < 200 * 1024) return url;
      const img = new Image();
      await new Promise((res, rej) => { img.onload = res; img.onerror = rej; img.src = url; });
      const scale = Math.min(1, maxSide / Math.max(img.width, img.height));
      if (scale >= 1 && url.length < 400 * 1024) return url;
      const cv = document.createElement("canvas");
      cv.width = Math.max(1, Math.round(img.width * scale));
      cv.height = Math.max(1, Math.round(img.height * scale));
      cv.getContext("2d").drawImage(img, 0, 0, cv.width, cv.height);
      const out = cv.toDataURL("image/jpeg", quality);
      return out.length < url.length ? out : url;
    } catch (e) { return url; }
  }

  // 浏览器读不了 file://，交给面板代读成 data URL
  async function attachFromPath(path) {
    try {
      const r = await fetch("/api/fs/attach?path=" + encodeURIComponent(path));
      const j = await r.json();
      if (!r.ok) throw new Error(j.error || ("HTTP " + r.status));
      const shrunk = await shrinkDataUrl(j.url);
      pendingAtts.push({ kind: "image", url: shrunk, name: j.name });
      renderAttach();
      toast("已附加图片：" + j.name);
    } catch (err) {
      toast("读取图片失败：" + err.message);
    }
  }

  async function addFiles(files) {
    const list = Array.from(files || []);
    if (!list.length) return;
    for (const f of list) {
      if ((f.type || "").startsWith("image/")) {
        const url = await downscale(f);
        if (url) pendingAtts.push({ kind: "image", url: await shrinkDataUrl(url), name: f.name });
        continue;
      }
      const isText = (f.type || "").startsWith("text/") || TEXT_EXT.test(f.name || "");
      if (!isText) { toast("暂不支持这种文件：" + f.name); continue; }
      if (f.size > 400 * 1024) { toast(f.name + " 太大了（上限 400 KB）"); continue; }
      pendingAtts.push({ kind: "text", name: f.name, text: await f.text() });
    }
    renderAttach();
  }

  function visionOk() { return !!cfgVision[modelId]; }

  // ---------------- 工具（照 DSH 分级） ----------------
  let toolCfg = { level: "off", tools: [], workspace: "", max_rounds: 8 };
  async function loadTools() {
    try { toolCfg = await apiGet("/api/tools"); } catch (e) {}
  }
  function toolMeta(name) { return (toolCfg.tools || []).find((t) => t.name === name); }

  // 只有这些工具会碰文件系统；它们才可能触发「工作区外」询问

  // 路径比较统一用 /；Windows 不分大小写，Linux 分
  const IS_WINDOWS = /Windows/i.test(navigator.userAgent || "");
  function normPath(p) {
    let s = String(p || "").replace(/\\/g, "/");
    if (IS_WINDOWS) s = s.toLowerCase();
    return s.replace(/\/+$/, "");
  }

  // 当前会话的工具沙箱根：工作区文件夹优先，没设才回落到控制台的默认值
  function sandboxRoot() {
    const f = ((ws() && ws().folder) || "").trim();
    return f || (toolCfg.workspace || "");
  }

  function outsideWorkspace(p) {
    if (!p) return false;
    const raw = String(p);
    // 相对路径一律视为工作区内（后端会按工作区解析）
    if (!/^([a-zA-Z]:[\\/]|\\\\|\/)/.test(raw)) return false;
    const base = sandboxRoot();
    if (!base) return true;
    const root = normPath(base);
    if (!root) return false;   // 沙箱根就是 "/"：所有绝对路径都在内
    const t = normPath(raw);
    return !(t === root || t.indexOf(root + "/") === 0);
  }

  // ---------------- 信任等级：问不问 / 问多细 / 能连用几步 ----------------
  const TOOL_KIND = {
    list: "read", read: "read", glob: "read", grep: "read",
    write: "write", edit: "write", delete: "delete",
    shell: "exec", web_search: "web", web_fetch: "web",
  };
  const KIND_LABEL = { read: "读取", write: "写入", delete: "删除", exec: "执行命令", web: "联网", other: "其它" };
  const KIND_RISK = { read: "low", write: "mid", delete: "high", exec: "high", web: "mid", other: "mid" };
  const RISK_LABEL = { high: "高危", mid: "中等风险", low: "低风险" };
  const TRUST_LABEL = { conservative: "保守", standard: "标准", lenient: "宽松", custom: "自定义" };
  const ASK_LABEL = { always: "每次都问", kind: "同类问一次", risk: "只问高危", never: "从不询问" };

  function trustPolicy() {
    const c = cardOf(modelId) || {};
    return {
      level: c.trust || "standard",
      ask: c.trust_ask || "kind",
      steps: Math.max(1, Math.min(50, Number(c.trust_steps) || 8)),
    };
  }

  function toolKind(name) { return TOOL_KIND[name] || "other"; }

  function riskOf(name, args) {
    const kind = toolKind(name);
    const a = args || {};
    if (kind === "write" && outsideWorkspace(a.path || a.file || a.dir || a.rel)) return "high";
    return KIND_RISK[kind] || "mid";
  }

  function askedKinds() { return (conv() && conv().trustAsked) || []; }

  function markAsked(kind) {
    const c = conv();
    if (!c) return;
    const list = (c.trustAsked || []).slice();
    if (!list.includes(kind)) list.push(kind);
    c.trustAsked = list;
    save();
  }

  function shouldAsk(name, args) {
    const pol = trustPolicy();
    if (autoApproved(name)) return false;          // 手动永久批准优先
    const kind = toolKind(name);
    // 读取 / 联网不改变本机状态，任何信任等级都不弹窗（信任只决定"写/删/执行"烦不烦）
    if (kind === "read" || kind === "web") return false;
    if (pol.ask === "never") return false;
    if (pol.ask === "always") return true;          // 每次写/删/执行都问
    const key = askKeyFor(name, args);
    if (askedKinds().includes(key)) return false;
    if (pol.ask === "kind") return true;            // 每类第一次（高危单独一类）
    if (pol.ask === "risk") return riskOf(name, args) === "high";
    return false;
  }

  // 高危操作单独记一个 key：工作区外的写、删除、执行命令各自只问一次，
  // 不会因为之前批准过"工作区内写"就把越权写也一起放行
  function askKeyFor(name, args) {
    const kind = toolKind(name);
    return riskOf(name, args) === "high" ? kind + "!" : kind;
  }

  const PERM_RANK = { off: 0, read: 1, write: 2, full: 3 };
  const PERM_LABEL = { off: "关闭", read: "只读", write: "可写", full: "完全" };
  const PERM_DESC = {
    off: "模型收不到任何工具",
    read: "列目录 / 读文件 / 搜索",
    write: "再加写文件、改文件、删除（限工作区）",
    full: "再加执行命令，可访问工作区外",
  };

  function convPerm() {
    const c = conv();
    return (c && c.perm) || toolCfg.level || "off";
  }

  // 每张卡自己的策略：工具上限 / 联网（来自 /api/state 的 models[role]）
  function cardOf(alias) {
    return (modelCatalog || []).find((c) => c.id === alias) || null;
  }
  function cardCeiling() {
    const c = cardOf(modelId);
    // 卡上没写 tools_level 时，用本机上限兜底（不是默认权限 level）
    return (c && c.tools_level) || toolCfg.ceiling || toolCfg.level || "off";
  }
  // 会话里选得再高，也不能越过这张卡的上限
  function effectivePerm() {
    const mine = convPerm();
    const ceil = cardCeiling();
    return (PERM_RANK[mine] <= PERM_RANK[ceil]) ? mine : ceil;
  }

  function permTools() {
    const perm = effectivePerm();
    if (perm === "off") return null;
    const card = cardOf(modelId) || {};
    const list = (toolCfg.tools || []).filter((t) => {
      if (PERM_RANK[t.level] > PERM_RANK[perm]) return false;
      // 联网工具按卡走：卡上没写时面板已经回落到全局默认值
      if ((t.name === "web_search" || t.name === "web_fetch") && card.web === false) return false;
      return true;
    });
    if (!list.length) return null;
    return list.map((t) => ({
      type: "function",
      function: { name: t.name, description: t.desc, parameters: t.parameters || { type: "object", properties: {} } },
    }));
  }

  function updatePermChip() {
    const btn = $("btnPerm");
    if (!btn) return;
    if (!state || !ws()) return;   // 会话还没加载完时别让这里把整页渲染打断
    const perm = effectivePerm();
    const raw = convPerm();
    btn.textContent = "🔒 " + (PERM_LABEL[perm] || "关闭");
    btn.classList.toggle("on", perm !== "off");
    btn.classList.toggle("warn", perm === "full");
    const auto = (conv().autoApprove || []);
    const pol = trustPolicy();
    const clamp = PERM_RANK[raw] > PERM_RANK[perm]
      ? "（这张卡上限 " + (PERM_LABEL[cardCeiling()] || "关闭") + "，已按上限收着）" : "";
    btn.title = "本会话的工具权限：" + (PERM_LABEL[perm] || "关闭") + clamp +
      " · 信任等级：" + (TRUST_LABEL[pol.level] || pol.level) + "（" + (ASK_LABEL[pol.ask] || pol.ask) +
      "，最多 " + pol.steps + " 步）" +
      (auto.length ? " · 自动批准：" + auto.join(" / ") : "") + "（点击修改）";
  }

  function closePermMenu() { const m = $("permMenu"); if (m) m.style.display = "none"; }

  function openPermMenu() {
    const menu = $("permMenu");
    const btn = $("btnPerm");
    menu.innerHTML = "";
    const ceilingRank = Math.min(PERM_RANK[toolCfg.ceiling || "full"] ?? 3,
                                 PERM_RANK[cardCeiling()] ?? 3);
    ["off", "read", "write", "full"].forEach((id) => {
      if (PERM_RANK[id] > ceilingRank) return;
      const it = document.createElement("div");
      it.className = "it" + (convPerm() === id ? " sel" : "");
      it.innerHTML = "<div>" + PERM_LABEL[id] + "</div><small></small>";
      it.querySelector("small").textContent = PERM_DESC[id];
      it.addEventListener("click", async () => {
        closePermMenu();
        if (id === "full") {
          const ok = await dialog({
            title: "开启「完全访问」？",
            body: '<div style="font-size:12.5px;line-height:1.8">' +
                  "这个会话里的模型将可以：<br>" +
                  "· 执行任意 PowerShell 命令<br>" +
                  "· 读写工作区之外的文件<br><br>" +
                  '<span style="color:var(--amber)">只在你自己盯着的时候用，跑完建议调回「只读」。</span></div>',
            ok: "我明白，开启", cancel: "取消", danger: true,
          });
          if (!ok) return;
        }
        conv().perm = id;
        conv().autoApprove = [];
        save();
        updatePermChip();
        toast("本会话权限：" + PERM_LABEL[id]);
      });
      menu.appendChild(it);
    });
    const auto = (conv().autoApprove || []);
    if (auto.length) {
      const sep = document.createElement("div");
      sep.style.cssText = "border-top:1px solid var(--line2);margin:6px 2px";
      menu.appendChild(sep);
      const clr = document.createElement("div");
      clr.className = "it";
      clr.innerHTML = "<div>清除自动批准</div><small></small>";
      clr.querySelector("small").textContent = "当前：" + auto.join(" / ");
      clr.addEventListener("click", () => {
        conv().autoApprove = [];
        save();
        closePermMenu();
        toast("已清除本会话的自动批准");
      });
      menu.appendChild(clr);
    }

    const r = btn.getBoundingClientRect();
    menu.style.display = "block";
    const mw = menu.offsetWidth, mh = menu.offsetHeight;
    menu.style.left = Math.max(8, Math.min(r.left, window.innerWidth - mw - 8)) + "px";
    menu.style.top = Math.max(8, r.top - mh - 8) + "px";
  }

  document.addEventListener("click", (e) => {
    const menu = $("permMenu");
    if (!menu || menu.style.display === "none") return;
    if (menu.contains(e.target) || e.target.id === "btnPerm") return;
    closePermMenu();
  });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") closePermMenu(); });

  async function apiPost(url, body) {
    const r = await fetch(url, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
    });
    let j = null;
    try { j = await r.json(); } catch (e) {}
    if (!r.ok) throw new Error((j && j.error) || ("HTTP " + r.status));
    return j;
  }

  function shortJson(o, max = 200) {
    let t = "";
    try { t = JSON.stringify(o); } catch (e) { t = String(o); }
    return t.length > max ? t.slice(0, max) + "…" : t;
  }

  function approveTool(name, args) {
    const pol = trustPolicy();
    const kind = toolKind(name);
    const risk = riskOf(name, args);
    const kindText = KIND_LABEL[kind] || "工具";
    const outside = risk === "high" && kind === "write";
    const detail = outside
      ? "模型想用 <b>" + esc(name) + "</b> 动<b>工作区之外</b>的内容"
      : "模型想执行一次" + RISK_LABEL[risk] + "的 <b>" + esc(name) + "</b>（" + kindText + "）";
    return new Promise((resolve) => {
      dialog({
        title: RISK_LABEL[risk] + "操作：" + kindText + "（" + name + "）",
        body: '<div style="font-size:12.5px;line-height:1.7">' + detail + "</div>" +
              '<pre style="white-space:pre-wrap;word-break:break-all;background:#0b1018;border:1px solid var(--line2);' +
              'border-radius:8px;padding:10px;font-size:12px;max-height:200px;overflow:auto">' +
              esc(shortJson(args, 1200)) + "</pre>" +
              (pol.ask === "always"
                ? '<label style="display:flex;gap:8px;align-items:center;margin-top:10px;font-size:12px;color:var(--dim);cursor:pointer">' +
                  '<input type="checkbox" id="apRemember" style="width:auto;margin:0"> 本会话内「' + kindText + '」不再询问</label>'
                : '<div class="hintx" style="margin-top:10px">本等级固定：本会话内「' + kindText +
                  '」只问一次，之后同类自动放行（🔒 菜单可清除已记住的批准）</div>') +
              '<div class="hintx">信任等级：' + (TRUST_LABEL[pol.level] || pol.level) +
              " · " + (ASK_LABEL[pol.ask] || pol.ask) + " · 最多 " + pol.steps +
              " 步<br>不是权限——权限决定能不能用，信任等级只决定问不问、能连用几步</div>",
        ok: "允许", cancel: "拒绝", danger: risk === "high",
        onOpen(box, close) {
          const yes = box.querySelector("[data-yes]");
          yes.onclick = () => {
            const rb = box.querySelector("#apRemember");
            close({ ok: true, remember: rb ? !!rb.checked : true });
          };
        },
      }).then((v) => resolve(v));
    });
  }

  function autoApproved(name) {
    const c = conv();
    return ((c && c.autoApprove) || []).includes(name);
  }

  function parseSearchResults(text) {
    const out = [];
    const lines = (text || "").split("\n");
    for (let i = 0; i < lines.length; i++) {
      const m = lines[i].match(/^\s*(\d+)\.\s+(.+)$/);
      if (!m) continue;
      let url = "";
      for (let j = i + 1; j < Math.min(i + 3, lines.length); j++) {
        const t = lines[j].trim();
        if (/^https?:\/\//.test(t)) { url = t; break; }
        if (t && /^\d+\./.test(t)) break;
      }
      if (url) out.push({ title: m[2].trim(), url });
    }
    return out;
  }

  function hostOf(url) {
    try { return new URL(url).hostname.replace(/^www\./, ""); } catch (e) { return ""; }
  }

  // 写/追加成功后，把 tool_call 里的大段正文换成「路径 + 字数」，
  // 否则已落盘的正文会一直占着上下文（每轮重发）。需要引用时用 read 读回。
  const TRIM_KEEP = 400;   // 参数小于这个长度就不动，避免把小写入弄乱
  function trimWrittenArgs(tc, args, result) {
    try {
      if (!tc || !tc.function) return;
      if (tc.function.name !== "write" && tc.function.name !== "edit") return;
      if (!/^已(写入|追加|修改)/.test(result || "")) return;
      const raw = tc.function.arguments || "";
      const content = typeof args.content === "string" ? args.content : "";
      const newText = typeof args.new === "string" ? args.new : "";
      if (content.length < TRIM_KEEP && newText.length < TRIM_KEEP) return;
      const slim = { path: args.path || args.file || "", chars: content.length || newText.length,
                     appended: !!args.append, trimmed: true };
      tc.function.arguments = JSON.stringify(slim);
    } catch (e) {}
  }

  function createdPath(tc, result) {
    const name = tc.function.name;
    if (name !== "write" && name !== "edit") return null;
    const m = /已(?:写入|追加|修改)\s+([^（\n]+)/.exec(result || "");
    if (!m) return null;
    return m[1].trim();
  }

  function traceLabel(tc, result) {
    const name = tc.function.name;
    let args = {};
    try { args = JSON.parse(tc.function.arguments || "{}"); } catch (e) {}
    if (name === "web_search") {
      const items = parseSearchResults(result);
      const hosts = [];
      items.forEach((it) => { const h = hostOf(it.url); if (h && hosts.indexOf(h) < 0) hosts.push(h); });
      return {
        icon: "🔍",
        name: "搜索",
        text: "「" + (args.query || "") + "」",
        meta: items.length + " 条 · " + hosts.slice(0, 3).join(" · ") + (hosts.length > 3 ? " …" : ""),
      };
    }
    if (name === "web_fetch") {
      const h = hostOf(args.url || "");
      return { icon: "🌐", name: "打开网页", text: h || (args.url || ""), meta: "已提取正文" };
    }
    if (name === "list" || name === "glob" || name === "grep" || name === "read") {
      const what = args.path || args.pattern || "";
      return { icon: "📁", name: name, text: what, meta: (result || "").split("\n").length + " 行返回" };
    }
    if (name === "write" || name === "edit" || name === "delete") {
      return { icon: "✏️", name: name, text: args.path || "", meta: "已执行" };
    }
    if (name === "shell") {
      return { icon: "⌘", name: "shell", text: (args.command || "").slice(0, 40), meta: "已执行" };
    }
    return { icon: "🔧", name: name, text: "", meta: "" };
  }

  function revealFile(path) {
    apiPost("/api/reveal", { path })
      .then(() => toast("已在资源管理器打开"))
      .catch((e) => toast("打开失败：" + e.message));
  }

  function renderFilePill(container, item) {
    const row = document.createElement("div");
    row.className = "file-row";
    const pill = document.createElement("div");
    pill.className = "file-pill";
    pill.title = item.path;
    const ic = document.createElement("span"); ic.textContent = "📄";
    const nm = document.createElement("span"); nm.className = "fname"; nm.textContent = item.name;
    const act = document.createElement("span"); act.className = "fact"; act.textContent = "打开所在文件夹";
    pill.appendChild(ic); pill.appendChild(nm); pill.appendChild(act);
    pill.addEventListener("click", () => revealFile(item.path));
    row.appendChild(pill);
    container.appendChild(row);
  }

  function renderTrace(bub, tc, result) {
    const info = traceLabel(tc, result);
    const row = document.createElement("div");
    row.className = "trace-row";
    const box = document.createElement("details");
    box.className = "trace-pill";

    const summary = document.createElement("summary");
    const ic = document.createElement("span"); ic.className = "ticon"; ic.textContent = info.icon;
    const nm = document.createElement("span"); nm.className = "tname"; nm.textContent = info.name;
    const tx = document.createElement("span"); tx.textContent = info.text;
    summary.appendChild(ic); summary.appendChild(nm); summary.appendChild(tx);
    if (info.meta) {
      const mt = document.createElement("span"); mt.className = "tsite"; mt.textContent = info.meta;
      summary.appendChild(mt);
    }
    if (tc.function.name === "web_search") {
      const more = document.createElement("span");
      more.className = "tmore";
      more.textContent = "· 点击看详情";
      summary.appendChild(more);
    }
    box.appendChild(summary);

    // 详情：搜索结果给出「标题 + 可点链接」，其他工具贴原始返回
    const body = document.createElement("div");
    body.className = "trace-body";
    if (tc.function.name === "web_search") {
      const items = parseSearchResults(result);
      if (items.length) {
        items.forEach((it, i) => {
          const line = document.createElement("div");
          line.style.margin = "4px 0";
          const a = document.createElement("a");
          a.href = it.url; a.target = "_blank"; a.rel = "noopener"; a.textContent = it.title;
          const u = document.createElement("div");
          u.textContent = it.url;
          u.style.cssText = "font-size:10px;color:var(--dim2)";
          line.appendChild(a); line.appendChild(u);
          body.appendChild(line);
        });
      } else {
        body.textContent = result || "（无返回）";
      }
    } else {
      body.textContent = result || "（无返回）";
    }
    box.appendChild(body);
    row.appendChild(box);
    $("thread").appendChild(row);
    scrollBottom();
  }

  // 一次流式请求；返回这一轮的文本/思考/tool_calls
  async function streamRound(messages, bub, tools) {
    const r0 = performance.now();     // 只统计这一轮请求，工具往返不摊进来
    const payload = {
      model: modelId,
      messages,
      max_tokens: maxtokFor(modelId),
      stream: true,
      stream_options: { include_usage: true },
    };
    if (tools && tools.length) { payload.tools = tools; payload.tool_choice = "auto"; }

    let answer = "", reasoning = "", finishReason = null, usage = null;
    let think = null, thinkBody = null;
    const calls = [];

    const resp = await fetch(currentBase() + "/v1/chat/completions", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload), signal: ctrl.signal,
    });
    if (!resp.ok || !resp.body) {
      let detail = "HTTP " + resp.status;
      try {
        const txtBody = await resp.text();
        try {
          const jj = JSON.parse(txtBody);
          detail = (jj.error && jj.error.message) || detail;
        } catch (e2) { if (txtBody && txtBody.length < 400) detail = txtBody; }
      } catch (e3) {}
      const err = new Error(detail);
      err.httpStatus = resp.status;
      throw err;
    }

    const reader = resp.body.getReader();
    const dec = new TextDecoder();
    let buf = "";
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += dec.decode(value, { stream: true });
      const lines = buf.split("\n");
      buf = lines.pop();
      for (const raw of lines) {
        const line = raw.trim();
        if (!line.startsWith("data:")) continue;
        const data = line.slice(5).trim();
        if (data === "[DONE]") continue;
        let j; try { j = JSON.parse(data); } catch (e) { continue; }
        if (j.usage) usage = j.usage;
        const choice = (j.choices || [])[0] || {};
        if (choice.finish_reason) finishReason = choice.finish_reason;
        const d = choice.delta || {};

        if (d.tool_calls) {
          for (const tc of d.tool_calls) {
            const i = typeof tc.index === "number" ? tc.index : calls.length;
            if (!calls[i]) calls[i] = { id: "", type: "function", function: { name: "", arguments: "" } };
            if (tc.id) calls[i].id = tc.id;
            if (tc.function) {
              if (tc.function.name) calls[i].function.name += tc.function.name;
              if (tc.function.arguments) calls[i].function.arguments += tc.function.arguments;
            }
          }
        }
        if (d.reasoning_content) {
          reasoning += d.reasoning_content;
          if (!think) {
            const det = document.createElement("details");
            det.className = "think";
            det.innerHTML = '<summary>思考中…</summary><div class="body"></div>';
            bub.appendChild(det);
            think = det; thinkBody = det.querySelector(".body");
          }
          thinkBody.textContent = reasoning;
          scrollBottom();
        }
        if (d.content) {
          answer += d.content;
          bub.innerHTML = (think ? think.outerHTML : "") + md(answer, { noMath: true });
          if (think) {
            think = bub.querySelector("details.think");
            thinkBody = think ? think.querySelector(".body") : null;
            if (thinkBody) thinkBody.textContent = reasoning;
          }
          scrollBottom();
        }
      }
    }
    // 流式结束：先清掉漏出来的标签/前缀，再整段重绘（公式与 Markdown 才排版）
    answer = sanitizeAnswer(answer);
    if (reasoning || answer) {
      bub.innerHTML = (reasoning ? buildThink(reasoning) : "") + md(answer);
      enhanceCode(bub);
    }
    return { answer, reasoning, finishReason, usage, ms: Math.max(1, performance.now() - r0),
             toolCalls: calls.filter(Boolean) };
  }

  async function send(opts) {
    const regen = !!(opts && opts.regen);   // 重新生成：提问已经在会话里了，只重跑这一轮
    const text = regen ? "" : $("input").value.trim();
    const atts = regen ? [] : pendingAtts.slice();
    const imgs = atts.filter((a) => a.kind === "image");
    const txts = atts.filter((a) => a.kind === "text");
    if (busy) return;
    if (!regen && !text && !atts.length) return;
    if (!modelId) { await connect(); if (!modelId) return; }
    // 先上锁再做任何 await：否则 buildSystem/maybeSummarize 期间用户能再发一条，
    // 两个流会互相覆盖 ctrl / streamingConv
    setBusy(true);
    streamingConv = conv().id;
    const myCtrl = new AbortController();
    ctrl = myCtrl;
    if (imgs.length && !visionOk()) {
      toast("当前模型不支持图片：先在控制台打开「视觉投影」并重启该模型");
      return;
    }
    // 会话之前用的是别的模型 → 发送前提醒（取消时输入框内容保持原样）
    {
      const prev = conv().model || lastAssistantModel(conv()) || "";
      if (prev && modelId && prev !== modelId) {
        const go = await dialog({
          title: "这个会话换了模型",
          body: '<div class="dlg-tip">本会话之前使用的是 <b>' + esc(nameFor(prev)) +
                "</b>，当前是 <b>" + esc(nameFor(modelId)) + "</b>。</div>" +
                '<div class="hintx">换模型继续，上下文风格和能力会出现跳跃。' +
                "建议先在控制台把模型换回「" + esc(nameFor(prev)) + "」，或新建一个会话再继续。</div>",
          ok: "我已知晓，继续",
          cancel: "取消",
          danger: false,
        });
        if (!go) return;          // 取消：不发送、不清空输入
      }
    }
    if (!regen) {
      $("input").value = ""; autoGrow(); pendingAtts = []; renderAttach();
      const c0 = conv(); if (c0) c0.draft = "";
    }

    let content = text;
    for (const a of txts) {
      const ext = (a.name.split(".").pop() || "").toLowerCase();
      content += "\n\n【附件：" + a.name + "】\n" + fence(a.text, CODE_LANG[ext] || "");
    }

    const convRef = conv();
    if (!regen) {
      const umsg = { role: "user", content: content };
      if (imgs.length) umsg.images = imgs.map((x) => x.url);
      if (txts.length) umsg.files = txts.map((a) => ({ name: a.name, chars: a.text.length }));
      convRef.messages.push(umsg);
      autoTitle(convRef, text || (txts[0] && txts[0].name) || "图片");
      addRow("user", text, umsg.images, umsg.files);
      if (convRef.messages.length === 1) renderChat();
    }

    if (!convRef.model && modelId) { convRef.model = modelId; save(); }
    let sys = "";
    let summaryText = "";
    try {
      await loadPanelDefaults();
      sys = await buildSystem();
      summaryText = await maybeSummarize(convRef);
    } catch (e) {
      toast("准备请求失败：" + (e && e.message ? e.message : e));
      if (ctrl === myCtrl) { setBusy(false); ctrl = null; }
      return;
    }
    const tools = permTools();

    streamingConv = convRef.id;
    const t0 = performance.now();
    let usage = null, aborted = false;

    try {
      const toolUse = { web_search: 0, web_fetch: 0 };
      toolBudgetLeft = 20000;   // 每轮重置工具输出预算
      const turnMsgs = [];   // 仅本轮请求使用，不写进会话、不显示
      const turnFiles = [];   // 本轮生成的文件，回答后显示气泡
      const WEB_SEARCH_CAP = 3;
      const WEB_FETCH_CAP = 4;
      let nudged = false;
      // 信任等级：步数按「一条用户消息」重置，一次工具调用算一步
      const trust = trustPolicy();
      let stepsLeft = trust.steps;
      let stepsWarned = false;
      let answered = false;

      // 收尾统一走这里：正常最终回答、以及步数用尽后的兜底轮都用它
      const settle = (res, bub) => {
        if (!res.answer && !res.reasoning) {
          bub.innerHTML = '<span style="color:var(--dim2)">（空回复，可能是 max_tokens 太小被思考吃光）</span>';
        }
        if (res.finishReason === "length") {
          const warn = document.createElement("div");
          warn.style.cssText = "color:var(--amber);font-size:11.5px;margin-top:8px";
          warn.textContent = "⚠ 达到 max_tokens 上限被截断（当前 " + maxtokFor(modelId) + "），可在设置里调大";
          bub.appendChild(warn);
        }
        const pTok = res.usage ? (Number(res.usage.prompt_tokens) || 0) : 0;
        const cTok = res.usage ? (Number(res.usage.completion_tokens) || 0) : 0;
        const finalMsg = {
          role: "assistant", content: res.answer, model: modelId,
          meta: { p: pTok, c: cTok, t: pTok + cTok,
                  ms: Math.round(res.ms || 0), at: Date.now() },
        };
        if (res.reasoning) finalMsg.reasoning = capReasoning(res.reasoning);
        if (turnFiles.length) finalMsg.created = turnFiles;
        convRef.messages.push(finalMsg);
        if (turnFiles.length) turnFiles.forEach((f) => renderFilePill($("thread"), f));
        appendMsgMeta(bub, finalMsg.meta, res.answer, true);
        usage = res.usage;
        convRef.ctxUsed = usage
          ? (usage.prompt_tokens || 0) + (usage.completion_tokens || 0)
          : estimateTokens(convRef);
        save();
        answered = true;
      };

      for (let round = 0; round <= trust.steps; round++) {
        // 联网工具用够次数就收走，避免小模型无限搜索
        // 注意：步数用尽也不要收走 tools —— 否则模型会把 <tool_call> 当正文吐出来；
        //       留着工具、在执行前拒绝，能看到「步数已用尽」的干净提示
        let roundTools = tools;
        if (roundTools) {
          roundTools = roundTools.filter((t) => {
            const n = t.function.name;
            if (n === "web_search" && toolUse.web_search >= WEB_SEARCH_CAP) return false;
            if (n === "web_fetch" && toolUse.web_fetch >= WEB_FETCH_CAP) return false;
            return true;
          });
        }
        // 只保留一条 system：部分模板（如 Qwen）只允许 system 出现在第 0 条，
        // 第二条 system 会直接抛 "System message must be at the beginning"
        const sysText = [sys, summaryText ? "【较早对话的摘要】\n" + summaryText : ""]
          .filter(Boolean).join("\n\n");
        const sysParts = sysText ? [{ role: "system", content: sysText }] : [];
        // 提醒必须追加在历史之后（模型才看得到“刚刚超预算了”）；
        // 且 role 用 user：llama.cpp 模板要求 system 只能在最开头，中途插 system 会直接报错
        const msgs = sysParts
          .concat(convRef.messages.map((m) => toApiMessage(m, null)))
          .concat(turnMsgs);
        const bub = addRow("assistant", "", null, null, null, modelId);
        const rowEl = bub.closest(".row");
        const res = await streamRound(msgs, bub, roundTools);

        if (res.toolCalls.length) {
          const asstMsg = { role: "assistant", content: res.answer || "", tool_calls: res.toolCalls,
                            reasoning: capReasoning(res.reasoning), model: modelId };
          convRef.messages.push(asstMsg);
          save();
          for (const tc of res.toolCalls) {
            let args = {};
            try { args = JSON.parse(tc.function.arguments || "{}"); } catch (e) {}
            const meta = toolMeta(tc.function.name);
            let r = null;
            if (!meta) {
              r = { ok: false, error: "未知工具 " + tc.function.name,
                    hint: "可用工具见系统提示词里的 tools 列表" };
            } else if (stepsLeft <= 0) {
              // 信任等级给的步数用完了：不执行，直接把「没步数了」回给模型让它收尾
              r = { ok: false,
                    error: "工具步数已用尽（信任等级：" + (TRUST_LABEL[trust.level] || trust.level)
                           + "，最多 " + trust.steps + " 步）",
                    hint: "直接用已经拿到的信息回答，不要再调用工具" };
            } else {
              stepsLeft -= 1;
              if (shouldAsk(tc.function.name, args)) {
                const ans = await approveTool(tc.function.name, args);
                if (!ans || !ans.ok) {
                  r = { ok: false, error: "用户拒绝执行", hint: "换一种不需要批准的做法，或请用户在弹窗里点允许" };
                } else {
                  // 「同类问一次」「只问高危」的语义：批准过一次就记住这一类
                  if (ans.remember || trust.ask !== "always") markAsked(askKeyFor(tc.function.name, args));
                  try { r = await apiPost("/api/tools/exec", { name: tc.function.name, args, level: effectivePerm(), role: roleOfAlias(modelId), workspace: sandboxRoot() }); }
                  catch (e) { r = { ok: false, error: String(e.message || e) }; }
                }
              } else {
                try { r = await apiPost("/api/tools/exec", { name: tc.function.name, args, level: effectivePerm(), role: roleOfAlias(modelId), workspace: sandboxRoot() }); }
                catch (e) { r = { ok: false, error: String(e.message || e) }; }
              }
            }
            // 失败统一成「❌ 工具 失败：原因 + 提示」，成功保持原样（read/grep 自带行号与路径）
            let out = r && r.ok ? String(r.output || "")
              : ("❌ " + tc.function.name + " 失败：" + ((r && r.error) || "未知错误")
                 + (r && r.hint ? "\n提示：" + r.hint : ""));
            out = clipToolOutput(out);
            renderTrace(bub, tc, out);
            trimWrittenArgs(tc, args, out);   // 正文已落盘，上下文里只留路径和字数
            { const cp = createdPath(tc, out); if (cp) turnFiles.push({ path: cp, name: cp.split(/[\\/]/).pop() }); }
            if (toolUse[tc.function.name] !== undefined) toolUse[tc.function.name] += 1;
            convRef.messages.push({ role: "tool", tool_call_id: tc.id, content: out });
          }
          if (stepsLeft <= 0 && !stepsWarned) {
            stepsWarned = true;
            // 注意：llama.cpp 的 chat template 要求 system 只能出现在最开头，
            // 中途插 role:system 会让模板直接抛 "System message must be at the beginning"，
            // 所以这类提醒一律用 user 角色，并带【系统提醒】前缀
            turnMsgs.push({
              role: "user",
              content: "【系统提醒】工具步数已用尽（信任等级：" + (TRUST_LABEL[trust.level] || trust.level)
                       + "，最多 " + trust.steps + " 步）。不要再调用工具，直接根据已有信息回答用户。",
            });
          }
          if (!nudged && toolUse.web_search >= WEB_SEARCH_CAP) {
            nudged = true;
            turnMsgs.push({
              role: "user",
              content: "【系统提醒】已经检索到足够资料。请直接根据上面的搜索结果回答用户，不要再调用搜索工具；信息不足就说明不足。",
            });
          }
          if (!res.answer && !res.reasoning && rowEl) rowEl.remove();
          save();
          continue;
        }

        // 没有工具调用 → 这就是最终回答
        settle(res, bub);
        break;
      }

      if (!answered && !aborted) {
        // 步数用尽后模型还在调工具：强制一轮「不带工具」的收尾，保证一定有回答
        turnMsgs.push({
          role: "user",
          content: "【系统提醒】工具预算已经用完，这一轮不允许再调用工具。请直接用已经拿到的信息回答用户；信息不足就明说。",
        });
        const sysText2 = [sys, summaryText ? "【较早对话的摘要】\n" + summaryText : ""]
          .filter(Boolean).join("\n\n");
        const sysParts2 = sysText2 ? [{ role: "system", content: sysText2 }] : [];
        const msgs2 = sysParts2
          .concat(convRef.messages.map((m) => toApiMessage(m, null)))
          .concat(turnMsgs);
        const bub2 = addRow("assistant", "", null, null, null, modelId);
        const res2 = await streamRound(msgs2, bub2, null);
        settle(res2, bub2);
      }

      refreshCtx();
    } catch (e) {
      if (e.name === "AbortError") {
        aborted = true;
        const last = $("thread").lastElementChild;
        if (last) last.querySelector(".bub").innerHTML += '<div style="color:var(--amber);font-size:11.5px;margin-top:6px">已停止</div>';
      } else {
        const last = $("thread").lastElementChild;
        if (last) {
          const em = String(e.message || e);
          const truncated = /parse tool call|parse_error|missing closing quote|truncat/i.test(em);
          const hint = truncated
            ? '<div style="color:var(--amber);font-size:11.5px;margin-top:6px">'
              + "看起来是模型输出被截断（单次生成上限 " + maxtokFor(modelId) + " token），工具调用参数不完整。"
              + "可以把任务拆小（例如分章写入），或在设置里调大 max_tokens。</div>"
            : "";
          last.querySelector(".bub").innerHTML =
            '<span style="color:var(--red)">请求失败：' + esc(em.slice(0, 600)) + "</span>" + hint;
        }
      }
    } finally {
      if (ctrl === myCtrl) {
        streamingConv = null;
        setBusy(false);
        ctrl = null;
      }
      if (!aborted) renderConvs();
    }
  }

  function autoGrow() {
    const t = $("input");
    t.style.height = "auto";
    t.style.height = Math.min(180, t.scrollHeight) + "px";
  }

  // ---------------- 事件 ----------------
  function updateToolHint() {
    const on = (toolCfg.tools || []).filter((t) => t.enabled).map((t) => t.name);
    const base = toolCfg.level === "off"
      ? "关闭：新会话默认不带工具"
      : "新会话默认 " + PERM_LABEL[toolCfg.level] + "（" + on.join(" / ") + "）";
    const root = sandboxRoot();
    let hint = base + " · 沙箱根 " + (root || "—");
    if (!((ws() && ws().folder) || "").trim() && toolCfg.workspace_note) {
      hint += "（⚠ " + toolCfg.workspace_note + "）";
    }
    hint += " · 单个会话的权限在输入框左边的 🔒 按钮里改";
    $("toolHint").textContent = hint;
  }
  // 设置弹窗是后来注入的，用事件委托避免绑定时机问题
  document.addEventListener("click", (e) => {
    if (e.target && e.target.id === "btnPerm") {
      const m = $("permMenu");
      if (m && m.style.display === "block") closePermMenu(); else openPermMenu();
    }
  });

  document.addEventListener("change", async (e) => {
    if (!e.target || e.target.id !== "sToolLevel") return;
    try {
      toolCfg = await apiPost("/api/tools/config", { level: e.target.value });
      updateToolHint();
      const hit = (toolCfg.levels || []).find((x) => x.id === toolCfg.level) || {};
      toast("工具权限：" + (hit.label || toolCfg.level));
    } catch (err) {
      toast("设置失败：" + err.message);
      e.target.value = toolCfg.level || "off";
    }
  });
  $("btnSum").addEventListener("click", summarizeNow);
  // 上下文环：点一下弹明细，点别处/按 Esc 关闭
  $("mCtx").addEventListener("click", (ev) => { ev.stopPropagation(); toggleCtxPop(); });
  document.addEventListener("click", (ev) => {
    if (!ev.target.closest || (!ev.target.closest("#ctxPop") && !ev.target.closest("#mCtx"))) closeCtxPop();
  });
  document.addEventListener("keydown", (ev) => { if (ev.key === "Escape") closeCtxPop(); });
  window.addEventListener("resize", () => closeCtxPop());
  $("btnImg").addEventListener("click", () => $("fileImg").click());
  $("fileImg").addEventListener("change", async (e) => {
    await addFiles(e.target.files);
    e.target.value = "";
  });
  // ---- 代码块：手动包裹 + 粘贴自动识别 ----
  function looksLikeCode(text) {
    const raw = text.replace(/\r/g, "");
    const lines = raw.split("\n").filter((l) => l.trim());
    if (!lines.length) return false;
    const symbols = (raw.match(/[(){}\[\];<>=]/g) || []).length;
    const nonspace = raw.replace(/\s/g, "").length || 1;
    if (lines.length === 1 && !(raw.length >= 40 && symbols / nonspace > 0.06)) return false;
    const cjk = (raw.match(/[\u4e00-\u9fff]/g) || []).length;
    if (cjk / nonspace > 0.4) return false;
    const KW = /(^\s*(#include|def |class |function |import |from |package |public |private |return |const |let |var |if |for |while |switch |case |SELECT|INSERT|UPDATE|DELETE|CREATE|<\/?[a-z]+))/i;
    let hit = 0;
    for (const line of lines) {
      const t = line.trim();
      if (KW.test(line)) { hit++; continue; }
      if (/^\s{2,}\S/.test(line)) { hit++; continue; }
      if (/(=>|::|->|==|!=|<=|>=|\+=|\+\+|&&|\|\||\/\/|\/\*|;\s*$|[,{]\s*$)/.test(t)) { hit++; continue; }
      if (/[{}();\[\]]/.test(t) && /[=<>]/.test(t)) hit++;
    }
    return hit / lines.length >= 0.6;
  }

  const CODE_LANG = { py: "python", js: "js", ts: "ts", json: "json", c: "c", h: "c",
    cpp: "cpp", hpp: "cpp", cs: "csharp", java: "java", go: "go", rs: "rust",
    sql: "sql", html: "html", css: "css", ps1: "powershell", sh: "bash", bat: "bat",
    yml: "yaml", yaml: "yaml", ini: "ini", toml: "toml", md: "markdown" };

  function fence(text, lang) {
    const body = text.replace(/```/g, "ʼʼʼ");
    return "```" + (lang || "") + "\n" + body.replace(/\n$/, "") + "\n```";
  }

  function insertAtCursor(text) {
    const t = $("input");
    t.focus();
    let ok = false;
    try { ok = document.execCommand("insertText", false, text); } catch (e) { ok = false; }
    if (!ok) {
      const s0 = t.selectionStart, s1 = t.selectionEnd;
      t.setRangeText(text, s0, s1, "end");
    }
    autoGrow();
  }

  function wrapAsCode() {
    const t = $("input");
    const s0 = t.selectionStart, s1 = t.selectionEnd;
    const sel = t.value.slice(s0, s1);
    if (sel.trim()) {
      t.setRangeText(fence(sel), s0, s1, "end");
      autoGrow();
    } else {
      insertAtCursor("```\n\n```");
      const pos = t.value.lastIndexOf("```");
      t.selectionStart = t.selectionEnd = Math.max(0, pos);
    }
    t.focus();
  }

  $("btnCode").addEventListener("click", wrapAsCode);
  const PAIRS = { "{": "}", "[": "]", "(": ")" };
  function lineIndent(t) {
    const s0 = t.selectionStart;
    const before = t.value.slice(0, s0);
    const line = before.slice(before.lastIndexOf("\n") + 1);
    const m = line.match(/^[ \t]*/);
    return m ? m[0] : "";
  }

  $("input").addEventListener("keydown", (e) => {
    const t = e.target;
    if (e.isComposing) return;
    // Ctrl/Cmd+Enter 发送
    if (e.key === "Enter" && (e.ctrlKey || e.metaKey) && !e.shiftKey) {
      e.preventDefault();
      trySend();
      return;
    }
    if (e.ctrlKey || e.metaKey || e.altKey) return;

    const pos = t.selectionStart, selEnd = t.selectionEnd, val = t.value;

    // Tab 缩进 4 空格
    if (e.key === "Tab") {
      e.preventDefault();
      insertAtCursor("    ");
      return;
    }
    // 空括号对里按退格：一起删掉
    if (e.key === "Backspace" && pos === selEnd && pos > 0) {
      const a = val[pos - 1], b = val[pos];
      if (PAIRS[a] && PAIRS[a] === b) {
        e.preventDefault();
        t.setRangeText("", pos - 1, pos + 1, "end");
        autoGrow();
        return;
      }
    }
    // 输入 { [ ( 自动补全配对
    if (PAIRS[e.key] && pos === selEnd) {
      e.preventDefault();
      insertAtCursor(e.key + PAIRS[e.key]);
      t.selectionStart = t.selectionEnd = pos + 1;
      return;
    }
    // 光标在两括号中间按 Enter → 展开并缩进（VS Code 行为）
    if (e.key === "Enter" && pos === selEnd && pos > 0) {
      const a = val[pos - 1], b = val[pos] || "";
      if (PAIRS[a] && PAIRS[a] === b) {
        e.preventDefault();
        const base = lineIndent(t);
        const inner = base + "    ";
        insertAtCursor("\n" + inner + "\n" + base);
        t.selectionStart = t.selectionEnd = pos + inner.length + 1;
        autoGrow();
        return;
      }
    }
  });

  $("input").addEventListener("paste", async (e) => {
    const cd = e.clipboardData || {};
    try {
      const types = cd.types ? Array.from(cd.types) : [];
      uiLog("paste types=" + JSON.stringify(types) +
            " files=" + (cd.files ? cd.files.length : 0) +
            " uri=" + JSON.stringify((cd.getData && (cd.getData("text/uri-list") || "")) || "").slice(0, 120) +
            " text=" + JSON.stringify(((cd.getData && cd.getData("text")) || "").slice(0, 120)));
    } catch (err) {}
    let files = Array.from(cd.items || [])
      .filter((i) => i.kind === "file" && (i.type || "").startsWith("image/"))
      .map((i) => i.getAsFile())
      .filter(Boolean);
    // GTK/WebKit 里粘贴图片时 items 可能为空，改从 files 取
    if (!files.length && cd.files && cd.files.length) {
      files = Array.from(cd.files).filter((f) => (f.type || "").startsWith("image/"));
    }
    // 有些平台只给 file:// 路径（在文件管理器里复制文件就属于这种）
    if (!files.length) {
      const raw = (cd.getData && (cd.getData("text/uri-list") || cd.getData("text/plain"))) || "";
      let path = localImagePath(raw);
      // 粘贴的是一整段话里夹着图片路径（很常见：先写问题，再粘路径）
      if (!path) {
        const m = /((?:\/[\w\u4e00-\u9fff .()\-]+)+\.(?:png|jpe?g|webp|gif|bmp))/i.exec(raw);
        if (m) {
          path = m[1];
          const rest = raw.replace(m[1], "").trim();
          e.preventDefault();
          if (rest) insertAtCursor(rest);
          await attachFromPath(path);
          return;
        }
      }
      if (path) {
        e.preventDefault();
        await attachFromPath(path);
        return;
      }
    }
    if (files.length) { e.preventDefault(); await addFiles(files); return; }
    const text = (e.clipboardData && e.clipboardData.getData) ? e.clipboardData.getData("text") : "";
    if (text && looksLikeCode(text)) {
      e.preventDefault();
      insertAtCursor(fence(text));
    }
  });
  // 拖放：整个窗口都接受，避免 WebKit 把图片当成链接直接打开
  // 只要拖动里带了东西就阻止默认行为，否则 WebKit 会直接把窗口导航到 file:// 图片
  ["dragenter", "dragover"].forEach((ev) => {
    document.addEventListener(ev, (e) => {
      if (e.dataTransfer) e.preventDefault();
    }, true);
  });
  document.addEventListener("drop", async (e) => {
    const dt = e.dataTransfer;
    if (!dt) return;
    try {
      const types = dt.types ? Array.from(dt.types) : [];
      uiLog("drop types=" + JSON.stringify(types) +
            " files=" + (dt.files ? dt.files.length : 0) +
            " uri=" + JSON.stringify((dt.getData && (dt.getData("text/uri-list") || "")) || "").slice(0, 120));
    } catch (err) {}
    if (dt.files && dt.files.length) {
      e.preventDefault();
      e.stopPropagation();
      await addFiles(dt.files);
      return;
    }
    const uri = (dt.getData && (dt.getData("text/uri-list") || dt.getData("text/plain"))) || "";
    const path = localImagePath(uri);
    if (path) {
      e.preventDefault();
      e.stopPropagation();
      await attachFromPath(path);
    }
  }, true);
  $("btnSend").addEventListener("click", trySend);
  $("btnStop").addEventListener("click", stopStream);
  $("input").addEventListener("keydown", (e) => {
    // Enter = 换行（方便写代码）；Ctrl/Cmd+Enter = 发送
    if (e.key === "Enter" && (e.ctrlKey || e.metaKey) && !e.shiftKey && !e.isComposing) { e.preventDefault(); send(); }
  });
  $("input").addEventListener("input", () => {
    autoGrow();
    // 草稿跟着会话走：实时记到当前会话上，切走/刷新都不会串
    const c = conv();
    if (c) { c.draft = $("input").value; save(); }
  });
  $("model").addEventListener("change", async (e) => {
    const next = e.target.value;
    const prev = conv().model || modelId;
    const ok = await handleModelChange(next);
    if (!ok) e.target.value = prev;      // 取消/未载入 → 下拉回退
  });

  // 切换模型后的统一处理：可载入性检查 → 询问「单纯切换 / AI 间对话」→ 生效
  async function handleModelChange(next) {
    const c = conv();
    const inst = (poolCfg.instances || {})[roleOfAlias(next)] || null;
    const resident = !!(inst && inst.running);
    if (resident) {
      // 常驻实例：base 由 currentBase() 按会话模型现算，这里只换模型
      modelId = next;
      c.model = next;
      save(); renderHeader();
      toast("已切到常驻实例：" + nameFor(next) + "（端口 " + inst.port + "）");
      connect();          // 立刻连到新实例，不用等 8 秒轮询
      return true;
    }
    const loadable = loadedIds.has(next);
    if (!loadable) {
      const go = await dialog({
        title: "这个模型还没载入",
        body: `<div class="dlg-tip">「${esc(nameFor(next))}」目前不在显存里，只有已载入的模型能直接切换。</div>
               <div class="hintx">` +
               (poolCfg.enabled
                 ? "想让它随时可用：去控制台「加载的模型」里给它勾上「常驻」。否则需要把当前模型切成它并重启服务（20~40 秒）。"
                 : "需要打开控制台把当前模型切到它并重启服务（大约 20–40 秒，视模型大小而定）。") +
               `</div>`,
        ok: "打开控制台",
        cancel: "取消",
        danger: false,
      });
      if (go) openConsole();
      return false;
    }

    modelId = next;
    c.model = next;
    save(); renderHeader();
    toast("本会话模型：" + nameFor(next));
    return true;
  }

  // ---------------- 切换模型后的聊天方式 ----------------
  function roleOfAlias(alias) {
    const hit = (modelCatalog || []).find((m) => m.id === alias);
    return hit ? hit.role : "";
  }

  function lastAssistantModel(c) {
    const msgs = (c && c.messages) || [];
    for (let i = msgs.length - 1; i >= 0; i--) {
      if (msgs[i].role === "assistant" && msgs[i].model) return msgs[i].model;
    }
    return "";
  }


  // 打开控制台：外壳内切面板 / 浏览器里开新标签（当前页不动）
  function openConsole() {
    try {
      if (window.__llamaShell) { window.__llamaShell({ type: "open-console" }); return; }
      const wv = window.chrome && window.chrome.webview;
      if (wv) { wv.postMessage(JSON.stringify({ type: "open-console" })); return; }
    } catch (e) { /* 退回浏览器方式 */ }
    window.open("/", "_blank", "noopener");
  }


  async function trySend() {
    if (busy) return;
    const text = $("input").value.trim();
    const hasAtt = pendingAtts.length > 0;
    if (!text && !hasAtt) return;
    await send();
  }

  $("wsNew").addEventListener("click", async () => {
    const box = await dialog({
      title: "新建工作区",
      body: fieldHTML({ id: "nwName", label: "名称", value: "工作区 " + (state.workspaces.length + 1) }) +
            fieldHTML({ id: "nwFolder", label: "文件夹", placeholder: "选择或输入文件夹…", button: { act: "pick", text: "浏览…" } }),
      ok: "创建",
      onOpen(b, close) {
        b.querySelector('[data-act="pick"]').onclick = async () => {
          const p = await pickFolder(b.querySelector("#nwFolder").value.trim());
          if (p) b.querySelector("#nwFolder").value = p;
        };
        b.querySelector("[data-yes]").onclick = () => {
          const name = b.querySelector("#nwName").value.trim() || "工作区";
          const folder = b.querySelector("#nwFolder").value.trim();
          close({ name, folder });
        };
      },
    });
    if (!box) return;
    const w = newWs(box.name, box.folder);
    state.workspaces.push(w);
    state.activeWs = w.id;
    state.activeConv = w.convs[0].id;
    save(); renderAll(); $("input").focus();
  });

  $("convNew").addEventListener("click", () => {
    saveDraft();
    const c = newConv();
    ws().convs.unshift(c);
    state.activeConv = c.id;
    save(); renderAll(); applyDraft(); $("input").focus();
  });

  $("chipFolder").addEventListener("click", async () => {
    const w = ws();
    const box = await dialog({
      title: "工作区文件夹",
      body: fieldHTML({ id: "cfPath", label: "路径", value: w.folder || "", button: { act: "pick", text: "浏览…" } }) +
            `<div class="dlg-tip">会写进系统提示词；勾选「把目录清单放进上下文」后，每次提问都会附上该目录的顶层清单（只读）。</div>`,
      ok: "保存",
      onOpen(b, close) {
        b.querySelector('[data-act="pick"]').onclick = async () => {
          const p = await pickFolder(b.querySelector("#cfPath").value.trim());
          if (p) b.querySelector("#cfPath").value = p;
        };
        b.querySelector("[data-yes]").onclick = () => close({ path: b.querySelector("#cfPath").value.trim() });
      },
    });
    if (!box) return;
    w.folder = box.path; save(); renderHeader(); toast("工作区路径已更新");
  });

  $("chipListing").addEventListener("click", () => {
    const w = ws();
    w.includeListing = !w.includeListing;
    save(); renderHeader();
    toast(w.includeListing ? "已开启：目录清单会进入上下文" : "已关闭目录清单");
  });

  // 设置弹窗
  const setMask = document.createElement("div");
  setMask.className = "dlg-mask";
  setMask.style.display = "none";
  setMask.innerHTML = `<div class="dlg" style="width:560px">
    <div class="dlg-h">设置<span class="spacer"></span><button class="ghost" data-close="1">关闭</button></div>
    <div class="dlg-b">
      <div class="fld"><label>皮肤</label>
        <select id="sSkin">
          <option value="auto">跟随模型（默认）</option>
          <option value="none">默认 · 纯黑</option>
          <option value="deepseek">DeepSeek · 深蓝</option>
          <option value="qwen">Qwen · 天蓝</option>
        </select>
      </div>
      <div class="fld"><label>强调色</label>
        <div class="rowline">
          <input id="sAccent" type="color" style="flex:0 0 60px;width:60px;height:32px;padding:2px;border-radius:6px;cursor:pointer">
          <button id="sAccentAuto">跟随皮肤</button>
          <span class="hintx" style="margin:0" id="accentHint">未自定义</span>
        </div>
      </div>
      <div class="fld"><label>工作区名称（当前）</label><input id="sWsName"></div>
      <div class="fld"><label>工作区文件夹</label>
        <div class="rowline"><input id="sWsFolder"><button data-act="pick">浏览…</button></div></div>
      <label class="dlg-tip" style="display:flex;align-items:center;gap:7px;margin:-4px 0 14px">
        <input type="checkbox" id="sWsListing" style="width:auto"> 把目录清单放进上下文
      </label>
      <div class="fld"><label>系统提示词</label><textarea id="sSystem" rows="3" style="width:100%"></textarea></div>
      <div class="fld"><label id="maxtokLbl">max_tokens</label><input id="sMaxtok" type="number" step="512" min="16" max="16384"></div>
      <label class="dlg-tip" style="display:flex;align-items:center;gap:7px;margin:-4px 0 10px">
        <input type="checkbox" id="sShowSpaces" style="width:auto"> 代码块里用「·」显示空格
      </label>
      <div class="hintx" id="sumHint">—</div>
      <div class="fld"><label>新会话默认工具权限</label>
        <select id="sToolLevel">
          <option value="off">关闭</option>
          <option value="read">只读（列目录 / 读文件 / 搜索）</option>
          <option value="write">工作区可写（+ 写文件 / 改文件 / 删除）</option>
          <option value="full">完全访问（+ 执行命令）</option>
        </select>
      </div>
      <div class="hintx" id="toolHint">—</div>
      <div class="hintx" id="modelPromptHint">—</div>
      <div class="hintx">temperature / top_p / 重复惩罚等采样参数现在按模型存在控制台里；这里只管单次回答的长度上限。</div>
    </div>
    <div class="dlg-f">
      <button class="danger" id="sDelete">删除当前工作区</button><span class="spacer"></span>
      <button id="sReset">恢复默认</button><button class="primary" id="sSave">保存</button>
    </div>
  </div>`;
  document.body.appendChild(setMask);
  const setClose = () => { setMask.style.display = "none"; };
  setMask.querySelector("[data-close]").onclick = setClose;
  setMask.addEventListener("mousedown", (e) => { if (e.target === setMask) setClose(); });
  setMask.querySelector('[data-act="pick"]').onclick = async () => {
    const p = await pickFolder($("sWsFolder").value.trim());
    if (p) $("sWsFolder").value = p;
  };
  document.addEventListener("click", (e) => {
    const fly = $("modelsFlyout");
    if (fly && fly.open && !fly.contains(e.target)) fly.open = false;
  });

  $("openSettings").addEventListener("click", () => { fillSettings(); setMask.style.display = "flex"; });

  // 顶栏「控制台」：外壳内切面板，浏览器里开新标签（当前页不动）
  $("btnConsole").addEventListener("click", openConsole);
  $("sAccent").addEventListener("input", () => {
    accentCustom = true;
    $("accentHint").textContent = "自定义";
    const s = state.settings;
    s.accent = $("sAccent").value;
    syncSkinCfg();
  });
  $("sAccentAuto").onclick = () => {
    accentCustom = false;
    $("accentHint").textContent = "跟随皮肤";
    state.settings.accent = "";
    $("sAccent").value = currentAccent();
    syncSkinCfg();
  };

  $("sSave").onclick = () => {
    const s = state.settings;
    s.system = $("sSystem").value;
    s.showSpaces = $("sShowSpaces").checked;
    s.skin = $("sSkin").value || "auto";
    s.accent = accentCustom ? ($("sAccent").value || "") : "";

    const mt = Math.max(16, Number($("sMaxtok").value) || 4096);
    if (modelId) { s.maxtokFor[modelId] = mt; } else { s.maxtok = mt; }
    const w = ws();
    w.name = ($("sWsName").value || "工作区").trim();
    w.folder = ($("sWsFolder").value || "").trim();
    w.includeListing = $("sWsListing").checked;
    save(); syncSkinCfg(); renderAll(); connect(); setClose();
    toast("设置已保存");
  };
  $("sReset").onclick = () => {
    state.settings = Object.assign({}, DEF_SETTINGS);
    accentCustom = false;
    save(); syncSkinCfg(); fillSettings(); connect(); toast("已恢复默认设置");
  };
  $("sDelete").onclick = async () => {
    const w = ws();
    if (state.workspaces.length <= 1) { toast("至少保留一个工作区"); return; }
    const ok = await confirmDlg("删除工作区", `删除「${w.name}」及其 ${w.convs.length} 个会话？此操作不可撤销。`);
    if (!ok) return;
    state.workspaces = state.workspaces.filter((x) => x.id !== w.id);
    state.activeWs = state.workspaces[0].id;
    state.activeConv = state.workspaces[0].convs[0].id;
    save(); renderAll(); setClose();
  };

  // ---------------- 启动 ----------------
  (async () => {
    state = await loadState();
    // 用上次持久化的信任签名做基线：没变就不要清「已批准」记录
    trustSig = (state.settings && state.settings.trustSig) || "";
    await loadPanelDefaults();
    await loadTools();
    syncSkinCfg();          // 启动时把外观设置交给皮肤引擎
    renderAll();
    applyDraft();          // 恢复上次没发出的草稿（按会话存）
    connect();
    setInterval(() => { if (!busy) connect(); }, 8000);
    // 信任等级/卡设置改了要尽快生效：20s 轮询 + 切回标签页时立刻刷新一次
    setInterval(() => { loadPanelDefaults(); }, 20000);
    window.addEventListener("focus", () => { loadPanelDefaults(); });
    document.addEventListener("visibilitychange", () => {
      if (document.visibilityState === "visible") loadPanelDefaults();
    });
    $("input").focus();
  })();
})();
