(() => {
  const $ = (s) => document.querySelector(s);
  const state = { data: null, selected: "base", jobTimer: null, pollTimer: null, logTimer: null, busy: false };

  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[c]));

  const fmtGB = (bytes) => bytes ? (bytes / 1073741824).toFixed(2) + " GB" : "—";
  const fmtNum = (n) => (n === null || n === undefined) ? "—" : Number(n).toLocaleString("zh-CN");

  function toast(msg, isError) {
    const el = $("#toast");
    el.textContent = msg;
    el.classList.toggle("err", !!isError);
    el.classList.add("show");
    clearTimeout(el._t);
    el._t = setTimeout(() => el.classList.remove("show"), 3200);
  }

  async function api(path, opts) {
    const res = await fetch(path, opts);
    let body = {};
    try { body = await res.json(); } catch (e) { /* ignore */ }
    if (!res.ok) throw new Error(body.error || (res.status + " " + res.statusText));
    return body;
  }

  function quantOf(file) {
    const m = String(file || "").match(/(IQ\d+_[A-Z]+|Q\d+_[A-Z]+(?:_[A-Z]+)?|Q\d+_\d|int8|fp16|F16)/i);
    return m ? m[1].toUpperCase() : "GGUF";
  }

  // ---------------- 渲染 ----------------
  function renderModels() {
    const d = state.data;
    if (!d) return;
    const box = $("#modelList");
    const sig = Object.keys(d.models).map((k) => [
      d.models[k].role, d.models[k].exists, d.models[k].size, d.models[k].alias,
      d.models[k].ngl, d.models[k].ctx,
      d.loaded && d.loaded.id === d.models[k].alias,
    ].join("|")).join(";");
    if (box.dataset.sig === sig) {
      box.querySelectorAll(".model").forEach((el) => {
        el.classList.toggle("selected", el.dataset.role === state.selected);
      });
      return;
    }
    box.dataset.sig = sig;
    if (!Object.values(d.models).length) {
      box.innerHTML = `<p style="grid-column:1/-1;color:#8a97a8;font-size:12px;margin:0">models 目录里没有可用的 .gguf 模型，放入文件后刷新即可。</p>`;
      return;
    }
    box.innerHTML = Object.values(d.models).map((m) => {
      const running = (d.loaded && d.loaded.id === m.alias);
      // 没配置、或配了但文件不在磁盘上，都当作「空卡槽」展示，
      // 免得新用户看到一堆「文件不存在」的红字像报错
      const isEmpty = !!m.empty || !m.exists;
      const name = isEmpty ? "空卡槽" : m.label;
      const meta = isEmpty
        ? (m.empty
            ? "未配置模型 · 在下方「扫描」列表里选一个 gguf"
            : "原文件不在磁盘上：" + esc(String(m.file || "").split(/[\\/]/).pop()) + " · 重新选一个")
        : fmtGB(m.size) + " · ctx " + fmtNum(m.ctx) + " · ngl " + m.ngl;
      const pool = d.pool || {};
      const inst = (pool.instances || {})[m.role] || null;
      const resident = !!(inst && inst.running);
      const poolOn = !!pool.enabled && !isEmpty;
      const box = poolOn && !isEmpty
        ? `<label class="m-pool" title="勾选后这个模型会一直占着显存"><input type="checkbox" data-pool="${esc(m.role)}"${(pool.models || []).includes(m.role) ? " checked" : ""}><span>常驻</span></label>`
        : "";
      const instMeta = poolOn && inst
        ? (inst.running
            ? ` · 端口 ${inst.port} · 显存 ${Math.round(inst.vram_measured_mb || inst.vram_mb || inst.vram_est_mb || 0)} MiB · 内存 ${Math.round(inst.ram_measured_mb || inst.ram_est_mb || 0)} MiB`
            : (inst.port_busy
                ? ` · 端口 ${inst.port} 被占用${inst.port_owner ? "（" + inst.port_owner + "）" : ""}`
                : ((pool.models || []).includes(m.role) ? ` · 未启动（端口 ${inst.port}）` : "")))
        : "";
      return `<div class="model ${m.role === state.selected ? "selected" : ""} ${isEmpty ? "missing" : ""} ${isEmpty ? "empty-slot" : ""}" data-role="${esc(m.role)}" role="button" tabindex="0">
        ${m.builtin === false ? `<span class="m-del" data-del="${esc(m.role)}" title="删除这张模型卡">×</span>` : ""}
        <div class="m-top">
          <span class="m-name">${(running || resident) ? '<i class="run-dot"></i>' : ""}${esc(name)}</span>
          ${isEmpty ? `<span class="m-slot">${esc(m.role)}</span>` : `<span class="m-badge">${esc(quantOf(m.file))}</span>`}
        </div>
        <div class="m-meta">${running ? '<span class="m-run-txt">运行中</span> · ' : (resident ? '<span class="m-run-txt">常驻中</span> · ' : "")}${meta}</div>
        ${isEmpty ? "" : `<div class="m-alias"><code>${esc(m.alias)}</code><span class="m-copy" data-copy="${esc(m.alias)}">复制</span></div>`}
        ${(box || instMeta) ? `<div class="m-poolrow">${box}${instMeta ? `<span class="m-instmeta">${instMeta.replace(/^ · /, "")}</span>` : ""}</div>` : ""}
      </div>`;
    }).join("");
  }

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
    $("#faLbl").textContent = $("#fa").checked ? "开启" : "关闭";
    const visionAllowed = m.vision_ok;
    $("#vision").disabled = !visionAllowed;
    // 视觉也按卡：卡上写过的直接用，没写过才回落全局/按模型的意愿
    const wantedVision = (m.vision !== undefined) ? !!m.vision
      : ((m.vision_wanted !== undefined) ? !!m.vision_wanted : !!d.settings.vision);
    $("#vision").checked = visionAllowed && wantedVision;
    $("#visionLbl").textContent = $("#vision").checked ? "开启" : "关闭";
    $("#visionHint").textContent = m.vision_reason || (visionAllowed ? "可用" : "当前模型不可用");
    $("#visionHint").title = m.mmproj ? ("投影文件: " + m.mmproj) : "";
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
      $("#poolLbl").textContent = pool.enabled ? "多模型常驻" : "多模型常驻";
      const ch = $("#cardHint");
      if (ch) {
        const pmap = pool.ports || {};
        const list = (pool.models || []).map((r) => r + (pmap[r] ? "@" + pmap[r] : "")).join("、");
        ch.textContent = pool.enabled
          ? ("常驻集合：" + (list || "（未选）") + (list ? "" : " · 端口 " + (pool.port_base || 8081) + " 起"))
          : "同一时刻只能常驻一个模型";
      }
    }
    const chat = d.chat || {};
    $("#sumOn").checked = !!chat.summarize;
    $("#sumOnLbl").textContent = chat.summarize ? "开启" : "关闭";
    $("#sumThreshold").value = Math.round((chat.sum_threshold || 0.5) * 100);
    $("#sumKeep").value = chat.sum_keep || 4;

    const web = d.web || {};
    $("#webEnabled").checked = !!web.enabled;
    $("#webRender").value = web.render || "auto";
    $("#webSiteApi").checked = !!web.site_api;
    $("#webSiteApiLbl").textContent = web.site_api ? "站点接口" : "站点接口关";
    $("#webFallbackSearch").checked = !!web.search_fallback;
    $("#webFallbackSearchLbl").textContent = web.search_fallback ? "搜索兜底" : "搜索兜底关";
    const wj = $("#webJina"); if (wj) { wj.checked = web.jina !== false; $("#webJinaLbl").textContent = wj.checked ? "Jina 兜底" : "Jina 兜底关"; }
    const wp = $("#webProxy"); if (wp) { wp.checked = !!web.use_system_proxy; $("#webProxyLbl").textContent = wp.checked ? "系统代理" : "直连"; }
    const we = $("#webEngines");
    if (we) {
      const st = web.engines || {};
      const parts = Object.keys(st).map((k) => k + (st[k].cooling ? "（熔断 " + st[k].left + "s）" : ""));
      we.textContent = "引擎：" + (parts.length ? parts.join(" · ") : "—");
    }
    $("#webLbl").textContent = web.enabled ? "开启" : "关闭";
    $("#webHint").textContent = web.enabled
      ? "搜索 " + (web.engine || "bing") + " · 单页 " + (web.max_chars || 8000) + " 字符 · 内网访问已拦截"
      : "关闭后模型工具列表里不会出现联网工具";
    $("#sModelPrompt").value = m.system_prompt || "";
    $("#sModelName").value = m.display_name || "";
    $("#nameHint").style.color = "";
    $("#nameHint").textContent = m.display_name
      ? ("对话里显示为「" + m.display_name + "」")
      : "留空则用模型 id（" + (m.alias || m.label) + "）";
    {
      const isLoaded = !!(d.loaded && d.loaded.id === m.alias);
      const loadedLabel = d.loaded ? (d.models[Object.keys(d.models).find((k) => d.models[k].alias === d.loaded.id)] || {}).label || d.loaded.id : "无";
      $("#promptHint").style.color = isLoaded ? "" : "var(--amber)";
      $("#promptHint").textContent = isLoaded
        ? "与对话程序设置里的系统提示词叠加；改完自动保存，下一条消息生效"
        : "这条提示词只给「" + m.label + "」用，当前运行的是「" + loadedLabel + "」，切过去才生效";
    }
    $("#sectHint").textContent = `写入 [${m.section}] 段`;
    promptModel = m;
    $("#samplingHint").textContent = `[${m.section}] 段`;
  }
  let promptModel = null;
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
      $("#promptHint").textContent = "已保存 · " + new Date().toLocaleTimeString() +
        "（" + (text.trim() ? text.trim().length + " 字" : "已清空") + "）";
    } catch (e) {
      $("#promptHint").style.color = "var(--red)";
      $("#promptHint").textContent = "保存失败：" + e.message;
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
        ? ("已保存 · 对话里显示为「" + name + "」")
        : ("已清空 · 对话里用模型 id（" + (promptModel.alias || promptModel.label) + "）");
    } catch (e) {
      $("#nameHint").style.color = "var(--red)";
      $("#nameHint").textContent = "保存失败：" + e.message;
    }
  }
  $("#sModelName").addEventListener("input", () => {
    $("#nameHint").style.color = "var(--amber)";
    $("#nameHint").textContent = "未保存…（停手一会儿会自动存）";
    clearTimeout(nameTimer);
    nameTimer = setTimeout(() => saveName(true), 800);
  });
  $("#sModelName").addEventListener("blur", () => {
    clearTimeout(nameTimer);
    saveName(true);
  });

  $("#sModelPrompt").addEventListener("input", () => {
    $("#promptHint").style.color = "var(--amber)";
    $("#promptHint").textContent = "未保存…（停手一会儿会自动存）";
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
      $("#sumOnLbl").textContent = j.summarize ? "开启" : "关闭";
    } catch (err) {
      alert("保存失败：" + err.message);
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
      $("#webSiteApiLbl").textContent = j.site_api ? "站点接口" : "站点接口关";
      $("#webFallbackSearchLbl").textContent = j.search_fallback ? "搜索兜底" : "搜索兜底关";
      $("#webRender").value = j.render || "auto";
    } catch (err) {
      alert("保存失败：" + err.message);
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
    $("#webJinaLbl").textContent = on ? "Jina 兜底" : "Jina 兜底关";
    saveWeb({ jina: on }, () => { e.target.checked = !on; });
  });
  $("#webProxy").addEventListener("change", (e) => {
    const on = e.target.checked;
    $("#webProxyLbl").textContent = on ? "系统代理" : "直连";
    saveWeb({ use_system_proxy: on }, () => { e.target.checked = !on; });
  });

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
      $("#webLbl").textContent = j.enabled ? "开启" : "关闭";
      $("#webHint").textContent = j.enabled
        ? "搜索 " + (j.engine || "bing") + " · 单页 " + (j.max_chars || 8000) + " 字符 · 内网访问已拦截"
        : "关闭后模型工具列表里不会出现联网工具";
    } catch (err) {
      e.target.checked = !on;
      alert("切换失败：" + err.message);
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

  function renderStatus() {
    const d = state.data;
    if (!d) return;
    const job = d.job || {};
    const busy = !!job.running;
    const poolInfo = d.pool || {};
    const poolInstList = Object.values(poolInfo.instances || {});
    const poolUp = poolInstList.filter((x) => x.running).length;
    const poolMode = !!poolInfo.enabled && poolInstList.length > 0;
    const pill = $("#pill");
    pill.className = "pill";
    if (busy) { pill.classList.add("busy"); pill.textContent = "加载中"; }
    else if (poolMode) {
      // 常驻模式下 8080 本来就是停的，不能用它的 health 判断「运行中」
      pill.classList.add(poolUp ? "on" : "off");
      pill.textContent = poolUp ? ("常驻 " + poolUp + "/" + poolInstList.length) : "常驻：实例未启动";
      pill.title = poolInstList.map((x) => (x.running ? "● " : "○ ") + x.role + " :" + x.port).join("\n");
    }
    else if (d.running) { pill.classList.add("on"); pill.textContent = "运行中"; }
    else { pill.classList.add("off"); pill.textContent = "已停止"; }

    $("#subPath").textContent = d.root;
    $("#footConf").textContent = d.conf;

    const loaded = d.loaded;
    // 状态卡：单模型显示当前模型；多模型常驻显示实例概况
    const poolNow = d.pool || {};
    if (poolNow.enabled) {
      const list = Object.values(poolNow.instances || {});
      const on = list.filter((x) => x.running);
      $("#loadedName").textContent = "多模型常驻";
      $("#loadedAlias").textContent = on.length + "/" + list.length + " 个实例运行中";
      $("#loadedAlias").title = list.map((x) => (x.running ? "● " : "○ ") + x.label + " :" + x.port).join("\n");
    } else {
      const key = loaded
        ? Object.keys(d.models || {}).find((k) => (d.models[k] || {}).alias === loaded.id)
        : "";
      $("#loadedName").textContent = loaded
        ? ((key && d.models[key].label) || loaded.id)
        : (d.running ? "加载中…" : "未运行");
      $("#loadedAlias").textContent = loaded ? loaded.id : "—";
      $("#loadedAlias").title = "";
    }
    $("#fCtx").textContent = loaded && loaded.n_ctx ? fmtNum(loaded.n_ctx) : "—";
    $("#fQuant").textContent = loaded ? `${loaded.ftype || "?"} / ${loaded.n_params ? (loaded.n_params / 1e9).toFixed(2) + "B" : "?"}` : "—";
    $("#fPid").textContent = d.pid || "—";
    $("#fTps").textContent = d.last_eval ? `${d.last_eval.tps} tok/s` : "—";
    $("#uptime").textContent = d.uptime ? "已运行 " + fmtUptime(d.uptime) : "";

    if (d.gpu) {
      const pct = Math.min(100, Math.round(d.gpu.used_mb / d.gpu.total_mb * 100));
      $("#gpuName").textContent = PRIVACY ? "本机 GPU" : d.gpu.name;
      $("#gpuVal").textContent = PRIVACY ? "已隐藏" : `${d.gpu.used_mb} / ${d.gpu.total_mb} MiB (${pct}%)`;
    applyPrivacy();
      const bar = $("#gpuBar");
      const seg = $("#gpuSeg");
      const legend = $("#gpuLegend");
      const poolSeg = (d.pool && d.pool.enabled) ? Object.values(d.pool.instances || {}) : [];
      if (poolSeg.length && seg && legend) {
        // 多模型常驻：按实例画分段（实际显存拿不到时用配置估算）
        const colors = ["#4f9dff", "#2fbf8f", "#e0a33a", "#c76bff", "#ff7b72", "#6bd5e0"];
        bar.style.width = "0%";
        seg.innerHTML = "";
        legend.innerHTML = "";
        legend.style.display = "flex";
        let acc = 0;
        poolSeg.forEach((inst, i) => {
          const mb = inst.vram_measured_mb || inst.vram_mb || inst.vram_est_mb || 0;
          const label = (inst.vram_measured_mb || inst.vram_mb) ? "" : "（估算）";
          // 同内存条：未运行的实例不占显存，只进图例，不进分段
          if (inst.running) {
            const w = Math.min(100 - acc, (mb / d.gpu.total_mb) * 100);
            if (w > 0) {
              const el = document.createElement("i");
              el.style.width = w + "%";
              el.style.background = colors[i % colors.length];
              el.title = inst.label + " · " + Math.round(mb) + " MiB" + label;
              seg.appendChild(el);
              acc += w;
            }
          }
          legend.insertAdjacentHTML("beforeend",
            '<span><b style="background:' + colors[i % colors.length] + '"></b>' +
            esc(inst.label) + " · " + Math.round(mb) + " MiB" + label +
            " · :" + inst.port + (inst.running ? "" : "（未运行）") + "</span>");
        });
        const rest = Math.max(0, 100 - acc);
        legend.insertAdjacentHTML("beforeend",
          '<span><b style="background:#2a3644"></b>其余/空闲 ' + rest.toFixed(0) + '%</span>');
      } else {
        if (seg) seg.innerHTML = "";
        if (legend) { legend.innerHTML = ""; legend.style.display = "none"; }
        bar.style.width = pct + "%";
      }
      bar.className = pct >= 97 ? "crit" : pct >= 88 ? "hot" : "";
    }

    if (d.memory && d.memory.total_gb) {
      const m = d.memory;
      const pct = Math.min(100, m.percent || Math.round((m.used_gb / m.total_gb) * 100));
      $("#ramVal").textContent = PRIVACY ? "已隐藏" : `${m.used_gb} / ${m.total_gb} GB (${pct}%)`;
      const ramSegPool = (d.pool && d.pool.enabled) ? Object.values(d.pool.instances || {}) : [];
      const rseg = $("#ramSeg");
      const rlegend = $("#ramLegend");
      const rb = $("#ramBar");   // 必须在下面的分支之前声明（曾放在后面，常驻分支直接 TDZ 报错）
      if (ramSegPool.length && rseg && rlegend) {
        const colors = ["#4f9dff", "#2fbf8f", "#e0a33a", "#c76bff", "#ff7b72", "#6bd5e0"];
        let racc = 0;
        const totalMb = (m.total_gb || 0) * 1024;
        rseg.innerHTML = ""; rlegend.innerHTML = ""; rlegend.style.display = "flex";
        ramSegPool.forEach((inst, i) => {
          const mb = inst.ram_measured_mb || inst.ram_est_mb || 0;
          // 只有真在跑的实例才画进分段：没启动的不占内存，画进去会把「其余/空闲」压成 0
          if (inst.running) {
            const w = totalMb > 0 ? Math.min(100 - racc, (mb / totalMb) * 100) : 0;
            if (w > 0) {
              const el = document.createElement("i");
              el.style.width = w + "%";
              el.style.background = colors[i % colors.length];
              rseg.appendChild(el);
              racc += w;
            }
          }
          rlegend.insertAdjacentHTML("beforeend",
            '<span><b style="background:' + colors[i % colors.length] + '"></b>' +
            esc(inst.label) + " · " + Math.round(mb) + " MiB" +
            ((inst.ram_measured_mb || inst.ram_mb) ? "" : "（估算）") + " · :" + inst.port +
            (inst.running ? "" : "（未运行）") + "</span>");
        });
        rlegend.insertAdjacentHTML("beforeend",
          '<span><b style="background:#2a3644"></b>其余/空闲 ' + Math.max(0, 100 - racc).toFixed(0) + '%</span>');
        if (rb) rb.style.width = "0%";
      } else {
        if (rseg) rseg.innerHTML = "";
        if (rlegend) { rlegend.innerHTML = ""; rlegend.style.display = "none"; }
      }
      rb.style.width = pct + "%";
      rb.className = pct >= 93 ? "crit" : pct >= 85 ? "hot" : "";
      $("#ramProc").textContent = m.proc_gb ? `llama-server 工作集 ${m.proc_gb} GB` : "";
    }

    // Linux 版：面板由 systemd 守护，不要让用户从页面里关掉
    if (d.platform === "linux") {
      const q = $("#btnQuit");
      if (q) q.style.display = "none";
    }
    const ka = d.keepalive || {};
    const kaKnown = ka.exists === true || ka.exists === false;
    const kaBox = $("#keepalive");
    kaBox.checked = ka.enabled === true;
    kaBox.disabled = !kaKnown || ka.exists === false || ka.readonly === true;
    $("#fKeepalive").textContent = ka.readonly ? (ka.enabled ? "systemd 已启用" : "systemd 未启用")
      : ka.exists === false ? "未注册" : !kaKnown ? "无法查询" : (ka.enabled ? "已启用" : "已关闭");
    $("#fNextRun").textContent = (kaKnown && ka.exists && ka.nextRun) ? ka.nextRun : "—";
    $("#kaWrap").title = ka.exists === false
      ? "计划任务 llama-keepalive 未注册"
      : "保活：每 3 分钟检查一次 llama-server"
        + (ka.lastRun ? "\n上次：" + ka.lastRun : "")
        + (ka.nextRun ? "\n下次：" + ka.nextRun : "");

    const JOB_TEXT = {
      apply: "正在应用并重启…", restart: "正在重启…", stop: "正在停止…",
      "pool-apply": "正在重启常驻实例…", "pool-restart": "正在重启全部常驻实例…",
      "pool-off": "正在恢复单实例 8080…",
    };
    $("#jobState").textContent = busy ? (JOB_TEXT[job.kind] || "处理中…") : (job.started ? (job.ok ? "上次操作成功" : "上次操作失败") : "空闲");
    $("#jobTime").textContent = busy ? job.elapsed + "s" : "";
    if (job.output && job.output.length) {
      $("#jobLog").classList.remove("empty");
      $("#jobLog").textContent = job.output.join("\n");
      $("#jobLog").scrollTop = $("#jobLog").scrollHeight;
    }

    // 常驻模式下「重启/停止」是实例语义，按钮文案跟着变，避免误会成 8080
    const btnRestart = $("#btnRestart"), btnStop = $("#btnStop");
    if (btnRestart) {
      btnRestart.textContent = poolMode ? "重启全部" : "重启";
      btnRestart.title = poolMode ? "逐个重启全部常驻实例（8080 单实例不参与）" : "重启 llama-server";
    }
    if (btnStop) {
      btnStop.textContent = poolMode ? "停止全部" : "停止";
      btnStop.title = poolMode ? "停掉全部常驻实例（常驻集合保留）" : "停止 llama-server";
    }
    ["#btnApply", "#btnRestart", "#btnStop", "#btnTest"].forEach((s) => { $(s).disabled = busy; });

  }


  // ---------------- 扫描 models 目录 ----------------
  let scanCache = null;

  async function doScan() {
    const box = $("#scanBox");
    $("#scanHint").textContent = "扫描中…";
    try {
      const r = await fetch("/api/models/scan", { cache: "no-store" });
      const j = await r.json();
      if (!r.ok) throw new Error(j.error || ("HTTP " + r.status));
      scanCache = j;
      renderScan(j);
      const un = (j.files || []).filter((f) => !f.configured_as).length;
      $("#scanHint").textContent = "扫描到 " + (j.files || []).length + " 个 gguf，其中 " + un + " 个未配置";
    } catch (e) {
      $("#scanHint").style.color = "var(--red)";
      $("#scanHint").textContent = "扫描失败：" + e.message;
    }
  }

  function renderScan(j) {
    const box = $("#scanBox");
    const slots = (j.slots || []).map((s) => `<option value="${esc(s.role)}">${esc(s.label)}</option>`).join("");
    // 只列主模型；投影文件由「新建模型卡」自动配对，不在这里出现
    const files = (j.files || []).filter((f) => !f.mmproj)
      .slice().sort((a, b) => (a.configured_as ? 1 : 0) - (b.configured_as ? 1 : 0) || b.size - a.size);
    if (!files.length) {
      box.innerHTML = '<div class="hint">目录里没有 gguf 文件</div>';
      box.style.display = "";
      return;
    }
    box.innerHTML = files.map((f, i) => {
      const done = !!f.configured_as;
      const tag = `<span class="scan-tag">${esc(f.quant || "?")}</span>`;
      const state = done
        ? `<span class="scan-tag ok">已配置 → ${esc(f.role_label || f.configured_as)}</span>`
        : `<select data-slot="${i}">${slots}</select>
           <button class="btn" data-assign="${i}" data-kind="model">写入配置</button>`;
      return `<div class="scan-row">
        <span class="nm" title="${esc(f.rel)}">${esc(f.rel)}</span>
        ${tag}
        <span class="sz">${(f.size / 1024 ** 3).toFixed(2)} GB</span>
        ${state}
      </div>`;
    }).join("");
    box.style.display = "";
    box.querySelectorAll("[data-assign]").forEach((btn) => {
      btn.onclick = async () => {
        const i = Number(btn.getAttribute("data-assign"));
        const f = files[i];
        const sel = box.querySelector('[data-slot="' + i + '"]');
        const role = sel ? sel.value : "";
        const kind = btn.getAttribute("data-kind");
        btn.disabled = true;
        btn.textContent = "写入中…";
        try {
          const body = { role, rel: f.rel };
          const r = await fetch("/api/models/assign", {
            method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify(body),
          });
          const jr = await r.json();
          if (!r.ok) throw new Error(jr.error || ("HTTP " + r.status));
          scanCache = jr.scan || scanCache;
          renderScan(scanCache);
          $("#scanHint").textContent = f.name + " 已写入配置，重启后生效";
          refresh();
        } catch (e) {
          btn.disabled = false;
          btn.textContent = "失败：" + e.message;
        }
      };
    });
  }

  $("#btnScan").addEventListener("click", doScan);

  // ---------------- 新建模型卡 ----------------
  async function newModelCard() {
    let files = [];
    try {
      const r = await fetch("/api/models/scan", { cache: "no-store" });
      const j = await r.json();
      if (r.ok) files = j.files || [];
    } catch (e) {}
    const models = files.filter((f) => !f.mmproj);
    const mmprojs = files.filter((f) => f.mmproj);

    // 与后端一致的「名字+版本」规范化，用于自动配对投影
    const nrm = (t) => String(t || "").toLowerCase().replace(/[^a-z0-9]+/g, "");
    const baseName = (name) => String(name || "").replace(/\.gguf$/i, "")
      .replace(/[._-]?(I?Q\d[\w]*|F16|F32|BF16|F8|MXFP4)$/i, "");
    const mmMatches = (modelFile, mmFile) => {
      const b = nrm(baseName(modelFile));
      const m = nrm(String(mmFile || "").replace(/mmproj|projector/gi, ""));
      return !!b && !!m && (m.indexOf(b) >= 0 || b.indexOf(m) >= 0);
    };

    const mask = document.createElement("div");
    mask.style.cssText = "position:fixed;inset:0;background:rgba(0,0,0,.6);z-index:100;display:flex;align-items:center;justify-content:center";
    const modelOpts = models.map((f) => `<option value="${esc(f.rel)}">${esc(f.name)} · ${(f.size / 1024 ** 3).toFixed(2)} GB</option>`).join("");
    const mmOpts = ['<option value="">不使用视觉投影</option>']
      .concat(mmprojs.map((f) => `<option value="${esc(f.rel)}">${esc(f.name)}</option>`)).join("");
    mask.innerHTML = `
      <div style="background:#161d27;border:1px solid #2a3644;border-radius:12px;padding:18px;width:560px;max-width:94vw;color:#dbe4ef">
        <div style="font-size:14px;font-weight:600;margin-bottom:12px">新建模型卡</div>
        <div style="display:grid;gap:9px;font-size:12px">
          <label>槽位名（自动小写，空格/点/横线/中文会变成下划线）
            <input id="nmKey" placeholder="例如 qwen3_8b" style="width:100%;margin-top:3px">
          </label>
          <div class="hint" id="nmKeyHint" style="margin:-4px 0 2px"></div>
          <label>显示名（可留空，默认同槽位名）
            <input id="nmLabel" placeholder="例如 千问3.8" style="width:100%;margin-top:3px">
          </label>
          <label>模型文件
            <select id="nmFile" style="width:100%;margin-top:3px">
              ${modelOpts || '<option value="">（没扫描到 gguf，请先点「扫描」或手填路径）</option>'}
            </select>
          </label>
          <label>或手动填路径（相对仓库根，或绝对路径）
            <input id="nmPath" placeholder="models/MyModel-Q4_K_M.gguf" style="width:100%;margin-top:3px">
          </label>
          <label>视觉投影（自动匹配；可手动改，不匹配会警告）
            <select id="nmMmproj" style="width:100%;margin-top:3px">${mmOpts}</select>
          </label>
          <div class="hint" id="nmMmHint" style="margin:-4px 0 2px"></div>
          <div style="display:flex;gap:10px">
            <label style="flex:1">上下文
              <input id="nmCtx" type="number" value="32768" min="1024" step="1024" style="width:100%;margin-top:3px">
            </label>
            <label style="flex:1">GPU 层数
              <input id="nmNgl" type="number" value="99" min="0" max="256" style="width:100%;margin-top:3px">
            </label>
          </div>
          <label>模型信任等级
            <select id="nmTrust" style="width:100%;margin-top:3px">
              <option value="conservative">保守 · 每次必问，最多 3 步</option>
              <option value="standard">标准 · 同类问一次，最多 8 步</option>
              <option value="lenient">宽松 · 只问高危，最多 15 步</option>
              <option value="custom">自定义</option>
            </select>
          </label>
          <div class="hint" id="nmTrustAuto" style="margin:-4px 0 2px"></div>
          <div id="nmTrustCustom" style="display:none;gap:8px;align-items:center">
            <select id="nmTrustAsk" style="flex:1">
              <option value="always">每次都问</option>
              <option value="kind">同类问一次</option>
              <option value="risk">只问高危</option>
              <option value="never">从不询问</option>
            </select>
            <input id="nmTrustSteps" type="number" min="1" max="50" value="8" style="width:90px">
          </div>
          <div class="hint" id="nmTrustHint" style="margin:-4px 0 2px"></div>
        </div>
        <div style="display:flex;justify-content:flex-end;gap:10px;margin-top:16px">
          <button class="btn ghost" id="nmCancel" type="button">取消</button>
          <button class="btn" id="nmOk" type="button">创建</button>
        </div>
        <div class="hint" id="nmHint" style="margin-top:8px"></div>
      </div>`;
    document.body.appendChild(mask);

    const keyInput = mask.querySelector("#nmKey");
    const labelInput = mask.querySelector("#nmLabel");
    const fileSel = mask.querySelector("#nmFile");
    const pathInput = mask.querySelector("#nmPath");
    const mmSel = mask.querySelector("#nmMmproj");
    const keyHint = mask.querySelector("#nmKeyHint");
    const mmHint = mask.querySelector("#nmMmHint");

    // 只替换非法字符，不删除尾随字符（否则刚敲的空格/点会立刻消失）
    const softSlug = (t) => String(t || "").toLowerCase().replace(/[^a-z0-9_]+/g, "_");
    const hardSlug = (t) => softSlug(t).replace(/_+/g, "_").replace(/^_|_$/g, "").slice(0, 32);

    const currentModel = () => pathInput.value.trim() || fileSel.value || "";

    const syncKeyHint = () => {
      const v = keyInput.value.trim();
      const ok = /^[a-z0-9_]{2,32}$/.test(v);
      keyHint.style.color = ok ? "" : "var(--amber)";
      keyHint.textContent = ok ? ("将使用槽位名：" + v)
        : "槽位名最终只能用 a-z、0-9、下划线，2-32 字符（首尾下划线会被去掉）";
    };

    const autoPickMm = () => {
      const mf = currentModel();
      if (!mf) return;
      const hit = mmprojs.find((f) => mmMatches(mf, f.name));
      mmSel.value = hit ? hit.rel : "";
      syncMmHint();
    };

    const syncMmHint = () => {
      const mf = currentModel();
      const mm = mmSel.value;
      if (!mm) {
        mmHint.style.color = "";
        mmHint.textContent = "未选择投影：这个槽位不能开视觉";
        return;
      }
      const mmFile = (mmprojs.find((f) => f.rel === mm) || {}).name || mm;
      if (mf && !mmMatches(mf, mmFile || mm)) {
        mmHint.style.color = "var(--red)";
        mmHint.textContent = "⚠ 该投影与模型名不匹配，加载很可能失败（确认后仍会写入）";
      } else {
        mmHint.style.color = "var(--green)";
        mmHint.textContent = "✓ 与模型名匹配";
      }
    };

    keyInput.addEventListener("input", () => {
      const pos = keyInput.selectionStart;
      const v = softSlug(keyInput.value);
      if (v !== keyInput.value) {
        keyInput.value = v;
        try { keyInput.setSelectionRange(pos, pos); } catch (e) {}
      }
      syncKeyHint();
    });
    labelInput.addEventListener("input", () => {
      if (!keyInput.value.trim()) { keyInput.value = softSlug(labelInput.value); syncKeyHint(); }
    });
    fileSel.addEventListener("change", () => { pathInput.value = ""; autoPickMm(); syncTrust(); });
    pathInput.addEventListener("change", () => { autoPickMm(); syncTrust(); });
    mmSel.addEventListener("change", syncMmHint);

    // ---- 信任等级：按模型能力自动填充，改了就警告 ----
    const trustSel = mask.querySelector("#nmTrust");
    const trustAutoEl = mask.querySelector("#nmTrustAuto");
    const trustHint = mask.querySelector("#nmTrustHint");
    const trustCustomEl = mask.querySelector("#nmTrustCustom");
    const trustAskEl = mask.querySelector("#nmTrustAsk");
    const trustStepsEl = mask.querySelector("#nmTrustSteps");
    let autoTrust = "standard", autoInfo = null, trustTouched = false;

    const syncTrustHint = () => {
      const cur = trustSel.value;
      trustCustomEl.style.display = cur === "custom" ? "flex" : "none";
      if (autoInfo) {
        trustAutoEl.innerHTML = "自动判定：<b>" + esc(autoInfo.label || autoInfo.level) + "</b>（"
          + esc((autoInfo.reasons || []).join(" · ")) + "）"
          + (autoInfo.lenient_ok ? "<br>这个模型能力足以用「宽松」，但宽松等于基本不设防。" : "");
      } else {
        trustAutoEl.textContent = "";
      }
      if (cur !== autoTrust) {
        trustHint.style.color = "var(--amber)";
        trustHint.textContent = "⚠ 已偏离自动判定（" + (TRUST_META[autoTrust] || {}).label + "）："
          + (TRUST_META[cur] || {}).desc;
      } else {
        trustHint.style.color = "";
        trustHint.textContent = "";
      }
    };

    const syncTrust = async () => {
      const f = currentModel();
      if (!f) return;
      try {
        const r = await fetch("/api/trust/suggest?file=" + encodeURIComponent(f), { cache: "no-store" });
        const j = await r.json();
        if (!r.ok) return;
        autoInfo = j;
        autoTrust = j.level;
        if (!trustTouched) trustSel.value = j.level;
        syncTrustHint();
      } catch (e) { /* 判定失败就用默认 */ }
    };

    trustSel.addEventListener("change", () => {
      const v = trustSel.value;
      if (v !== autoTrust) {
        const wider = (TRUST_RANK[v] || 0) > (TRUST_RANK[autoTrust] || 0) || v === "custom";
        const msg = wider
          ? "自动判定是「" + (TRUST_META[autoTrust] || {}).label + "」，你要改成「" + (TRUST_META[v] || {}).label
            + "」。\n\n" + (TRUST_META[v] || {}).desc
            + "\n\n放宽后模型连续误操作的机会会变大（尤其小模型/工具调用不稳的）。确定改吗？"
          : "自动判定是「" + (TRUST_META[autoTrust] || {}).label + "」，收紧成「" + (TRUST_META[v] || {}).label
            + "」：\n\n" + (TRUST_META[v] || {}).desc + "\n\n会更频繁打断你。确定改吗？";
        if (!confirm(msg)) {
          trustSel.value = autoTrust;
          syncTrustHint();
          return;
        }
      }
      trustTouched = true;
      syncTrustHint();
    });

    const close = () => mask.remove();
    mask.querySelector("#nmCancel").onclick = close;
    mask.addEventListener("mousedown", (e) => { if (e.target === mask) close(); });
    mask.querySelector("#nmOk").onclick = async () => {
      const key = hardSlug(keyInput.value);
      const label = labelInput.value.trim();
      const file = currentModel();
      const hint = mask.querySelector("#nmHint");
      if (!/^[a-z0-9_]{2,32}$/.test(key)) { hint.style.color = "var(--red)"; hint.textContent = "槽位名不合法"; return; }
      if (!file) { hint.style.color = "var(--red)"; hint.textContent = "请选择或填写模型文件"; return; }
      const mmFile = (mmprojs.find((f) => f.rel === mmSel.value) || {}).name || "";
      if (mmSel.value && !mmMatches(file, mmFile || mmSel.value)) {
        if (!confirm("这个视觉投影和模型名对不上，加载大概率会失败。\n确定还要这样配置吗？")) return;
      }
      hint.style.color = "var(--dim)"; hint.textContent = "创建中…";
      try {
        const r = await fetch("/api/models/new", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ key, label, file, mmproj: mmSel.value,
            ctx: Number(mask.querySelector("#nmCtx").value) || 32768,
            ngl: Number(mask.querySelector("#nmNgl").value) || 99,
            trust: trustSel.value,
            trust_ask: trustAskEl.value,
            trust_steps: Number(trustStepsEl.value) || 8 }),
        });
        const j = await r.json();
        if (!r.ok) throw new Error(j.error || ("HTTP " + r.status));
        close();
        setTimeout(() => location.reload(), 400);
      } catch (e) {
        hint.style.color = "var(--red)";
        hint.textContent = "失败：" + e.message;
      }
    };

    syncKeyHint();
    autoPickMm();
    syncTrust();
  }

  document.addEventListener("click", async (e) => {
    const del = e.target.closest("[data-del]");
    if (!del) return;
    e.preventDefault();
    e.stopPropagation();
    const role = del.getAttribute("data-del");
    if (!confirm("删除模型卡「" + role + "」？\n只删除配置项，不会删模型文件。")) return;
    try {
      const r = await fetch("/api/models/remove", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ key: role }),
      });
      const j = await r.json();
      if (!r.ok) throw new Error(j.error || ("HTTP " + r.status));
      setTimeout(() => location.reload(), 300);
    } catch (err) {
      alert("删除失败：" + err.message);
    }
  });

  $("#btnNewModel").addEventListener("click", newModelCard);

  function fmtUptime(sec) {
    if (sec < 60) return sec + " 秒";
    if (sec < 3600) return Math.floor(sec / 60) + " 分钟";
    const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60);
    return h + " 小时 " + m + " 分";
  }

  // 隐私模式（截图分享用）：地址加 ?privacy=1
  const PRIVACY = (() => {
    try { return new URLSearchParams(location.search).get("privacy") === "1"; } catch (e) { return false; }
  })();
  function applyPrivacy() {
    if (!PRIVACY) return;
    const set = (sel, txt) => { const el = document.querySelector(sel); if (el) el.textContent = txt; };
    const hide = (sel) => { const el = document.querySelector(sel); if (el) el.style.visibility = "hidden"; };
    set("#subPath", "—");
    set("#gpuName", "本机 GPU");
    set("#gpuVal", "已隐藏");
    set("#ramVal", "已隐藏");
    set("#ramProc", "");
    document.querySelectorAll(".hint").forEach((el) => {
      if (/rtx|geforce|gtx|radeon/i.test(el.textContent || "")) el.textContent = "";
    });
    set("#fPid", "—");
    set("#fTps", "—");
    // 进程号、上次生成速度也属于本机数据
    document.querySelectorAll(".metric .v, .kv .v").forEach((el) => {
      if (/^\d+$/.test((el.textContent || "").trim())) el.textContent = "—";
    });
    document.querySelectorAll("textarea,input").forEach((el) => {
      if (el.id === "sModelPrompt" && el.value) { el.value = "（隐私模式已隐藏）"; }
    });
  }

  async function refresh() {
    try {
      const d = await api("/api/state");
      const first = !state.data;
      state.data = d;
      if (first) {
        state.selected = d.active;
        fillForm();
        renderLogs();
      }
      renderModels();
      renderStatus();
      renderTrust();
    } catch (e) {
      toast("无法连接面板后端: " + e.message, true);
    }
  }

  // ---------------- 动作 ----------------
  function watchJob() {
    clearInterval(state.jobTimer);
    state.jobTimer = setInterval(async () => {
      try {
        const job = await api("/api/job");
        if (state.data) { state.data.job = job; renderStatus(); }
        if (!job.running) {
          clearInterval(state.jobTimer);
          await refresh();
          const doneText = {
            apply: "模型已切换/参数已生效",
            restart: "服务已重启",
            stop: "服务已停止",
            "pool-apply": "常驻实例参数已生效",
            "pool-restart": "常驻实例已重启",
            "pool-off": "已恢复单实例 8080",
          }[job.kind] || "操作完成";
          if (job.ok) toast("完成：" + doneText);
          else toast("启动失败，请查看下方日志", true);
        }
      } catch (e) { /* 轮询失败忽略 */ }
    }, 900);
  }

  async function doApply() {
    const payload = {
      model: state.selected,
      ngl: Number($("#ngl").value),
      ctx: Number($("#ctx").value),
      threads: Number($("#threads").value),
      parallel: Number($("#parallel").value),
      ctk: $("#ctk").value,
      ctv: $("#ctv").value,
      flash_attn: $("#fa").checked,
      vision: $("#vision").checked,
      temp: $("#sTemp").value,
      top_p: $("#sTopP").value,
      top_k: $("#sTopK").value,
      min_p: $("#sMinP").value,
      presence_penalty: $("#sPres").value,
      frequency_penalty: $("#sFreq").value,
      repeat_penalty: $("#sRep").value,
      repeat_last_n: $("#sRepN").value,
      dry_multiplier: $("#sDry").value,
      max_tokens: $("#sMaxTok").value,
    };
    const d = state.data || {};
    const pool = d.pool || {};
    const inst = (pool.instances || {})[state.selected] || null;
    const inPool = !!(pool.models || []).includes(state.selected);
    const poolMode = !!pool.enabled && (pool.models || []).length > 0;
    let tip;
    if (poolMode) {
      const where = inPool
        ? ("常驻实例 :" + (inst ? inst.port : "?") + (inst && inst.running ? "（运行中，重启后生效）" : "（未运行，会启动它）"))
        : "不在常驻集合（只写配置，不重启任何服务）";
      tip = `将写入配置：\n模型 ${state.selected} · ngl ${payload.ngl} · ctx ${payload.ctx}\n\n常驻模式：${where}\n8080 单实例不受影响。继续？`;
    } else {
      tip = `将写入配置并重启服务：\n模型 ${state.selected} · ngl ${payload.ngl} · ctx ${payload.ctx}\n\n当前服务会短暂中断。继续？`;
    }
    if (!confirm(tip)) return;
    try {
      $("#jobLog").classList.remove("empty");
      $("#jobLog").textContent = "正在写入配置…";
      const r = await api("/api/apply", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) });
      if (r && r.message) toast(r.message);
      if (r && r.job && r.job.running) {
        state.data.job = { running: true, kind: r.job.kind || "apply", elapsed: 0, output: ["正在写入配置…", "启动 llama-server…"] };
        renderStatus();
        watchJob();
      } else {
        await refresh();
      }
    } catch (e) { toast(e.message, true); }
  }

  async function doRestart() {
    const d = state.data || {};
    const pool = d.pool || {};
    const n = (pool.models || []).length;
    const poolMode = !!pool.enabled && n > 0;
    if (poolMode && !confirm(`重启全部常驻实例（${n} 个）？\n\n会逐个停掉再启动，可能要一两分钟；8080 单实例不参与。继续？`)) return;
    try {
      const r = await api("/api/restart", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
      if (r && r.message) toast(r.message);
      state.data.job = { running: true, kind: (r.job && r.job.kind) || "restart", elapsed: 0, output: ["正在重启…"] };
      renderStatus();
      watchJob();
    } catch (e) { toast(e.message, true); }
  }

  async function doStop() {
    const d = state.data || {};
    const pool = d.pool || {};
    const n = (pool.models || []).length;
    const poolMode = !!pool.enabled && n > 0;
    const tip = poolMode
      ? `停止全部常驻实例（最多 ${n} 个）？\n\n常驻集合保留，之后可以再启动；保活任务（每 3 分钟）会把它们重新拉起。`
      : "停止 llama-server？\n保活任务（每 3 分钟）会把它重新拉起。";
    if (!confirm(tip)) return;
    try {
      const r = await api("/api/stop", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
      toast(r.message || (r.ok ? "已停止" : "停止失败：" + (r.output || "")), !r.ok);
      setTimeout(refresh, 600);
    } catch (e) { toast(e.message, true); }
  }

  async function doTest() {
    const btn = $("#btnTest");
    btn.disabled = true;
    btn.textContent = "生成中…";
    $("#testText").classList.remove("empty");
    $("#testText").textContent = "等待模型响应…";
    try {
      const r = await api("/api/test", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ prompt: $("#testPrompt").value, max_tokens: 64 }),
      });
      $("#mTps").textContent = r.tps || "—";
      $("#mTokens").textContent = r.completion_tokens ?? "—";
      $("#mMs").textContent = r.elapsed_ms;
      $("#testText").textContent = (r.text || "").trim() || "（空响应）";
      toast(`生成完成：${r.tps} tok/s`);
    } catch (e) {
      $("#testText").textContent = "失败：" + e.message;
      toast(e.message, true);
    } finally {
      btn.disabled = false;
      btn.textContent = "运行";
    }
  }

  // ---------------- 日志 ----------------
  async function renderLogs() {
    try {
      const file = $("#logFile").value;
      const r = await api(`/api/logs?file=${encodeURIComponent(file)}&lines=240`);
      const pre = $("#logPre");
      if (!r.lines || !r.lines.length) {
        pre.textContent = r.exists ? "（日志为空）" : "（文件不存在）";
        pre.classList.add("empty");
        return;
      }
      pre.classList.remove("empty");
      pre.innerHTML = r.lines.map((line) => {
        const cls = /\bE\b|\berror\b|failed/i.test(line) ? "e" : /\bW\b|\bwarn/i.test(line) ? "w" : "";
        return `<span class="log-line ${cls}">${esc(line)}</span>`;
      }).join("");
      pre.scrollTop = pre.scrollHeight;
    } catch (e) { /* ignore */ }
  }

  // ---------------- 绑定 ----------------
  // ---- 多模型常驻：估显存、开关、单实例启停 ----
  function estimateVramGB(m) {
    const weights = (m.size || 0) / (1024 ** 3);
    const kv = ((m.ctx || 0) * (m.ngl || 0) * 2 * 0.5) / (1024 ** 3);   // q4_0 粗估
    return weights + kv;
  }
  function poolRamBudget(models, pool) {
    let total = 0;
    (pool.models || []).forEach((role) => {
      const m = models[role];
      if (m) total += estimateRamGB(m, role);
    });
    return total;
  }
  function estimateRamGB(m, role) {
    const size = (m.size || 0) / (1024 ** 3);
    const isMoe = /moe|a3b|a2b|a22b|a3b/i.test(String(m.file || "")) || (m.ngl || 99) < 20;
    if (isMoe) {
      const kv = ((m.ctx || 0) / 1024) * Math.max(0, 48 - (m.ngl || 0)) * 0.45 / 1024;
      return size * 0.9 + kv;
    }
    return size * 0.1;
  }

  function poolBudget(models, pool) {
    let total = 0;
    (pool.models || []).forEach((role) => { if (models[role]) total += estimateVramGB(models[role]); });
    return total;
  }
  async function poolSetConfig(patch) {
    const r = await fetch("/api/pool", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(patch),
    });
    const j = await r.json();
    if (!r.ok) throw new Error(j.error || ("HTTP " + r.status));
    return j;
  }
  async function poolInstance(role, action) {
    toast((action === "start" ? "正在加载 " : "正在停止 ") + role + "…");
    const r = await fetch("/api/pool/instance", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ role, action }),
    });
    const j = await r.json();
    if (!r.ok) throw new Error(j.error || ("HTTP " + r.status));
    if (!j.ok) throw new Error((j.output || "启动失败").split("\n").slice(-3).join(" "));
    return j;
  }

  $("#poolOn").addEventListener("change", async (e) => {
    const on = e.target.checked;
    const d = state.data || {};
    const models = d.models || {};
    const pool = d.pool || {};
    if (on) {
      const roles = Object.keys(models).filter((k) => models[k].exists);
      const needV = poolBudget(models, { models: roles });
      const needR = poolRamBudget(models, { models: roles });
      const haveV = ((d.gpu && (d.gpu.total_mb || d.gpu.total)) || 0) / (d.gpu && d.gpu.total_mb ? 1024 : 1024);
      const haveR = (d.memory && d.memory.total_gb) || 0;
      const shortV = haveV > 0 && needV > haveV;
      const shortR = haveR > 0 && needR > haveR;
      if (shortV || shortR) {
        const lines = ["开启「多模型常驻」可能跑不动", ""];
        if (shortV) {
          lines.push("· 显存：需要约 " + needV.toFixed(1) + " GB，可用约 " + haveV.toFixed(1) + " GB");
        }
        if (shortR) {
          lines.push("· 内存：需要约 " + needR.toFixed(1) + " GB，本机共 " + haveR.toFixed(1) + " GB");
        }
        lines.push("");
        lines.push("不够时后加载的模型会直接失败（不影响已经跑起来的），");
        lines.push("也可能把系统拖慢。建议先取消用不到的勾选，或调低上下文 / GPU 层数。");
        const go = await confirm(lines.join("\n"));
        if (!go) { e.target.checked = false; return; }
      }
      if (!(pool.models || []).length) {
        const first = Object.keys(models).find((k) => models[k].exists);
        try {
          const j = await poolSetConfig({ enabled: true, models: first ? [first] : [] });
          if (j && j.message) toast(j.message);
        }
        catch (err) { toast("开启失败：" + err.message, true); e.target.checked = false; return; }
      } else {
        try {
          const j = await poolSetConfig({ enabled: true });
          if (j && j.message) toast(j.message);
        }
        catch (err) { toast("开启失败：" + err.message, true); e.target.checked = false; return; }
      }
    } else {
      try {
        const j = await poolSetConfig({ enabled: false });
        if (j && j.message) toast(j.message);
      }
      catch (err) { toast("关闭失败：" + err.message, true); e.target.checked = true; return; }
    }
    refresh();
  });

  $("#modelList").addEventListener("click", async (ev) => {
    const poolBox = ev.target.closest("[data-pool]");
    if (poolBox) {
      ev.stopPropagation();
      const role = poolBox.dataset.pool;
      const d = state.data || {};
      const cur = (d.pool && d.pool.models) || [];
      const next = poolBox.checked ? Array.from(new Set(cur.concat([role]))) : cur.filter((x) => x !== role);
      try {
        await poolSetConfig({ models: next });
        // 取消勾选时后端改集合前已按旧端口停掉实例，这里不再重复调用 stop
        if (poolBox.checked) await poolInstance(role, "start");
      } catch (err) {
        toast(err.message, true);
        poolBox.checked = !poolBox.checked;
      }
      refresh();
      return;
    }
    const copy = ev.target.closest(".m-copy");
    if (copy) {
      ev.stopPropagation();
      navigator.clipboard?.writeText(copy.dataset.copy).then(() => toast("已复制模型 ID：" + copy.dataset.copy));
      return;
    }
    const card = ev.target.closest(".model");
    if (!card) return;
    state.selected = card.dataset.role;
    renderModels();
    fillForm();
  });

  $("#nglRange").addEventListener("input", () => {
    $("#ngl").value = $("#nglRange").value;
    paintRange();
  });
  $("#ngl").addEventListener("input", () => {
    $("#nglRange").value = Math.min(128, Number($("#ngl").value) || 0);
    paintRange();
  });
  document.querySelectorAll("[data-ngl]").forEach((b) => b.addEventListener("click", () => {
    $("#ngl").value = b.dataset.ngl;
    $("#nglRange").value = Math.min(128, Number(b.dataset.ngl));
    paintRange();
  }));
  document.querySelectorAll("[data-ctx]").forEach((b) => b.addEventListener("click", () => {
    $("#ctx").value = b.dataset.ctx;
  }));
  $("#fa").addEventListener("change", () => { $("#faLbl").textContent = $("#fa").checked ? "开启" : "关闭"; });
  $("#vision").addEventListener("change", () => { $("#visionLbl").textContent = $("#vision").checked ? "开启" : "关闭"; });

  $("#btnApply").addEventListener("click", doApply);
  // 「对话」：外壳里切回聊天面板；普通浏览器里开新标签（不动当前页）
  $("#btnApp").addEventListener("click", () => {
    try {
      if (window.__llamaShell) { window.__llamaShell({ type: "open-chat" }); return; }
      const wv = window.chrome && window.chrome.webview;
      if (wv) { wv.postMessage(JSON.stringify({ type: "open-chat" })); return; }
    } catch (e) { /* 退回浏览器方式 */ }
    window.open("/chat", "_blank", "noopener");
  });

  $("#btnRestart").addEventListener("click", doRestart);
  $("#btnStop").addEventListener("click", doStop);
  $("#btnTest").addEventListener("click", doTest);
  $("#testPrompt").addEventListener("keydown", (e) => { if (e.key === "Enter") doTest(); });
  $("#btnLogRefresh").addEventListener("click", renderLogs);
  $("#logFile").addEventListener("change", renderLogs);
  $("#logAuto").addEventListener("change", () => {
    if ($("#logAuto").checked) renderLogs();
  });
  $("#keepalive").addEventListener("change", async (ev) => {
    const enabled = ev.target.checked;
    ev.target.disabled = true;
    try {
      const r = await api("/api/keepalive", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ enabled }),
      });
      if (!r.ok) throw new Error(r.output || "切换失败");
      toast(enabled ? "保活已开启：服务挂掉会自动拉起" : "保活已关闭：服务停止后不再自动拉起");
      if (state.data) { state.data.keepalive = r.state; }
    } catch (err) {
      ev.target.checked = !enabled;
      toast(err.message, true);
    } finally {
      ev.target.disabled = false;
      if (state.data) renderStatus();
    }
  });

  $("#btnQuit").addEventListener("click", async () => {
    if (!confirm("关闭面板后端？llama-server 不受影响。")) return;
    try { await api("/api/quit", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" }); } catch (e) {}
    document.body.innerHTML = '<div style="display:grid;place-items:center;height:70vh;color:#8b99ad;font-family:sans-serif">面板已关闭，可关闭此标签页。</div>';
  });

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

  // ---------------- 信任等级 ----------------
  const TRUST_META = {
    conservative: { label: "保守", ask: "always", steps: 3, desc: "每次写 / 删 / 执行都确认（读取不弹）" },
    standard: { label: "标准", ask: "kind", steps: 8, desc: "写 / 删 / 执行每类第一次问（读取不弹）" },
    lenient: { label: "宽松", ask: "risk", steps: 15, desc: "只有执行命令 / 删除 / 工作区外写才问" },
    custom: { label: "自定义", ask: "kind", steps: 8, desc: "自己定询问策略和步数" },
  };
  const TRUST_ASK_TEXT = { always: "每次都问", kind: "同类问一次", risk: "只问高危", never: "从不询问" };
  const TRUST_RANK = { conservative: 0, standard: 1, lenient: 2, custom: 1 };
  const trustSuggestCache = {};

  function trustCard() {
    const ms = (state.data && state.data.models) || {};
    return ms[state.selected] || {};
  }

  function renderTrust() {
    const m = trustCard();
    const level = m.trust || "standard";
    $("#trustWho").textContent = m.label ? "当前卡片：" + m.label : "—";
    document.querySelectorAll("#trustPills button").forEach((b) => {
      b.classList.toggle("on", b.dataset.trust === level);
    });
    const ask = m.trust_ask || (TRUST_META[level] || {}).ask || "kind";
    const steps = m.trust_steps || (TRUST_META[level] || {}).steps || 8;
    $("#trustLine").innerHTML = "询问：<b>" + esc(TRUST_ASK_TEXT[ask] || ask)
      + "</b> · 最多 <b>" + steps + "</b> 步"
      + (level === "custom" ? "" : "（" + esc((TRUST_META[level] || {}).desc || "") + "）");
    $("#trustCustom").style.display = level === "custom" ? "flex" : "none";
    if (level === "custom") {
      $("#trustAsk").value = ask;
      $("#trustSteps").value = steps;
    }
    renderTrustAuto(m.role, m);
  }

  async function renderTrustAuto(role, m) {
    if (!role) return;
    let j = trustSuggestCache[role];
    if (!j) {
      try {
        const r = await fetch("/api/trust/suggest?model=" + encodeURIComponent(role), { cache: "no-store" });
        j = await r.json();
        if (!r.ok) throw new Error(j.error || ("HTTP " + r.status));
        trustSuggestCache[role] = j;
      } catch (e) {
        $("#trustAuto").textContent = "";
        return;
      }
    }
    const reasons = (j.reasons || []).join(" · ");
    const manual = m && m.trust_explicit && m.trust !== j.level;
    $("#trustAuto").innerHTML = "自动判定：<b>" + esc(j.label || j.level) + "</b>（" + esc(reasons) + "）"
      + (manual ? " · 当前为手动选择" : "")
      + (j.lenient_ok ? "<br>这个模型能力足以用「宽松」——但宽松等于基本不设防，想清楚再选。" : "");
  }

  async function setTrust(level, ask, steps) {
    const m = trustCard();
    if (!m || !m.exists) { toast("先选一张有模型文件的卡", true); return; }
    const payload = { model: state.selected, trust: level };
    if (level === "custom") {
      payload.ask = ask || $("#trustAsk").value;
      payload.steps = steps != null ? steps : Number($("#trustSteps").value);
    }
    try {
      await api("/api/trust", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      trustSuggestCache[state.selected] = null;
      await refresh();
      toast("信任等级已改：" + ((TRUST_META[level] || {}).label || level));
    } catch (e) { toast(e.message, true); }
  }

  document.querySelectorAll("#trustPills button").forEach((b) => {
    b.addEventListener("click", () => {
      const level = b.dataset.trust;
      if (level === "custom") {
        $("#trustCustom").style.display = "flex";
        $("#trustAsk").value = trustCard().trust_ask || "kind";
        $("#trustSteps").value = trustCard().trust_steps || 8;
        document.querySelectorAll("#trustPills button").forEach((x) => x.classList.toggle("on", x === b));
        return;
      }
      const cur = trustCard().trust || "standard";
      if (TRUST_RANK[level] > TRUST_RANK[cur]
        && !confirm("放宽到「" + TRUST_META[level].label + "」：" + TRUST_META[level].desc
          + "\n\n模型误操作的机会会变大，确定改吗？")) return;
      setTrust(level);
    });
  });
  $("#trustSave").addEventListener("click", () => {
    setTrust("custom", $("#trustAsk").value, Number($("#trustSteps").value));
  });

  // ---------------- 启动 ----------------
  (async () => {
    const types = ["f16", "bf16", "q8_0", "q5_1", "q5_0", "q4_1", "q4_0", "iq4_nl"];
    $("#ctk").innerHTML = types.map((t) => `<option>${t}</option>`).join("");
    $("#ctv").innerHTML = types.map((t) => `<option>${t}</option>`).join("");
    await refresh();
    state.pollTimer = setInterval(refresh, 2500);
    state.logTimer = setInterval(() => { if ($("#logAuto").checked) renderLogs(); }, 3000);
    renderLogs();
  })();
})();
