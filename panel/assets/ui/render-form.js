// render-form.js —— 控制台模块
// 说明：与同目录模块共享全局作用域（classic script），加载顺序见 HTML。

  function fillForm() {
    const d = state.data;
    if (!d) return;
    const m = d.models[state.selected] || d.models[d.active];
    if (!m) return;
    $("#ngl").value = m.ngl;
    $("#nglRange").value = Math.min(128, m.ngl);
    paintRange();
    $("#ctx").value = m.ctx;
    $("#threads").value = d.settings.threads;
    $("#parallel").value = m.parallel || 1;      // 并发槽按卡
    $("#ctk").value = m.ctk;
    $("#ctv").value = m.ctv;
    $("#fa").checked = m.flash_attn !== undefined ? !!m.flash_attn : !!d.settings.flash_attn;
    $("#faLbl").textContent = $("#fa").checked ? T("开启") : T("关闭");
    const visionAllowed = m.vision_ok;
    $("#vision").disabled = !visionAllowed;
    // 视觉也按卡：卡上写过的直接用，没写过才回落全局/按模型的意愿
    const wantedVision = (m.vision !== undefined) ? !!m.vision
      : ((m.vision_wanted !== undefined) ? !!m.vision_wanted : !!d.settings.vision);
    $("#vision").checked = visionAllowed && wantedVision;
    $("#visionLbl").textContent = $("#vision").checked ? T("开启") : T("关闭");
    $("#visionHint").textContent = visionReasonText(m.vision_reason) || (visionAllowed ? T("可用") : T("当前模型不可用"));
    $("#visionHint").title = m.mmproj ? T("投影文件：{file}", { file: m.mmproj }) : "";
    // MTP：开关 + 草稿文件 + 额外占用提示（一键推荐没算这部分）
    const mtpEl = $("#mtp");
    if (mtpEl) {
      mtpEl.checked = !!m.mtp;
      $("#mtpLbl").textContent = mtpEl.checked ? T("开启") : T("关闭");
      const mtpFile = m.mtp_model || "";
      $("#mtpHint").textContent = mtpFile
        ? (m.mtp_ok ? T("草稿文件：{file}", { file: mtpFile.split(/[\\/]/).pop() }) : T("草稿文件不存在"))
        : (mtpEl.checked ? T("使用模型内置 MTP 头") : T("关闭"));
      $("#mtpHint").title = mtpFile || "";
      if (document.activeElement !== $("#mtpModel")) $("#mtpModel").value = mtpFile;
      if (document.activeElement !== $("#extraArgs")) $("#extraArgs").value = m.extra_args || "";
      const mtpGb = (Number(m.mtp_size) || 0) / 1024 ** 3;
      $("#mtpVramHint").textContent = mtpGb > 0
        ? T("草稿文件额外占约 {gb} GB 显存/内存；一键推荐未计入", { gb: mtpGb.toFixed(2) })
        : T("MTP 会额外占显存/内存（草稿文件大小）；一键推荐未计入");
    }
    const s = m.sampling || d.sampling || {};
    $("#sTemp").value = s.temp ?? "";
    $("#sTopP").value = s.top_p ?? "";
    $("#sTopK").value = s.top_k ?? "";
    $("#sMinP").value = s.min_p ?? "";
    $("#sPres").value = s.presence_penalty ?? "";
    $("#sFreq").value = s.frequency_penalty ?? "";
    $("#sRep").value = s.repeat_penalty ?? "";
    $("#sRepN").value = s.repeat_last_n ?? "";
    $("#sDry").value = s.dry_multiplier ?? "";
    $("#sMaxTok").value = m.max_tokens != null ? m.max_tokens : "";
    const pool = d.pool || {};
    const poolOn = $("#poolOn");
    if (poolOn) {
      poolOn.checked = !!pool.enabled;
      $("#poolLbl").textContent = T("多模型常驻");
      const ch = $("#cardHint");
      if (ch) {
        const pmap = pool.ports || {};
        const list = (pool.models || []).map((r) => r + (pmap[r] ? "@" + pmap[r] : "")).join("、");
        ch.textContent = pool.enabled
          ? T("常驻集合：{list}", { list: (list || T("（未选）")) + (list ? "" : T(" · 端口 {port} 起", { port: pool.port_base || 8081 })) })
          : T("同一时刻只能常驻一个模型");
      }
    }
    const chat = d.chat || {};
    $("#sumOn").checked = !!chat.summarize;
    $("#sumOnLbl").textContent = chat.summarize ? T("开启") : T("关闭");
    $("#sumThreshold").value = Math.round((chat.sum_threshold || 0.5) * 100);
    $("#sumKeep").value = chat.sum_keep || 4;

    const web = d.web || {};
    $("#webEnabled").checked = !!web.enabled;
    $("#webRender").value = web.render || "auto";
    $("#webSiteApi").checked = !!web.site_api;
    $("#webSiteApiLbl").textContent = web.site_api ? T("站点接口") : T("站点接口关");
    $("#webFallbackSearch").checked = !!web.search_fallback;
    $("#webFallbackSearchLbl").textContent = web.search_fallback ? T("搜索兜底") : T("搜索兜底关");
    const wj = $("#webJina"); if (wj) { wj.checked = web.jina !== false; $("#webJinaLbl").textContent = wj.checked ? T("Jina 兜底") : T("Jina 兜底关"); }
    const wp = $("#webProxy"); if (wp) { wp.checked = !!web.use_system_proxy; $("#webProxyLbl").textContent = wp.checked ? T("系统代理") : T("直连"); }
    const wsx = $("#webSearxng"); if (wsx && document.activeElement !== wsx) wsx.value = web.searxng || "";
    const wca = $("#webCustomApi"); if (wca && document.activeElement !== wca) wca.value = web.custom_api || "";
    const we = $("#webEngines");
    if (we) {
      const st = web.engines || {};
      const parts = Object.keys(st).map((k) => {
        const e = st[k] || {};
        let s = k;
        if (e.configured === false) s += T("（未配置）");
        if (e.cooling) s += T("（熔断 {left}s）", { left: e.left });
        if (e.lastError) s += "：" + e.lastError;
        return s;
      });
      we.textContent = T("引擎：{list}", { list: parts.length ? parts.join(" · ") : "—" });
    }
    $("#webLbl").textContent = web.enabled ? T("开启") : T("关闭");
    $("#webHint").textContent = web.enabled
      ? T("搜索 {engine} · 单页 {chars} 字符 · 内网访问已拦截", { engine: web.engine || "bing", chars: web.max_chars || 8000 })
      : T("关闭后模型工具列表里不会出现联网工具");
    $("#sModelPrompt").value = m.system_prompt || "";
    $("#sModelName").value = m.display_name || "";
    const av = $("#sModelAvatar"); if (av) av.src = currentAvatarUrl(m);
    const ah = $("#avatarHint"); if (ah) ah.textContent = m.avatar ? T("自定义头像") : T("默认图标");
    refreshLook(m);
    $("#nameHint").style.color = "";
    $("#nameHint").textContent = m.display_name
      ? T("对话里显示为「{name}」", { name: m.display_name })
      : T("留空则用模型 id（{id}）", { id: (m.alias || m.label) });
    {
      const isLoaded = !!(d.loaded && d.loaded.id === m.alias);
      const loadedLabel = d.loaded ? (d.models[Object.keys(d.models).find((k) => d.models[k].alias === d.loaded.id)] || {}).label || d.loaded.id : T("无");
      $("#promptHint").style.color = isLoaded ? "" : "var(--amber)";
      $("#promptHint").textContent = isLoaded
        ? T("与对话程序设置里的系统提示词叠加；改完自动保存，下一条消息生效")
        : T("这条提示词只给「{label}」用，当前运行的是「{loaded}」，切过去才生效", { label: m.label, loaded: loadedLabel });
    }
    $("#sectHint").textContent = T("写入 [{section}] 段", { section: m.section });
    promptModel = m;
    $("#samplingHint").textContent = T("该模型自己的段");
  }

  let promptTimer = null;

  async function savePrompt(silent) {
    if (!promptModel) return;
    const text = $("#sModelPrompt").value;
    try {
      const r = await fetch("/api/model-prompt", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ role: promptModel.role, text }),
      });
      const j = await r.json();
      if (!r.ok) throw new Error(j.error || ("HTTP " + r.status));
      promptModel.system_prompt = text.trim();
      $("#promptHint").style.color = "";
      $("#promptHint").textContent = T("已保存 · {time}（{size}）", {
        time: new Date().toLocaleTimeString(),
        size: text.trim() ? T("{n} 字", { n: text.trim().length }) : T("已清空"),
      });
    } catch (e) {
      $("#promptHint").style.color = "var(--red)";
      $("#promptHint").textContent = T("保存失败：{msg}", { msg: e.message });
    }
  }

  let nameTimer = null;
  async function saveName(silent) {
    if (!promptModel) return;
    const name = $("#sModelName").value.trim();
    try {
      const r = await fetch("/api/model-name", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ role: promptModel.role, name }),
      });
      const j = await r.json();
      if (!r.ok) throw new Error(j.error || ("HTTP " + r.status));
      promptModel.display_name = name;
      $("#nameHint").style.color = "";
      $("#nameHint").textContent = name
        ? T("已保存 · 对话里显示为「{name}」", { name: name })
        : T("已清空 · 对话里用模型 id（{id}）", { id: (promptModel.alias || promptModel.label) });
    } catch (e) {
      $("#nameHint").style.color = "var(--red)";
      $("#nameHint").textContent = T("保存失败：{msg}", { msg: e.message });
    }
  }

  $("#sModelName").addEventListener("input", () => {
    $("#nameHint").style.color = "var(--amber)";
    $("#nameHint").textContent = T("未保存…（停手一会儿会自动存）");
    clearTimeout(nameTimer);
    nameTimer = setTimeout(() => saveName(true), 800);
  });
  $("#sModelName").addEventListener("blur", () => {
    clearTimeout(nameTimer);
    saveName(true);
  });

  $("#sModelPrompt").addEventListener("input", () => {
    $("#promptHint").style.color = "var(--amber)";
    $("#promptHint").textContent = T("未保存…（停手一会儿会自动存）");
    clearTimeout(promptTimer);
    promptTimer = setTimeout(() => savePrompt(true), 900);
  });
  $("#sModelPrompt").addEventListener("blur", () => {
    clearTimeout(promptTimer);
    savePrompt(true);
  });

  async function saveChatCfg(patch) {
    try {
      const r = await fetch("/api/chat/config", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify(patch),
      });
      const j = await r.json();
      if (!r.ok) throw new Error(j.error || ("HTTP " + r.status));
      state.data.chat = j;
      $("#sumOnLbl").textContent = j.summarize ? T("开启") : T("关闭");
    } catch (err) {
      alert(T("保存失败：{msg}", { msg: err.message }));
    }
  }

  $("#sumOn").addEventListener("change", (e) => saveChatCfg({ summarize: e.target.checked }));
  $("#sumThreshold").addEventListener("change", (e) => saveChatCfg({ sum_threshold: (Number(e.target.value) || 50) / 100 }));
  $("#sumKeep").addEventListener("change", (e) => saveChatCfg({ sum_keep: Number(e.target.value) || 4 }));

  async function saveWeb(patch, revertEl) {
    try {
      const r = await fetch("/api/web/config", {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(patch),
      });
      const j = await r.json();
      if (!r.ok) throw new Error(j.error || ("HTTP " + r.status));
      state.data.web = j;
      $("#webSiteApiLbl").textContent = j.site_api ? T("站点接口") : T("站点接口关");
      $("#webFallbackSearchLbl").textContent = j.search_fallback ? T("搜索兜底") : T("搜索兜底关");
      $("#webRender").value = j.render || "auto";
    } catch (err) {
      alert(T("保存失败：{msg}", { msg: err.message }));
      if (revertEl) revertEl();
    }
  }

  $("#webRender").addEventListener("change", (e) => saveWeb({ render: e.target.value }));
  $("#webSiteApi").addEventListener("change", (e) => {
    const on = e.target.checked;
    saveWeb({ site_api: on }, () => { e.target.checked = !on; });
  });
  $("#webFallbackSearch").addEventListener("change", (e) => {
    const on = e.target.checked;
    saveWeb({ search_fallback: on }, () => { e.target.checked = !on; });
  });
  $("#webJina").addEventListener("change", (e) => {
    const on = e.target.checked;
    $("#webJinaLbl").textContent = on ? T("Jina 兜底") : T("Jina 兜底关");
    saveWeb({ jina: on }, () => { e.target.checked = !on; });
  });
  $("#webProxy").addEventListener("change", (e) => {
    const on = e.target.checked;
    $("#webProxyLbl").textContent = on ? T("系统代理") : T("直连");
    saveWeb({ use_system_proxy: on }, () => { e.target.checked = !on; });
  });
  const wsxEl = $("#webSearxng");
  if (wsxEl) wsxEl.addEventListener("change", (e) => saveWeb({ searxng: e.target.value.trim() }));
  const wcaEl = $("#webCustomApi");
  if (wcaEl) wcaEl.addEventListener("change", (e) => saveWeb({ custom_api: e.target.value.trim() }));

  $("#webEnabled").addEventListener("change", async (e) => {
    const on = e.target.checked;
    try {
      const r = await fetch("/api/web/config", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ enabled: on }),
      });
      const j = await r.json();
      if (!r.ok) throw new Error(j.error || ("HTTP " + r.status));
      state.data.web = j;
      $("#webLbl").textContent = j.enabled ? T("开启") : T("关闭");
      $("#webHint").textContent = j.enabled
        ? T("搜索 {engine} · 单页 {chars} 字符 · 内网访问已拦截", { engine: j.engine || "bing", chars: j.max_chars || 8000 })
        : T("关闭后模型工具列表里不会出现联网工具");
    } catch (err) {
      e.target.checked = !on;
      alert(T("切换失败：{msg}", { msg: err.message }));
    }
  });

  $("#btnSavePrompt").addEventListener("click", () => {
    clearTimeout(promptTimer);
    savePrompt(false);
  });

  function paintRange() {
    const r = $("#nglRange");
    const pct = (Number(r.value) / Number(r.max)) * 100;
    r.style.setProperty("--fill", pct + "%");
  }
