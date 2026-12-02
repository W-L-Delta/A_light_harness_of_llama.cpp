// render.js —— 对话页模块
// 说明：与同目录模块共享全局作用域（classic script），加载顺序见 HTML。

  // ---------------- 渲染 ----------------
  function renderWs() {
    const box = $("wsList");
    box.innerHTML = "";
    state.workspaces.forEach((w) => {
      const el = document.createElement("div");
      el.className = "ws" + (w.id === state.activeWs ? " active" : "");
      el.innerHTML = '<span>▣</span><span class="nm"></span>'
        + '<span class="ren" title="' + I18N.t("重命名工作区") + '">✎</span>'
        + '<span class="del" title="' + I18N.t("删除工作区") + '">×</span>';
      el.querySelector(".nm").textContent = w.name;
      el.title = (w.folder || w.name) + (w.legacy ? I18N.t("（旧路径）") : "");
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
      el.querySelector(".del").addEventListener("click", async (e) => {
        e.stopPropagation();
        const ok = await confirmDlg(I18N.t("删除工作区"), I18N.t("删除「{name}」及其 {n} 个会话？此操作不可撤销。", { name: w.name, n: w.convs.length }));
        if (!ok) return;
        state.workspaces = state.workspaces.filter((x) => x.id !== w.id);
        if (!state.workspaces.length) {
          try { await createWorkspace("默认工作区"); } catch (e) { toast("创建默认工作区失败：" + e.message); }
          return;
        }
        if (!state.workspaces.some((x) => x.id === state.activeWs)) {
          state.activeWs = state.workspaces[0].id;
          state.activeConv = state.workspaces[0].convs[0].id;
        }
        save(); renderAll(); applyDraft();
      });
      box.appendChild(el);
    });
    $("convHead").textContent = I18N.t("会话 · {name}", { name: ws().name });
  }
  async function convActions(c) {
    const action = await dialog({
      title: I18N.t("会话操作"),
      body: `<div class="conv-actions">
        <button class="ghost" data-act="rename">' + I18N.t("重命名") + '</button>
        <button class="ghost" data-act="copy">复制到工作区…</button>
        <button class="ghost" data-act="move">移动到工作区…</button>
      </div><div class="hintx">「${esc(c.title || "新会话")}」</div>`,
      ok: I18N.t("关闭"),
      cancel: I18N.t("取消"),
      onOpen(b, close) {
        b.querySelectorAll("[data-act]").forEach((btn) => {
          btn.onclick = () => close(btn.dataset.act);
        });
      },
    });
    if (action === "rename") return renameConv(c);
    if (action === "copy" || action === "move") return convToWorkspace(c, action);
  }

  async function convToWorkspace(c, mode) {
    const src = ws();
    const targets = state.workspaces.filter((w) => w.id !== src.id);
    if (!targets.length) { toast("只有一个工作区，先在左侧新建一个"); return; }
    const box = await dialog({
      title: I18N.t(mode === "copy" ? "复制到工作区" : "移动到工作区"),
      body: '<div class="fld"><label>目标工作区</label><select id="cvWs">' +
        targets.map((w) => `<option value="${w.id}">${esc(w.name)}${w.legacy ? I18N.t("（旧路径）") : ""}</option>`).join("") +
        '</select></div><div class="hintx">' +
        (mode === "copy" ? "复制会生成一个新会话，原会话保留。" : "移动后原会话从当前工作区移除。") +
        '</div>',
      ok: mode === "copy" ? "复制" : "移动",
    });
    if (!box) return;
    const target = state.workspaces.find((w) => w.id === box.querySelector("#cvWs").value);
    if (!target || target.id === src.id) return;

    if (mode === "copy") {
      const copy = JSON.parse(JSON.stringify(c));
      copy.id = uid();
      copy.title = (c.title || I18N.t("新会话")) + I18N.t("（副本）");
      copy.createdAt = Date.now();
      copy.autoApprove = [];
      copy.trustAsked = [];
      copy.draft = "";
      target.convs.unshift(copy);
      save(); renderAll();
      toast("已复制到「" + target.name + "」");
      return;
    }

    if (target.convs.some((x) => x.id === c.id)) { toast("目标工作区已有同一会话，已取消"); return; }
    if (streamingConv === c.id) stopStream();
    src.convs = src.convs.filter((x) => x.id !== c.id);
    if (!src.convs.length) src.convs.push(newConv());
    target.convs.unshift(c);
    state.activeWs = target.id;
    state.activeConv = c.id;
    save(); renderAll(); applyDraft();
    toast("已移动到「" + target.name + "」");
  }

  async function renameConv(c) {
    const box = await dialog({
      title: I18N.t("重命名会话"),
      body: '<div class="fld"><label>名称</label><input id="rnName" maxlength="60" placeholder="会话名称"></div>' +
            '<div class="hintx">留空则恢复为「新会话」，下次发消息会自动取首条内容命名。</div>',
      ok: I18N.t("保存"),
      onOpen(b, close) {
        const input = b.querySelector("#rnName");
        input.value = c.title === "新会话" ? "" : c.title;
        const submit = () => close({ name: input.value.trim() });
        b.querySelector("[data-yes]").onclick = submit;
        input.addEventListener("keydown", (e) => {
          if (e.key !== "Enter") return;
          if (e.isComposing || e.keyCode === 229) return;   // 输入法候选回车不提交
          e.preventDefault(); submit();
        });
      },
    });
    if (!box) return;
    c.title = box.name || "新会话";
    save(); renderConvs(); renderHeader();
  }

  async function renameWs(w) {
    const box = await dialog({
      title: I18N.t("重命名工作区"),
      body: '<div class="fld"><label>名称</label><input id="rwName" maxlength="40" placeholder="工作区名称"></div>' +
            '<div class="hintx">只改显示名，不影响文件夹路径。</div>',
      ok: "保存",
      onOpen(b, close) {
        const input = b.querySelector("#rwName");
        input.value = w.name;
        const submit = () => close({ name: input.value.trim() });
        b.querySelector("[data-yes]").onclick = submit;
        input.addEventListener("keydown", (e) => {
          if (e.key !== "Enter") return;
          if (e.isComposing || e.keyCode === 229) return;   // 输入法候选回车不提交
          e.preventDefault(); submit();
        });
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
        '<span class="ren" title="' + I18N.t("会话操作（重命名 / 复制 / 移动）") + '">✎</span><span class="del" title="' + I18N.t("删除会话") + '">×</span>';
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
      el.querySelector(".ren").addEventListener("click", (e) => { e.stopPropagation(); convActions(c); });
      el.querySelector(".del").addEventListener("click", async (e) => {
        e.stopPropagation();
        // 先问再停：点「取消」不该把正在输出的流一起中止
        const ok = await confirmDlg(I18N.t("删除会话"), I18N.t("删除「{name}」？此操作不可撤销。", { name: c.title || I18N.t("新会话") }));
        if (!ok) return;
        if (streamingConv === c.id) stopStream();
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
    $("convTitle").textContent = c.title || I18N.t("新会话");
    $("chipFolder").innerHTML = ICON_FOLDER + "<span>" + esc(w.folder || I18N.t("未设置")) + "</span>";
    $("chipFolder").title = (w.folder || I18N.t("未设置")) + (w.legacy ? I18N.t("（旧路径，可在设置里迁移）") : I18N.t("（只读；总工作区在设置里改）"));
    $("chipListing").textContent = I18N.t(w.includeListing ? "清单 开" : "清单 关");
    $("chipListing").classList.toggle("on", !!w.includeListing);
    $("chipListing").title = w.includeListing
      ? I18N.t("sent 时会把该目录的顶层清单放进系统提示词") : I18N.t("点击开关：把目录清单放进上下文");

    // 会话绑定的模型 vs 服务端当前模型
    const sel = $("model");
    const warn = $("modelWarn");
    const bound = c.model || "";
    if (sel && bound) {
      const has = Array.prototype.some.call(sel.options, (o) => o.value === bound);
      if (has && !busy) sel.value = bound;
      if (bound && modelId && bound !== modelId) {
        warn.style.display = "";
        warn.textContent = I18N.t("≠ 原用 {name}", { name: bound });
        warn.title = I18N.t("本会话之前用的是「{prev}」，当前服务端加载的是「{cur}」", { prev: bound, cur: modelId });
      } else {
        warn.style.display = "none";
      }
    } else if (warn) {
      warn.style.display = "none";
    }
    updatePermChip();   // 换模型后工具上限/联网跟着这张卡变
    updateMaxtokInfo();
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
      ? I18N.t("上下文占用：{used} / {limit} tokens（{pct}%）· 点击看明细",
               { used: Math.round(used).toLocaleString(), limit: ctxLimit.toLocaleString(), pct: pct })
      : I18N.t("上下文占用：未知（未连接）");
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

  function modelAvatar(id) {
    if (!id) return "/skins/icons/default.png";
    if (cfgAvatars[id]) return cfgAvatars[id];
    const c = (modelCatalog || []).find((x) => x.id === id);
    const fam = c && c.family;
    return "/skins/icons/" + ((fam === "qwen" || fam === "deepseek") ? fam : "default") + ".png";
  }

  function userAvatar() {
    return (state && state.settings && state.settings.userAvatar) || "/assets/avatars/user.png";
  }

  // 模型 id → 显示名（控制台「显示名」里配的，没配就用 id）
  function nameFor(id) {
    const t = String(id || "").trim();
    if (!t) return "";
    const c = (modelCatalog || []).find((x) => x.id === t);
    return cfgNames[t] || (c && c.label) || t;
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
    const userName = (state && state.settings && state.settings.userName) || "我";
    const label = isUser ? userName : shortModel(model);
    const av = isUser ? userAvatar() : modelAvatar(model);
    row.innerHTML = '<div class="av' + (isUser ? "" : " model") + '" title="'
      + esc(isUser ? userName : (nameFor(model) || "AI") + (model && nameFor(model) !== model ? "（" + model + "）" : ""))
      + '"><img src="' + esc(av) + '" alt=""></div><div class="bub"></div>';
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
      btn.title = I18N.t("复制这段代码");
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
    const ok = await confirmDlg(I18N.t("删除这一轮"), I18N.t("删掉这一轮的提问和回答？此操作不可撤销。"));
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
  function renderAll() { renderWs(); renderConvs(); renderHeader(); renderChat(); fillSettings(); updatePermChip(); refreshCtx(); if (window.I18N) I18N.apply(document); }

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
        o.textContent = (cfgNames[c.id] || c.id) + poolTag + (loaded && !poolCfg.enabled ? "" : (resident ? "" : (poolCfg.enabled ? "" : I18N.t("（未载入）"))));
        o.title = resident ? I18N.t("常驻实例：端口 {port}（切换不用重启）", { port: inst.port })
          : (poolCfg.enabled ? ("未常驻：" + c.id + " —— 去控制台「加载的模型」勾选常驻")
             : (loaded ? I18N.t("已载入：{id}", { id: c.id }) : I18N.t("未载入：{id} —— 需要先在控制台切换", { id: c.id })));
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
      updateMaxtokInfo();
      // 常驻实例知道自己真实的 ctx，比从 /v1/models 猜更准
      const instCtx = ((poolCfg.instances || {})[roleOfAlias(modelId)] || {}).ctx;
      const ctx = instCtx || (cur.meta || {}).n_ctx;
      ctxLimit = ctx ? Number(ctx) : 0;
      refreshCtx();
      $("dot").classList.add("on"); $("stat").textContent = I18N.t("已连接");
      modelMisses = 0;
    } catch (e) {
      $("dot").classList.remove("on"); $("stat").textContent = I18N.t("未连接");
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
