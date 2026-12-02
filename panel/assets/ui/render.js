// render.js —— 控制台模块
// 说明：与同目录模块共享全局作用域（classic script），加载顺序见 HTML。

  // ---------------- 渲染 ----------------
  function renderModels() {
    const d = state.data;
    if (!d) return;
    const box = $("#modelList");
    // 签名里要带上常驻池状态：卡片上渲染了常驻勾选框/端口/显存，
    // 只比 models 字段的话，开常驻、启动实例后卡片不会重建（看起来像没生效）
    const sig = Object.keys(d.models).map((k) => [
      d.models[k].role, d.models[k].exists, d.models[k].size, d.models[k].alias,
      d.models[k].ngl, d.models[k].ctx,
      d.loaded && d.loaded.id === d.models[k].alias,
    ].join("|")).join(";") + "||" + JSON.stringify(d.pool || {});
    if (box.dataset.sig === sig) {
      box.querySelectorAll(".model").forEach((el) => {
        el.classList.toggle("selected", el.dataset.role === state.selected);
      });
      return;
    }
    box.dataset.sig = sig;
    if (!Object.values(d.models).length) {
      box.innerHTML = `<p style="grid-column:1/-1;color:#8a97a8;font-size:12px;margin:0">${esc(T("models 目录里没有可用的 .gguf 模型，放入文件后刷新即可。"))}</p>`;
      return;
    }
    box.innerHTML = Object.values(d.models).map((m) => {
      const running = (d.loaded && d.loaded.id === m.alias);
      // 没配置、或配了但文件不在磁盘上，都当作「空卡槽」展示，
      // 免得新用户看到一堆「文件不存在」的红字像报错
      const isEmpty = !!m.empty || !m.exists;
      const name = isEmpty ? T("空卡槽") : m.label;
      const meta = isEmpty
        ? (m.empty
            ? T("未配置模型 · 在下方「扫描」列表里选一个 gguf")
            : T("原文件不在磁盘上：{file} · 重新选一个", { file: esc(String(m.file || "").split(/[\\/]/).pop()) }))
        : fmtGB(m.size) + " · ctx " + fmtNum(m.ctx) + " · ngl " + m.ngl;
      const pool = d.pool || {};
      const inst = (pool.instances || {})[m.role] || null;
      const resident = !!(inst && inst.running);
      const poolOn = !!pool.enabled && !isEmpty;
      const box = poolOn && !isEmpty
        ? `<label class="m-pool" title="${esc(T("勾选后这个模型会一直占着显存"))}"><input type="checkbox" data-pool="${esc(m.role)}"${(pool.models || []).includes(m.role) ? " checked" : ""}><span>${esc(T("常驻"))}</span></label>`
        : "";
      const instMeta = poolOn && inst
        ? (inst.running
            ? T(" · 端口 {port} · 显存 {vram} MiB · 内存 {ram} MiB", {
                port: inst.port,
                vram: Math.round(inst.vram_measured_mb || inst.vram_mb || inst.vram_est_mb || 0),
                ram: Math.round(inst.ram_measured_mb || inst.ram_est_mb || 0),
              })
            : (inst.port_busy
                ? (inst.port_owner
                    ? T(" · 端口 {port} 被占用（{owner}）", { port: inst.port, owner: esc(inst.port_owner) })
                    : T(" · 端口 {port} 被占用", { port: inst.port }))
                : ((pool.models || []).includes(m.role) ? T(" · 未启动（端口 {port}）", { port: inst.port }) : "")))
        : "";
      return `<div class="model ${m.role === state.selected ? "selected" : ""} ${isEmpty ? "missing" : ""} ${isEmpty ? "empty-slot" : ""}" data-role="${esc(m.role)}" role="button" tabindex="0">
        ${m.builtin === false ? `<span class="m-del" data-del="${esc(m.role)}" title="${esc(T("删除这张模型卡"))}">×</span>` : ""}
        <div class="m-top">
          <span class="m-name">${(running || resident) ? '<i class="run-dot"></i>' : ""}${esc(name)}</span>
          ${isEmpty ? `<span class="m-slot">${esc(m.role)}</span>` : `<span class="m-badge">${esc(quantOf(m.file))}</span>`}
        </div>
        <div class="m-meta">${running ? `<span class="m-run-txt">${esc(T("运行中"))}</span> · ` : (resident ? `<span class="m-run-txt">${esc(T("常驻中"))}</span> · ` : "")}${meta}</div>
        ${isEmpty ? "" : `<div class="m-alias"><code>${esc(m.alias)}</code><span class="m-copy" data-copy="${esc(m.alias)}">${esc(T("复制"))}</span></div>`}
        ${(box || instMeta) ? `<div class="m-poolrow">${box}${instMeta ? `<span class="m-instmeta">${instMeta.replace(/^ · /, "")}</span>` : ""}</div>` : ""}
      </div>`;
    }).join("");
  }

  // 后端给的判定/原因文案是中文，已知的句式和句首按词表换成英文；
  // 认不出来的（新的后端文案）原样显示，属于「后端细节保持原样」。
  function trustReasonText(reason) {
    const r = String(reason || "");
    if (!r) return "";
    const tool = r.match(/^模板支持工具，但只有约 ([\d.]+)B，工具调用容易跑偏$/);
    if (tool) return T("模板支持工具，但只有约 {n}B，工具调用容易跑偏", { n: tool[1] });
    const params = r.match(/^约 ([\d.]+)B$/);
    if (params) return T("约 {n}B", { n: params[1] });
    return T(r);
  }

  function visionReasonText(reason) {
    const r = String(reason || "");
    if (!r) return "";
    const missing = r.match(/^投影文件不存在：(.*)$/);
    if (missing) return T("投影文件不存在：{file}", { file: missing[1] });
    const mismatch = r.match(/^投影与模型名不匹配，已禁用：(.*)$/);
    if (mismatch) return T("投影与模型名不匹配，已禁用：{file}", { file: mismatch[1] });
    const ready = r.match(/^视觉可用（(.*)）$/);
    if (ready) return T("视觉可用（{file}）", { file: ready[1] });
    return T(r);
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

  function defaultAvatarFor(m) {
    // 家族概念已移除：默认头像统一一张
    return "/skins/icons/default.png";
  }
  function currentAvatarUrl(m) { return (m && m.avatar) || defaultAvatarFor(m); }

  // ---- 模型外观（主题色 / 聊天背景）：存在面板 sidecar，/api/state 的 modelLook 里下发 ----
  // 设置里的默认主题色/强调色：模型卡没配时，拾色器要显示这个值（不是假的黑色）
  let defaultLook = { theme: "", accent: "" };
  async function loadDefaultLook() {
    try {
      const r = await fetch("/api/sessions", { cache: "no-store" });
      if (!r.ok) return;
      const j = await r.json();
      const s = (j && j.data && j.data.settings) || {};
      const next = { theme: s.accent || "", accent: s.accentColor || "" };
      if (next.theme !== defaultLook.theme || next.accent !== defaultLook.accent) {
        defaultLook = next;
        if (promptModel) refreshLook(promptModel);
      }
    } catch (e) { /* 面板刚起时读不到，下一轮再试 */ }
  }
  loadDefaultLook();
  setInterval(loadDefaultLook, 5000);

  function lookOf(role) {
    const map = (state.data && state.data.modelLook) || {};
    return map[String(role || "").toLowerCase()] || {};
  }
  function themeAccentHex() {
    const v = getComputedStyle(document.documentElement).getPropertyValue("--accent").trim();
    return /^#[0-9a-f]{6}$/i.test(v) ? v : "#9aa4b2";
  }
  function refreshLook(m) {
    const look = lookOf(m && m.role);
    const bg = $("#sModelBg");
    if (bg) {
      if (look.bg) {
        // 背景通过独立 URL 取（带 rev，可长期缓存），不再把 data URL 塞进 state
        bg.src = "/api/model-background?role=" + encodeURIComponent(String((m && m.role) || ""))
          + "&rev=" + look.bg;
        bg.style.display = "";
      } else {
        bg.removeAttribute("src");
        bg.style.display = "none";
      }
    }
    const bh = $("#bgHint");
    if (bh) bh.textContent = (look.bg || look.background) ? T("已设置自定义背景") : T("不传则只显示默认渐变");
    // 主题色（全局主色）与强调色（胶囊/按钮）分开显示；
    // 未配置时显示「设置里的默认值」，这样看到的颜色就是实际生效的颜色
    const th = $("#sModelTheme");
    if (th) th.value = look.theme || defaultLook.theme || "#000000";
    const thh = $("#themeHint");
    if (thh) {
      thh.textContent = look.theme ? T("自定义主题色")
        : (defaultLook.theme ? T("跟随设置里的默认主题色") : T("未设置（默认黑）"));
    }
    const ac = $("#sModelAccent");
    if (ac) ac.value = look.accent || look.theme || defaultLook.accent || defaultLook.theme || "#000000";
    const ah = $("#accentHint2");
    if (ah) ah.textContent = look.accent ? T("自定义强调色") : T("跟随主题色");
  }
  async function postLook(url, body) {
    const r = await fetch(url, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
    });
    const j = await r.json();
    if (!r.ok) throw new Error(j.error || ("HTTP " + r.status));
    return j.look || {};
  }
  function readBgFile(file) {
    return new Promise((resolve, reject) => {
      const fr = new FileReader();
      fr.onload = () => {
        const img = new Image();
        img.onload = () => {
          // 缩到最宽 1920，JPEG 0.82：sidecar 存的是 data URL，别让它无限膨胀
          const scale = Math.min(1, 1920 / Math.max(1, img.width));
          const c = document.createElement("canvas");
          c.width = Math.round(img.width * scale);
          c.height = Math.round(img.height * scale);
          c.getContext("2d").drawImage(img, 0, 0, c.width, c.height);
          resolve(c.toDataURL("image/jpeg", 0.82));
        };
        img.onerror = reject;
        img.src = fr.result;
      };
      fr.onerror = reject;
      fr.readAsDataURL(file);
    });
  }
  function rememberLook(role, look) {
    if (!state.data) state.data = {};
    if (!state.data.modelLook) state.data.modelLook = {};
    const key = String(role || "").toLowerCase();
    // 主题色 / 强调色 / 背景 三者任意一个都算「有外观」；
    // 只写 theme 时（模型外观卡的主题色）不能当成"已清除"，否则拾色器会立刻弹回黑色。
    if (look && (look.theme || look.accent || look.background || look.bg)) {
      state.data.modelLook[key] = look;
    } else {
      delete state.data.modelLook[key];
    }
    refreshLook(promptModel);
  }
  function readAvatarFile(file) {
    return new Promise((resolve, reject) => {
      const fr = new FileReader();
      fr.onload = () => {
        const img = new Image();
        img.onload = () => {
          const s = Math.min(img.width, img.height);
          const c = document.createElement("canvas");
          c.width = c.height = 128;
          const ctx = c.getContext("2d");
          ctx.drawImage(img, (img.width - s) / 2, (img.height - s) / 2, s, s, 0, 0, 128, 128);
          resolve(c.toDataURL("image/jpeg", 0.85));
        };
        img.onerror = reject;
        img.src = fr.result;
      };
      fr.onerror = reject;
      fr.readAsDataURL(file);
    });
  }
  async function postAvatar(avatar) {
    if (!promptModel) return;
    const r = await fetch("/api/model-avatar", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ role: promptModel.role, avatar }),
    });
    const j = await r.json();
    if (!r.ok) throw new Error(j.error || ("HTTP " + r.status));
    promptModel.avatar = j.avatar || "";
    $("#sModelAvatar").src = currentAvatarUrl(promptModel);
    $("#avatarHint").textContent = promptModel.avatar ? T("已保存自定义头像") : T("已恢复默认图标");
  }
  $("#btnAvatarUpload").onclick = () => $("#avatarFile").click();
  $("#avatarFile").addEventListener("change", async () => {
    const file = $("#avatarFile").files && $("#avatarFile").files[0];
    if (!file) return;
    try {
      await postAvatar(await readAvatarFile(file));
    } catch (e) {
      $("#avatarHint").textContent = T("上传失败：{msg}", { msg: e.message });
    }
    $("#avatarFile").value = "";
  });
  $("#btnAvatarReset").onclick = async () => {
    try { await postAvatar(""); } catch (e) { $("#avatarHint").textContent = T("重置失败：{msg}", { msg: e.message }); }
  };

  // ---- 聊天背景 ----
  const bgUpload = $("#btnBgUpload");
  if (bgUpload) bgUpload.onclick = () => $("#bgFile").click();
  const bgFile = $("#bgFile");
  if (bgFile) bgFile.addEventListener("change", async () => {
    const file = bgFile.files && bgFile.files[0];
    if (!file || !promptModel) return;
    try {
      const dataUrl = await readBgFile(file);
      const look = await postLook("/api/model-background", { role: promptModel.role, background: dataUrl });
      rememberLook(promptModel.role, look);
    } catch (e) {
      $("#bgHint").textContent = T("上传失败：{msg}", { msg: e.message });
    }
    bgFile.value = "";
  });
  const bgReset = $("#btnBgReset");
  if (bgReset) bgReset.onclick = async () => {
    if (!promptModel) return;
    try {
      const look = await postLook("/api/model-background", { role: promptModel.role, clear: true });
      rememberLook(promptModel.role, look);
    } catch (e) {
      $("#bgHint").textContent = T("清除失败：{msg}", { msg: e.message });
    }
  };

  // ---- 模型主题色 ----
  const themeEl = $("#sModelTheme");
  if (themeEl) themeEl.addEventListener("change", async () => {
    if (!promptModel) return;
    try {
      const look = await postLook("/api/model-theme", { role: promptModel.role, theme: themeEl.value });
      rememberLook(promptModel.role, look);
    } catch (e) {
      $("#themeHint").textContent = T("保存失败：{msg}", { msg: e.message });
    }
  });
  const themeReset = $("#btnThemeReset");
  if (themeReset) themeReset.onclick = async () => {
    if (!promptModel) return;
    try {
      const look = await postLook("/api/model-theme", { role: promptModel.role, theme: "" });
      rememberLook(promptModel.role, look);
    } catch (e) {
      $("#themeHint").textContent = T("保存失败：{msg}", { msg: e.message });
    }
  };

  const accentEl = $("#sModelAccent");
  if (accentEl) accentEl.addEventListener("change", async () => {
    if (!promptModel) return;
    try {
      const look = await postLook("/api/model-theme", { role: promptModel.role, accent: accentEl.value });
      rememberLook(promptModel.role, look);
    } catch (e) {
      $("#accentHint2").textContent = T("保存失败：{msg}", { msg: e.message });
    }
  });
  const accentReset = $("#btnAccentReset");
  if (accentReset) accentReset.onclick = async () => {
    if (!promptModel) return;
    try {
      const look = await postLook("/api/model-theme", { role: promptModel.role, accent: "" });
      rememberLook(promptModel.role, look);
    } catch (e) {
      $("#accentHint2").textContent = T("保存失败：{msg}", { msg: e.message });
    }
  };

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
    if (busy) { pill.classList.add("busy"); pill.textContent = T("加载中"); }
    else if (poolMode) {
      // 常驻模式下 8080 本来就是停的，不能用它的 health 判断「运行中」
      pill.classList.add(poolUp ? "on" : "off");
      pill.textContent = poolUp ? T("常驻 {on}/{total}", { on: poolUp, total: poolInstList.length }) : T("常驻：实例未启动");
      pill.title = poolInstList.map((x) => (x.running ? "● " : "○ ") + x.role + " :" + x.port).join("\n");
    }
    else if (d.running) { pill.classList.add("on"); pill.textContent = T("运行中"); }
    else { pill.classList.add("off"); pill.textContent = T("已停止"); }

    $("#subPath").textContent = d.root;
    $("#footConf").textContent = d.conf;

    const loaded = d.loaded;
    // 状态卡：单模型显示当前模型；多模型常驻显示实例概况
    const poolNow = d.pool || {};
    if (poolNow.enabled) {
      const list = Object.values(poolNow.instances || {});
      const on = list.filter((x) => x.running);
      $("#loadedName").textContent = T("多模型常驻");
      $("#loadedAlias").textContent = T("{on}/{total} 个实例运行中", { on: on.length, total: list.length });
      $("#loadedAlias").title = list.map((x) => (x.running ? "● " : "○ ") + x.label + " :" + x.port).join("\n");
    } else {
      const key = loaded
        ? Object.keys(d.models || {}).find((k) => (d.models[k] || {}).alias === loaded.id)
        : "";
      $("#loadedName").textContent = loaded
        ? ((key && d.models[key].label) || loaded.id)
        : (d.running ? T("加载中…") : T("未运行"));
      $("#loadedAlias").textContent = loaded ? loaded.id : "—";
      $("#loadedAlias").title = "";
    }
    $("#fCtx").textContent = loaded && loaded.n_ctx ? fmtNum(loaded.n_ctx) : "—";
    $("#fQuant").textContent = loaded ? `${loaded.ftype || "?"} / ${loaded.n_params ? (loaded.n_params / 1e9).toFixed(2) + "B" : "?"}` : "—";
    $("#fPid").textContent = d.pid || "—";
    $("#fTps").textContent = d.last_eval ? `${d.last_eval.tps} tok/s` : "—";
    $("#uptime").textContent = d.uptime ? T("已运行 {uptime}", { uptime: fmtUptime(d.uptime) }) : "";

    if (d.gpu) {
      const pct = Math.min(100, Math.round(d.gpu.used_mb / d.gpu.total_mb * 100));
      $("#gpuName").textContent = PRIVACY ? T("本机 GPU") : d.gpu.name;
      $("#gpuVal").textContent = PRIVACY ? T("已隐藏") : `${d.gpu.used_mb} / ${d.gpu.total_mb} MiB (${pct}%)`;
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
          const label = (inst.vram_measured_mb || inst.vram_mb) ? "" : T("（估算）");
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
            " · :" + inst.port + (inst.running ? "" : esc(T("（未运行）"))) + "</span>");
        });
        const rest = Math.max(0, 100 - acc);
        legend.insertAdjacentHTML("beforeend",
          '<span><b style="background:#2a3644"></b>' + esc(T("其余/空闲 {pct}%", { pct: rest.toFixed(0) })) + "</span>");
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
      $("#ramVal").textContent = PRIVACY ? T("已隐藏") : `${m.used_gb} / ${m.total_gb} GB (${pct}%)`;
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
            ((inst.ram_measured_mb || inst.ram_mb) ? "" : esc(T("（估算）"))) + " · :" + inst.port +
            (inst.running ? "" : esc(T("（未运行）"))) + "</span>");
        });
        rlegend.insertAdjacentHTML("beforeend",
          '<span><b style="background:#2a3644"></b>' + esc(T("其余/空闲 {pct}%", { pct: Math.max(0, 100 - racc).toFixed(0) })) + "</span>");
        if (rb) rb.style.width = "0%";
      } else {
        if (rseg) rseg.innerHTML = "";
        if (rlegend) { rlegend.innerHTML = ""; rlegend.style.display = "none"; }
      }
      rb.style.width = pct + "%";
      rb.className = pct >= 93 ? "crit" : pct >= 85 ? "hot" : "";
      $("#ramProc").textContent = m.proc_gb ? T("llama-server 工作集 {gb} GB", { gb: m.proc_gb }) : "";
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
    $("#fKeepalive").textContent = ka.readonly ? (ka.enabled ? T("systemd 已启用") : T("systemd 未启用"))
      : ka.exists === false ? T("未注册") : !kaKnown ? T("无法查询") : (ka.enabled ? T("已启用") : T("已关闭"));
    $("#fNextRun").textContent = (kaKnown && ka.exists && ka.nextRun) ? ka.nextRun : "—";
    $("#kaWrap").title = ka.exists === false
      ? T("计划任务 llama-keepalive 未注册")
      : T("保活：每 3 分钟检查一次 llama-server")
        + (ka.lastRun ? T("\n上次：{time}", { time: ka.lastRun }) : "")
        + (ka.nextRun ? T("\n下次：{time}", { time: ka.nextRun }) : "");

    const JOB_TEXT = {
      apply: T("正在应用并重启…"), restart: T("正在重启…"), stop: T("正在停止…"),
      "pool-apply": T("正在重启常驻实例…"), "pool-restart": T("正在重启全部常驻实例…"),
      "pool-off": T("正在恢复单实例 8080…"),
    };
    $("#jobState").textContent = busy ? (JOB_TEXT[job.kind] || T("处理中…")) : (job.started ? (job.ok ? T("上次操作成功") : T("上次操作失败")) : T("空闲"));
    $("#jobTime").textContent = busy ? job.elapsed + "s" : "";
    if (job.output && job.output.length) {
      $("#jobLog").classList.remove("empty");
      $("#jobLog").textContent = job.output.join("\n");
      $("#jobLog").scrollTop = $("#jobLog").scrollHeight;
    }

    // 常驻模式下「重启/停止」是实例语义，按钮文案跟着变，避免误会成 8080
    const btnRestart = $("#btnRestart"), btnStop = $("#btnStop");
    if (btnRestart) {
      btnRestart.textContent = poolMode ? T("重启全部") : T("重启");
      btnRestart.title = poolMode ? T("逐个重启全部常驻实例（8080 单实例不参与）") : T("重启 llama-server");
    }
    if (btnStop) {
      btnStop.textContent = poolMode ? T("停止全部") : T("停止");
      btnStop.title = poolMode ? T("停掉全部常驻实例（常驻集合保留）") : T("停止 llama-server");
    }
    ["#btnApply", "#btnRestart", "#btnStop", "#btnTest"].forEach((s) => { $(s).disabled = busy; });

  }


  // ---------------- 扫描 models 目录 ----------------
  let scanCache = null;

  async function doScan() {
    const box = $("#scanBox");
    $("#scanHint").textContent = T("扫描中…");
    try {
      const r = await fetch("/api/models/scan", { cache: "no-store" });
      const j = await r.json();
      if (!r.ok) throw new Error(j.error || ("HTTP " + r.status));
      scanCache = j;
      renderScan(j);
      const un = (j.files || []).filter((f) => !f.configured_as).length;
      $("#scanHint").textContent = T("扫描到 {n} 个 gguf，其中 {u} 个未配置", { n: (j.files || []).length, u: un });
    } catch (e) {
      $("#scanHint").style.color = "var(--red)";
      $("#scanHint").textContent = T("扫描失败：{msg}", { msg: e.message });
    }
  }

  function renderScan(j) {
    const box = $("#scanBox");
    const slots = (j.slots || []).map((s) => `<option value="${esc(s.role)}">${esc(s.label)}</option>`).join("");
    // 只列主模型；投影文件由「新建模型卡」自动配对，不在这里出现
    const files = (j.files || []).filter((f) => !f.mmproj)
      .slice().sort((a, b) => (a.configured_as ? 1 : 0) - (b.configured_as ? 1 : 0) || b.size - a.size);
    if (!files.length) {
      box.innerHTML = '<div class="hint">' + esc(T("目录里没有 gguf 文件")) + "</div>";
      box.style.display = "";
      return;
    }
    box.innerHTML = files.map((f, i) => {
      const done = !!f.configured_as;
      const tag = `<span class="scan-tag">${esc(f.quant || "?")}</span>`;
      const state = done
        ? `<span class="scan-tag ok">${esc(T("已配置 → {label}", { label: f.role_label || f.configured_as }))}</span>`
        : `<select data-slot="${i}">${slots}</select>
           <button class="btn" data-assign="${i}" data-kind="model">${esc(T("写入配置"))}</button>`;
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
        btn.textContent = T("写入中…");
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
          $("#scanHint").textContent = T("{name} 已写入配置，重启后生效", { name: f.name });
          refresh();
        } catch (e) {
          btn.disabled = false;
          btn.textContent = T("失败：{msg}", { msg: e.message });
        }
      };
    });
  }

  // 语言切换后：扫描结果还在的话用新语言重画一次
  function rerenderScanIfOpen() {
    if (scanCache && $("#scanBox").style.display !== "none") renderScan(scanCache);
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
    const mmOpts = ['<option value="">' + esc(T("不使用视觉投影")) + "</option>"]
      .concat(mmprojs.map((f) => `<option value="${esc(f.rel)}">${esc(f.name)}</option>`)).join("");
    mask.innerHTML = `
      <div style="background:#161d27;border:1px solid #2a3644;border-radius:12px;padding:18px;width:560px;max-width:94vw;color:#dbe4ef">
        <div style="font-size:14px;font-weight:600;margin-bottom:12px">${esc(T("新建模型卡"))}</div>
        <div style="display:grid;gap:9px;font-size:12px">
          <label>${esc(T("槽位名（自动小写，空格/点/横线/中文会变成下划线）"))}
            <input id="nmKey" placeholder="${esc(T("例如 qwen3_8b"))}" style="width:100%;margin-top:3px">
          </label>
          <div class="hint" id="nmKeyHint" style="margin:-4px 0 2px"></div>
          <label>${esc(T("显示名（可留空，默认同槽位名）"))}
            <input id="nmLabel" placeholder="${esc(T("例如 千问3.8"))}" style="width:100%;margin-top:3px">
          </label>
          <label>${esc(T("模型文件"))}
            <select id="nmFile" style="width:100%;margin-top:3px">
              ${modelOpts || '<option value="">' + esc(T("（没扫描到 gguf，请先点「扫描」或手填路径）")) + "</option>"}
            </select>
          </label>
          <label>${esc(T("或手动填路径（相对仓库根，或绝对路径）"))}
            <input id="nmPath" placeholder="models/MyModel-Q4_K_M.gguf" style="width:100%;margin-top:3px">
          </label>
          <label>${esc(T("视觉投影（自动匹配；可手动改，不匹配会警告）"))}
            <select id="nmMmproj" style="width:100%;margin-top:3px">${mmOpts}</select>
          </label>
          <div class="hint" id="nmMmHint" style="margin:-4px 0 2px"></div>
          <div style="display:flex;gap:10px">
            <label style="flex:1">${esc(T("上下文"))}
              <input id="nmCtx" type="number" value="32768" min="1024" step="1024" style="width:100%;margin-top:3px">
            </label>
            <label style="flex:1">${esc(T("GPU 层数"))}
              <input id="nmNgl" type="number" value="99" min="0" max="256" style="width:100%;margin-top:3px">
            </label>
          </div>
          <label>${esc(T("模型信任等级"))}
            <select id="nmTrust" style="width:100%;margin-top:3px">
              <option value="conservative">${esc(T("保守 · 每次必问，最多 3 步"))}</option>
              <option value="standard">${esc(T("标准 · 同类问一次，最多 8 步"))}</option>
              <option value="lenient">${esc(T("宽松 · 只问高危，最多 15 步"))}</option>
              <option value="custom">${esc(T("自定义"))}</option>
            </select>
          </label>
          <div class="hint" id="nmTrustAuto" style="margin:-4px 0 2px"></div>
          <div id="nmTrustCustom" style="display:none;gap:8px;align-items:center">
            <select id="nmTrustAsk" style="flex:1">
              <option value="always">${esc(T("每次都问"))}</option>
              <option value="kind">${esc(T("同类问一次"))}</option>
              <option value="risk">${esc(T("只问高危"))}</option>
              <option value="never">${esc(T("从不询问"))}</option>
            </select>
            <input id="nmTrustSteps" type="number" min="1" max="50" value="8" style="width:90px">
          </div>
          <div class="hint" id="nmTrustHint" style="margin:-4px 0 2px"></div>
        </div>
        <div style="display:flex;justify-content:flex-end;gap:10px;margin-top:16px">
          <button class="btn ghost" id="nmCancel" type="button">${esc(T("取消"))}</button>
          <button class="btn" id="nmOk" type="button">${esc(T("创建"))}</button>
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
      keyHint.textContent = ok ? T("将使用槽位名：{name}", { name: v })
        : T("槽位名最终只能用 a-z、0-9、下划线，2-32 字符（首尾下划线会被去掉）");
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
        mmHint.textContent = T("未选择投影：这个槽位不能开视觉");
        return;
      }
      const mmFile = (mmprojs.find((f) => f.rel === mm) || {}).name || mm;
      if (mf && !mmMatches(mf, mmFile || mm)) {
        mmHint.style.color = "var(--red)";
        mmHint.textContent = T("⚠ 该投影与模型名不匹配，加载很可能失败（确认后仍会写入）");
      } else {
        mmHint.style.color = "var(--green)";
        mmHint.textContent = T("✓ 与模型名匹配");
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
        trustAutoEl.innerHTML = T("自动判定：<b>{label}</b>（{reasons}）", {
          label: esc(autoInfo.label || autoInfo.level),
          reasons: esc((autoInfo.reasons || []).map(trustReasonText).join(" · ")),
        }) + (autoInfo.lenient_ok ? "<br>" + esc(T("这个模型能力足以用「宽松」，但宽松等于基本不设防。")) : "");
      } else {
        trustAutoEl.textContent = "";
      }
      if (cur !== autoTrust) {
        trustHint.style.color = "var(--amber)";
        trustHint.textContent = T("⚠ 已偏离自动判定（{label}）：{desc}", {
          label: (TRUST_META[autoTrust] || {}).label,
          desc: (TRUST_META[cur] || {}).desc,
        });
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
          ? T("自动判定是「{auto}」，你要改成「{next}」。\n\n{desc}\n\n放宽后模型连续误操作的机会会变大（尤其小模型/工具调用不稳的）。确定改吗？", {
            auto: (TRUST_META[autoTrust] || {}).label,
            next: (TRUST_META[v] || {}).label,
            desc: (TRUST_META[v] || {}).desc,
          })
          : T("自动判定是「{auto}」，收紧成「{next}」：\n\n{desc}\n\n会更频繁打断你。确定改吗？", {
            auto: (TRUST_META[autoTrust] || {}).label,
            next: (TRUST_META[v] || {}).label,
            desc: (TRUST_META[v] || {}).desc,
          });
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
    const okBtn = mask.querySelector("#nmOk");
    let creating = false;       // 连点「创建」/连按回车只提交一次
    const submitCreate = async () => {
      if (creating) return;
      const hint = mask.querySelector("#nmHint");
      const key = hardSlug(keyInput.value);
      const label = labelInput.value.trim();
      const file = currentModel();
      if (!/^[a-z0-9_]{2,32}$/.test(key)) { hint.style.color = "var(--red)"; hint.textContent = T("槽位名不合法"); return; }
      if (!file) { hint.style.color = "var(--red)"; hint.textContent = T("请选择或填写模型文件"); return; }
      const mmFile = (mmprojs.find((f) => f.rel === mmSel.value) || {}).name || "";
      if (mmSel.value && !mmMatches(file, mmFile || mmSel.value)) {
        if (!confirm(T("这个视觉投影和模型名对不上，加载大概率会失败。\n确定还要这样配置吗？"))) return;
      }
      creating = true;
      if (okBtn) okBtn.disabled = true;
      hint.style.color = "var(--dim)"; hint.textContent = T("创建中…");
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
        hint.textContent = T("失败：{msg}", { msg: e.message });
        creating = false;
        if (okBtn) okBtn.disabled = false;
      }
    };
    okBtn.onclick = submitCreate;
    // 输入框里按回车直接创建；输入法（拼音等）选词回车不触发
    mask.addEventListener("keydown", (e) => {
      if (e.key !== "Enter") return;
      if (e.isComposing || e.keyCode === 229) return;
      const tag = ((e.target && e.target.tagName) || "").toLowerCase();
      if (tag !== "input") return;
      const type = ((e.target.type || "text") + "").toLowerCase();
      if (type !== "text") return;
      e.preventDefault();
      submitCreate();
    });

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
    if (!confirm(T("删除模型卡「{role}」？\n只删除配置项，不会删模型文件。", { role }))) return;
    try {
      const r = await fetch("/api/models/remove", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ key: role }),
      });
      const j = await r.json();
      if (!r.ok) throw new Error(j.error || ("HTTP " + r.status));
      setTimeout(() => location.reload(), 300);
    } catch (err) {
      alert(T("删除失败：{msg}", { msg: err.message }));
    }
  });

  $("#btnNewModel").addEventListener("click", newModelCard);

  function fmtUptime(sec) {
    if (sec < 60) return T("{n} 秒", { n: sec });
    if (sec < 3600) return T("{n} 分钟", { n: Math.floor(sec / 60) });
    const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60);
    return T("{h} 小时 {m} 分", { h, m });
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
    set("#gpuName", T("本机 GPU"));
    set("#gpuVal", T("已隐藏"));
    set("#ramVal", T("已隐藏"));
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
      if (el.id === "sModelPrompt" && el.value) { el.value = T("（隐私模式已隐藏）"); }
    });
  }

  // ---------------- 调参参考（按本机 + 当前模型动态生成） ----------------
  let tipsLast = null;
  let tipsSeq = 0;
  const TIP_TEXT = {
    no_model: "未选择模型。",
    no_gpu: "未检测到可用 NVIDIA 显卡；以下建议只适用于 CPU 推理。",
    ngl_all: "-ngl 已是全部 {layers} 层上 GPU；再往上加没有收益，往下调通常省不了多少显存、却会明显掉速度。",
    ngl_partial: "-ngl 当前只 {ngl}/{layers} 层上 GPU；显存有余量时优先提高它，接近上限时再考虑降低（速度会掉）。",
    ngl_unknown: "模型层数未知；先按当前值和实测显存调整。",
    vram_high: "显存已用 {used}/{total} MiB（{pct}%）；优先降 ctx 或 KV 量化，再考虑降 ngl / 换量化。",
    vram_headroom: "显存还有余量（约 {free}/{total} MiB）；可以尝试提高 ngl 或上下文，再用测速验证。",
    ctx_over_train: "上下文 {ctx} 超过模型训练上下文 {train}；建议降到 {train} 以内。",
    ctx_large: "当前上下文 {ctx} tokens，KV 约占 {kv} MiB；长上下文先看 KV 占用。",
    kv_quant: "当前 KV 缓存约 {kv} MiB（{ctk}/{ctv}）；显存紧张可试 q8_0→q4_0，质量略降。",
    kv_low: "KV 已经是 {ctk}/{ctv}，继续压缩空间有限；优先降 ctx。",
    flash_off: "Flash Attn 关闭；llama.cpp 支持时开启通常更省显存、更快。",
    moe_hint: "检测到 MoE（{experts} experts）；可试 --n-cpu-moe 把专家放内存，显存降、速度也会降。",
    moe_active: "已使用 --n-cpu-moe：专家在 CPU，优先保证注意力层在 GPU。",
    parallel: "并发 {parallel} × 每会话 ctx = 总上下文 {ctx}；并发越高总 KV 越大。",
    bench: "最近一次测速：{tps} tok/s（记录于 ctx {ctx}）。",
    recommend_hint: "需要按用途 / 质量 / 并发重算一套具体数值：点右上角「一键推荐」。",
  };
  const TIP_META = "本机 {gpu} · 显存已用 {used}/{total} MiB · {model} · ngl {ngl}/{layers} · ctx {ctx}";

  function renderTips(data) {
    tipsLast = data;
    const meta = $("#tipsMeta");
    const list = $("#tipsList");
    if (!meta || !list) return;
    const f = (data && data.facts) || {};
    meta.textContent = T(TIP_META, {
      gpu: f.gpu || T("未检测到"),
      used: f.vram_used || 0,
      total: f.vram_total || 0,
      model: f.model || f.label || "—",
      ngl: f.ngl ?? "—",
      layers: f.layers || "—",
      ctx: f.ctx || "—",
    });
    list.replaceChildren();
    const items = (data && data.items) || [];
    if (!items.length) {
      const row = document.createElement("div");
      row.className = "tip-row tip-info";
      row.textContent = T("暂无额外建议；先选一个模型。");
      list.appendChild(row);
      return;
    }
    items.forEach((it) => {
      const text = TIP_TEXT[it.code] || it.code;
      const row = document.createElement("div");
      row.className = "tip-row tip-" + (it.level || "info");
      const dot = document.createElement("span");
      dot.className = "tip-dot";
      dot.textContent = it.level === "warn" ? "▲" : (it.level === "ok" ? "●" : "•");
      const body = document.createElement("span");
      body.textContent = T(text, it.values || {});
      row.appendChild(dot); row.appendChild(body);
      list.appendChild(row);
    });
  }

  async function refreshTips() {
    if (!state || !state.selected) return;
    const seq = ++tipsSeq;
    try {
      const data = await api("/api/tuning-reference?role=" + encodeURIComponent(state.selected), { cache: "no-store" });
      if (seq !== tipsSeq) return;
      renderTips(data);
    } catch (e) {
      if (seq !== tipsSeq) return;
      const meta = $("#tipsMeta");
      if (meta) meta.textContent = T("读取本机参考失败：{msg}", { msg: e.message });
    }
  }

  window.renderTips = renderTips;
  window.refreshTips = refreshTips;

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
      refreshTips();
    } catch (e) {
      toast(T("无法连接面板后端：{msg}", { msg: e.message }), true);
    }
  }
