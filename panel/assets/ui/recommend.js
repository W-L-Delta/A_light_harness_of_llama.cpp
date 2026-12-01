// recommend.js —— 控制台模块
// 说明：与同目录模块共享全局作用域（classic script），加载顺序见 HTML。

  // ---------------- 一键推荐（按卡） ----------------
  const recMask = document.createElement("div");
  recMask.className = "rec-mask";
  recMask.innerHTML = '<div class="rec-dlg">'
    + '<div class="rec-h"><span>一键推荐</span><span class="hint" id="recTitle"></span>'
    + '<span class="spacer"></span><button class="ghost" data-rec-close="1">关闭</button></div>'
    + '<div class="rec-b" id="recBody"></div><div class="rec-f" id="recFoot"></div></div>';
  document.body.appendChild(recMask);
  let recData = null;

  const REC_PURPOSES = [["chat", "聊天"], ["code", "代码"], ["longtext", "长文"], ["translate", "翻译"], ["rp", "角色/创意"]];
  const REC_CTX = [8192, 16384, 32768, 65536, 131072];
  const REC_KV = ["auto", "q8_0", "q4_0"];
  const KV_TYPES = ["f16", "bf16", "q8_0", "q5_1", "q5_0", "q4_1", "q4_0", "iq4_nl"];
  const REC_SAMPLING = ["temp", "top_p", "top_k", "min_p", "presence_penalty",
                        "frequency_penalty", "repeat_penalty", "repeat_last_n", "dry_multiplier"];
  let recLast = null;     // 上一次问卷答案，用于「返回修改」

  function recClose() {
    recMask.classList.remove("show");
    recData = null;
  }
  recMask.addEventListener("click", (e) => {
    if (e.target === recMask || e.target.closest("[data-rec-close]")) recClose();
  });

  function recCard() {
    const ms = (state.data && state.data.models) || {};
    return ms[state.selected] || {};
  }

  function recToggleLabel(el) {
    const box = el.closest(".rec-opt");
    if (box) box.classList.toggle("on", !!el.checked);
  }

  function recFormHtml(cur, m) {
    const ctxOpts = REC_CTX.map((v) => '<option value="' + v + '"'
      + (v === cur.ctx_per ? " selected" : "") + ">" + (v / 1024) + "K</option>").join("");
    const sesOpts = [1, 2, 3, 4].map((v) => '<option value="' + v + '"'
      + (v === cur.sessions ? " selected" : "") + ">" + (v === 1 ? "1（单会话）" : v + " 个") + "</option>").join("");
    const toolsOpts = [["off", "关闭"], ["read", "只读"], ["write", "可写"], ["full", "可执行"]]
      .map(([v, l]) => '<option value="' + v + '"' + (v === cur.tools_level ? " selected" : "") + ">" + l + "</option>").join("");
    const purposes = REC_PURPOSES.map(([v, l]) => '<label class="rec-opt' + (cur.purposes.indexOf(v) >= 0 ? " on" : "")
      + '"><input type="checkbox" name="recP" value="' + v + '"' + (cur.purposes.indexOf(v) >= 0 ? " checked" : "")
      + ">" + l + "</label>").join("");
    const vDisabled = !m.vision_ok;
    return '<div class="rec-grid">'
      + '<div class="full"><div class="rec-q">这张卡主要干什么（可多选）</div><div class="rec-opts">' + purposes + "</div></div>"
      + '<div class="full"><div class="rec-q">速度 ↔ 质量：<b id="recQVal">' + cur.quality + "%</b>"
      + '<span class="hint">（往右更准但更吃显存，往左更快）</span></div>'
      + '<input type="range" id="recQuality" min="0" max="100" step="5" value="' + cur.quality + '" style="width:100%"></div>'
      + '<div><div class="rec-q">每个会话上下文</div><select id="recCtx">' + ctxOpts + "</select></div>"
      + '<div><div class="rec-q">同时开几个会话</div><select id="recSessions">' + sesOpts + "</select></div>"
      + '<div><div class="rec-q">显存不够时</div><label class="rec-row"><input type="checkbox" id="recOffload"'
      + (cur.offload ? " checked" : "") + "> 允许溢出到内存（慢一点但跑得起来）</label></div>"
      + '<div><div class="rec-q">能力开关</div><div class="rec-opts">'
      + '<label class="rec-opt' + (cur.vision && !vDisabled ? " on" : "") + '"'
      + (vDisabled ? ' title="' + esc(m.vision_reason || "没有可用投影") + '"' : "")
      + '><input type="checkbox" id="recVision"' + (cur.vision && !vDisabled ? " checked" : "")
      + (vDisabled ? " disabled" : "") + "> 图片</label>"
      + '<label class="rec-opt' + (cur.web ? " on" : "") + '"><input type="checkbox" id="recWeb"'
      + (cur.web ? " checked" : "") + "> 联网</label></div></div>"
      + '<div><div class="rec-q">工具权限上限</div><select id="recTools">' + toolsOpts + "</select></div>"
      + '<div class="full"><details><summary class="rec-q" style="cursor:pointer">高级：KV 量化 / extra_args</summary>'
      + '<div style="display:flex;gap:14px;flex-wrap:wrap;margin-top:8px">'
      + '<label class="rec-row">KV <select id="recKv">' + REC_KV.map((v) => '<option value="' + v + '"'
      + (v === cur.kv ? " selected" : "") + ">" + v + "</option>").join("") + "</select></label>"
      + '<label class="rec-row" style="flex:1">extra_args <input id="recExtra" value="' + esc(cur.extra)
      + '" style="flex:1;min-width:240px"></label></div></details></div>'
      + "</div>";
  }

  function bindRecForm() {
    document.querySelectorAll("#recBody .rec-opt input").forEach((el) => {
      el.addEventListener("change", () => recToggleLabel(el));
    });
    const q = $("#recQuality");
    if (q) q.addEventListener("input", () => { $("#recQVal").textContent = q.value + "%"; });
  }

  // 卡上当前的 ctx 不一定在候选列表里，取「不超过它的最大档」
  function nearestCtx(v) {
    let best = REC_CTX[0];
    REC_CTX.forEach((x) => { if (x <= v) best = x; });
    return best;
  }

  function openRecommend() {
    const m = recCard();
    if (!m || !m.exists) { toast("先选一张有模型文件的卡", true); return; }
    const cur = {
      purposes: ["chat"], quality: 60,
      ctx_per: nearestCtx(Number(m.ctx) || 32768),
      sessions: Math.max(1, Math.min(4, Number(m.parallel) || 1)),
      offload: true, vision: !!m.vision, web: m.web !== false,
      tools_level: m.tools_level || "read", kv: "auto", extra: m.extra_args || "",
    };
    $("#recTitle").textContent = (m.label || state.selected) + "（" + (m.section || state.selected) + "）";
    $("#recBody").innerHTML = recFormHtml(cur, m);
    $("#recFoot").innerHTML = '<span class="hint">只写这张卡，不动别的卡；不会自动重启</span>'
      + '<span class="spacer"></span><button class="btn" id="recNext">生成建议</button>';
    bindRecForm();
    $("#recNext").addEventListener("click", recAsk);
    recMask.classList.add("show");
  }

  function recCollect() {
    const purposes = Array.from(document.querySelectorAll('input[name="recP"]:checked'))
      .map((x) => x.value);
    const visionEl = $("#recVision");
    return {
      purposes: purposes.length ? purposes : ["chat"],
      quality: Number($("#recQuality").value),
      ctx_per: Number($("#recCtx").value),
      sessions: Number($("#recSessions").value),
      offload: $("#recOffload").checked,
      vision: visionEl ? visionEl.checked : false,
      web: $("#recWeb").checked,
      tools_level: $("#recTools").value,
      kv: $("#recKv").value,
      extra: $("#recExtra").value.trim(),
    };
  }

  const REC_SHOW = {
    tools_level: { off: "关闭", read: "只读", write: "可写", full: "可执行" },
    vision: { true: "开", false: "关" },
    web: { true: "开", false: "关" },
    flash_attn: { on: "开", off: "关" },
  };
  function recShow(key, val) {
    const map = REC_SHOW[key];
    return (map && map[val] !== undefined) ? map[val] : String(val);
  }

  function recFieldRow(key, label, kind, val, proposed) {
    // 「当前」列显示现在值；控件用建议值初始化（用户还能改）
    const init = (proposed === undefined || proposed === null || proposed === "") ? val : proposed;
    let ctl;
    if (kind === "number") {
      ctl = '<input type="number" data-rec-key="' + key + '" value="' + esc(init) + '">';
    } else if (kind === "kv") {
      ctl = '<select data-rec-key="' + key + '">' + KV_TYPES.map((t) => '<option' + (t === init ? " selected" : "") + ">" + t + "</option>").join("") + "</select>";
    } else if (kind === "fa") {
      ctl = '<select data-rec-key="' + key + '"><option' + (init !== "off" ? " selected" : "") + ">on</option><option" + (init === "off" ? " selected" : "") + ">off</option></select>";
    } else if (kind === "tools") {
      ctl = '<select data-rec-key="' + key + '">' + [["off", "关闭"], ["read", "只读"], ["write", "可写"], ["full", "可执行"]]
        .map(([v, l]) => '<option value="' + v + '"' + (v === init ? " selected" : "") + ">" + l + "</option>").join("") + "</select>";
    } else if (kind === "bool") {
      ctl = '<label class="rec-row"><input type="checkbox" data-rec-key="' + key + '"'
        + (init === "true" ? " checked" : "") + "> 开</label>";
    } else {
      ctl = '<input type="text" data-rec-key="' + key + '" value="' + esc(init) + '">';
    }
    const changed = String(proposed) !== String(val);
    return "<tr><td>" + label + "</td><td>" + esc(recShow(key, val)) + "</td><td"
      + (changed ? ' style="color:var(--accent)"' : "") + ">" + ctl + "</td></tr>";
  }

  function renderRecPreview(r) {
    const b = r.budget || {};
    const p = r.proposed || {};
    const c = r.current || {};
    const rows = [
      ["n_gpu_layers", "GPU 层数", "number"],
      ["ctx_size", "总上下文", "number"],
      ["parallel", "并发槽", "number"],
      ["cache_type_k", "KV K", "kv"],
      ["cache_type_v", "KV V", "kv"],
      ["flash_attn", "Flash Attn", "fa"],
      ["max_tokens", "max_tokens", "number"],
      ["tools_level", "工具上限", "tools"],
      ["vision", "视觉", "bool"],
      ["web", "联网", "bool"],
    ];
    const table = '<table class="rec-table"><thead><tr><th>项</th><th>当前</th><th>建议（可改）</th></tr></thead><tbody>'
      + rows.map(([k, label, kind]) => recFieldRow(k, label, kind, c[k], p[k])).join("")
      + '<tr class="wide"><td>extra_args</td><td>' + esc(String(c.extra_args || "")) + "</td><td>"
      + '<input type="text" data-rec-key="extra_args" value="' + esc(String(p.extra_args || "")) + '"></td></tr>'
      + "</tbody></table>";
    const sampling = REC_SAMPLING.map((k) => k + " " + (p[k] || "—")).join(" · ");
    const fitsTxt = b.fits ? '<span style="color:#2fbf8f">装得下</span>'
      : '<span style="color:var(--amber)">装不下（会 OOM 或需要降配）</span>';
    const budget = '<div class="rec-budget">'
      + "显存：<b>" + b.vram_total_mb + "</b> MiB 总 · 其它实例占 " + b.vram_others_mb + " · 预留 " + b.reserve_mb
      + " → 可用 <b>" + b.available_mb + "</b> MiB<br>"
      + "本次占用（GPU 侧）：权重 " + b.weights_gpu_mb + "/" + b.weights_mb
      + " + KV " + b.kv_gpu_mb + "/" + b.kv_mb + " + 缓冲 " + b.buffer_mb
      + (b.mmproj_mb ? " + 投影 " + b.mmproj_mb : "") + " = <b>" + b.peak_mb + "</b> MiB → " + fitsTxt
      + (b.gpu_share < 1 ? '<span style="color:var(--dim2)">（GPU 份额 ' + Math.round(b.gpu_share * 100) + "%）</span>" : "")
      + (b.peak_mb > b.available_mb ? '<br><span style="color:var(--amber)">超出 ' + (b.peak_mb - b.available_mb) + " MiB</span>" : "")
      + "<br>预计速度：<b>" + (r.estimate && r.estimate.tps ? r.estimate.tps + " tok/s" : "待实测")
      + "</b>（" + ((r.estimate && r.estimate.tps_src) || "") + "）· 质量档：<b>"
      + ((r.estimate && r.estimate.quality_tier) || "未知") + "</b>（经验值）"
      + "<br><span style=\"color:var(--dim2)\">采样：" + esc(sampling) + "</span>"
      + (r.gguf && r.gguf.ok ? "<br><span style=\"color:var(--dim2)\">GGUF：" + r.gguf.layers + " 层 · "
         + r.gguf.heads + " 头 / KV " + r.gguf.heads_kv + " · 训练上下文 " + r.gguf.ctx_train
         + (r.gguf.experts ? " · 专家 " + r.gguf.experts : "") + "</span>" : "")
      + "</div>";
    const why = (r.reasons || []).length ? '<div class="rec-why">' + r.reasons.map(esc).join("<br>") + "</div>" : "";
    const notes = (r.notes || []).length ? '<div class="rec-notes">' + r.notes.map(esc).join("<br>") + "</div>" : "";
    if (r.gpu_missing) {
      // 探测不到显存：不给建议、不给写入，只解释原因
      $("#recBody").innerHTML = '<div class="rec-notes" style="margin-top:0">'
        + (r.notes || []).map(esc).join("<br>") + "</div>"
        + '<div class="rec-budget" style="margin-top:10px">当前配置保持不变：GPU 层数 '
        + esc(((r.current || {}).n_gpu_layers) || "—") + " · 上下文 " + esc(((r.current || {}).ctx_size) || "—")
        + "</div>";
      $("#recFoot").innerHTML = '<button class="btn ghost" id="recBack">返回修改</button>'
        + '<span class="spacer"></span><span class="hint">没有可写入的建议</span>';
      $("#recBack").addEventListener("click", recBackToForm);
      return;
    }
    $("#recBody").innerHTML = table + budget + why + notes;
    $("#recFoot").innerHTML = '<button class="btn ghost" id="recBack">返回修改</button>'
      + '<span class="spacer"></span>'
      + '<span class="hint">只写配置，不重启</span>'
      + '<button class="primary" id="recApply">写入这张卡</button>';
    $("#recBack").addEventListener("click", recBackToForm);
    $("#recApply").addEventListener("click", recApply);
  }

  function recBackToForm() {
    const cur = recLast || {
      purposes: ["chat"], quality: 60, ctx_per: 32768, sessions: 1, offload: true,
      vision: false, web: false, tools_level: "read", kv: "auto", extra: "",
    };
    $("#recBody").innerHTML = recFormHtml(cur, recCard());
    bindRecForm();
    $("#recFoot").innerHTML = '<span class="hint">只写这张卡，不动别的卡；不会自动重启</span>'
      + '<span class="spacer"></span><button class="btn" id="recNext">生成建议</button>';
    $("#recNext").addEventListener("click", recAsk);
    $("#recTitle").textContent = (recCard().label || state.selected);
  }

  async function recAsk() {
    const answers = recCollect();
    recLast = answers;
    const btn = $("#recNext");
    if (btn) btn.disabled = true;
    try {
      const r = await api("/api/recommend", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ model: state.selected, answers }),
      });
      recData = r;
      renderRecPreview(r);
    } catch (e) {
      toast(e.message, true);
    } finally {
      const b = $("#recNext");
      if (b) b.disabled = false;
    }
  }

  async function recApply() {
    const apply = {};
    document.querySelectorAll("[data-rec-key]").forEach((el) => {
      const k = el.dataset.recKey;
      apply[k] = el.type === "checkbox" ? (el.checked ? "true" : "false") : el.value;
    });
    const proposed = (recData && recData.proposed) || {};
    Object.keys(proposed).forEach((k) => { if (apply[k] === undefined) apply[k] = proposed[k]; });
    try {
      await api("/api/recommend/apply", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ model: state.selected, apply }),
      });
      recClose();
      await refresh();
      if (state.data) fillForm();
      toast("已写入这张卡，点「应用并重启」后生效");
      $("#applyNote").textContent = "一键推荐已写入（未重启）；点「应用并重启」生效";
    } catch (e) {
      toast(e.message, true);
    }
  }

  $("#btnRecommend").addEventListener("click", openRecommend);
