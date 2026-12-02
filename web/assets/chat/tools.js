// tools.js —— 对话页模块
// 说明：与同目录模块共享全局作用域（classic script），加载顺序见 HTML。

  // ---------------- 工具（照 DSH 分级） ----------------
  let toolCfg = { level: "off", tools: [], workspace: "", max_rounds: 8 };
  let connecting = false;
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
    // 「完全权限 + 从不询问」是最容易被 prompt injection 打穿的一条路：
    // shell 必须至少确认一次，不能让"开了 full 又选了 never"变成静默任意命令执行。
    // 服务端还会再校验一次 confirm，两层都不放过。
    if (name === "shell" && pol.ask === "never" && effectivePerm() === "full") return true;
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
  function permText(p) {
    if (p === "off") return I18N.t("权限关闭");
    return I18N.t(PERM_LABEL[p] || "关闭");
  }
  function permDesc(p) { return I18N.t(PERM_DESC[p] || ""); }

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
    btn.textContent = "🔒 " + permText(perm);
    btn.classList.toggle("on", perm !== "off");
    btn.classList.toggle("warn", perm === "full");
    const auto = (conv().autoApprove || []);
    const pol = trustPolicy();
    const clamp = PERM_RANK[raw] > PERM_RANK[perm]
      ? I18N.t("（这张卡上限 {perm}，已按上限收着）", { perm: permText(cardCeiling()) }) : "";
    btn.title = I18N.t("本会话的工具权限：{perm}", { perm: permText(perm) }) + clamp +
      I18N.t(" · 信任等级：{trust}（{ask}，最多 {steps} 步）",
             { trust: I18N.t(TRUST_LABEL[pol.level] || pol.level),
               ask: I18N.t(ASK_LABEL[pol.ask] || pol.ask), steps: pol.steps }) +
      (auto.length ? I18N.t(" · 自动批准：{list}", { list: auto.join(" / ") }) : "") + I18N.t("（点击修改）");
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
      it.innerHTML = "<div>" + permText(id) + "</div><small></small>";
      it.querySelector("small").textContent = permDesc(id);
      it.addEventListener("click", async () => {
        closePermMenu();
        if (id === "full") {
          const ok = await dialog({
            title: I18N.t("开启「完全访问」？"),
            body: '<div style="font-size:12.5px;line-height:1.8">' +
                  I18N.t("这个会话里的模型将可以：") + "<br>" +
                  I18N.t("· 执行任意 PowerShell 命令") + "<br>" +
                  I18N.t("· 读写工作区之外的文件") + "<br><br>" +
                  '<span style="color:var(--amber)">' + I18N.t("只在你自己盯着的时候用，跑完建议调回「只读」。") + '</span></div>',
            ok: I18N.t("我明白，开启"), cancel: I18N.t("取消"), danger: true,
          });
          if (!ok) return;
        }
        conv().perm = id;
        conv().autoApprove = [];
        save();
        updatePermChip();
        toast(I18N.t("本会话权限：{perm}", { perm: permText(id) }));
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
      clr.innerHTML = "<div>" + I18N.t("清除自动批准") + "</div><small></small>";
      clr.querySelector("small").textContent = I18N.t("当前：{list}", { list: auto.join(" / ") });
      clr.addEventListener("click", () => {
        conv().autoApprove = [];
        save();
        closePermMenu();
        toast(I18N.t("已清除本会话的自动批准"));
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
    const kindText = I18N.t(KIND_LABEL[kind] || "工具");
    const riskText = I18N.t(RISK_LABEL[risk] || risk);
    const outside = risk === "high" && kind === "write";
    const detail = outside
      ? I18N.t("模型想用 <b>{name}</b> 动<b>工作区之外</b>的内容", { name: esc(name) })
      : I18N.t("模型想执行一次{risk}的 <b>{name}</b>（{kind}）", { risk: riskText, name: esc(name), kind: kindText });
    return new Promise((resolve) => {
      dialog({
        title: I18N.t("{risk}操作：{kind}（{name}）", { risk: riskText, kind: kindText, name: name }),
        body: '<div style="font-size:12.5px;line-height:1.7">' + detail + "</div>" +
              '<pre style="white-space:pre-wrap;word-break:break-all;background:#0b1018;border:1px solid var(--line2);' +
              'border-radius:8px;padding:10px;font-size:12px;max-height:200px;overflow:auto">' +
              esc(shortJson(args, 1200)) + "</pre>" +
              (pol.ask === "always"
                ? '<label style="display:flex;gap:8px;align-items:center;margin-top:10px;font-size:12px;color:var(--dim);cursor:pointer">' +
                  '<input type="checkbox" id="apRemember" style="width:auto;margin:0"> ' +
                  I18N.t("本会话内「{kind}」不再询问", { kind: kindText }) + '</label>'
                : '<div class="hintx" style="margin-top:10px">' +
                  I18N.t("本等级固定：本会话内「{kind}」只问一次，之后同类自动放行（🔒 菜单可清除已记住的批准）", { kind: kindText }) + '</div>') +
              '<div class="hintx">' + I18N.t("信任等级：{trust} · {ask} · 最多 {steps} 步<br>不是权限——权限决定能不能用，信任等级只决定问不问、能连用几步",
                { trust: I18N.t(TRUST_LABEL[pol.level] || pol.level), ask: I18N.t(ASK_LABEL[pol.ask] || pol.ask), steps: pol.steps }) + '</div>' +
              (name === "shell"
                ? '<div class="hintx" style="margin-top:10px;color:#ffb4a8">' +
                  I18N.t("执行命令每次都会确认一次，并写入审计日志 panel/data/shell-audit.log") + '</div>'
                : ""),
        ok: I18N.t("允许"), cancel: I18N.t("拒绝"), danger: risk === "high",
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
        name: I18N.t("搜索"),
        text: "「" + (args.query || "") + "」",
        meta: I18N.t("{n} 条 · {hosts}", { n: items.length, hosts: hosts.slice(0, 3).join(" · ") }) + (hosts.length > 3 ? " …" : ""),
      };
    }
    if (name === "web_fetch") {
      const h = hostOf(args.url || "");
      return { icon: "🌐", name: I18N.t("打开网页"), text: h || (args.url || ""), meta: I18N.t("已提取正文") };
    }
    if (name === "list" || name === "glob" || name === "grep" || name === "read") {
      const what = args.path || args.pattern || "";
      return { icon: "📁", name: name, text: what, meta: I18N.t("{n} 行返回", { n: (result || "").split("\n").length }) };
    }
    if (name === "write" || name === "edit" || name === "delete") {
      return { icon: "✏️", name: name, text: args.path || "", meta: I18N.t("已执行") };
    }
    if (name === "shell") {
      return { icon: "⌘", name: "shell", text: (args.command || "").slice(0, 40), meta: I18N.t("已执行") };
    }
    return { icon: "🔧", name: name, text: "", meta: "" };
  }

  function revealFile(path) {
    apiPost("/api/reveal", { path })
      .then(() => toast(I18N.t("已在资源管理器打开")))
      .catch((e) => toast(I18N.t("打开失败：{msg}", { msg: e.message })));
  }

  function renderFilePill(container, item) {
    const row = document.createElement("div");
    row.className = "file-row";
    const pill = document.createElement("div");
    pill.className = "file-pill";
    pill.title = item.path;
    const ic = document.createElement("span"); ic.textContent = "📄";
    const nm = document.createElement("span"); nm.className = "fname"; nm.textContent = item.name;
    const act = document.createElement("span"); act.className = "fact"; act.textContent = I18N.t("打开所在文件夹");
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
      more.textContent = I18N.t("· 点击看详情");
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
        body.textContent = result || I18N.t("（无返回）");
      }
    } else {
      body.textContent = result || I18N.t("（无返回）");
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

  function releaseBusy(myCtrl) {
    if (ctrl === myCtrl) {
      streamingConv = null;
      setBusy(false);
      ctrl = null;
    }
  }

  async function send(opts) {
    const regen = !!(opts && opts.regen);   // 重新生成：提问已经在会话里了，只重跑这一轮
    const text = regen ? "" : $("input").value.trim();
    const atts = regen ? [] : pendingAtts.slice();
    const imgs = atts.filter((a) => a.kind === "image");
    const txts = atts.filter((a) => a.kind === "text");
    if (busy) return;
    if (!regen && !text && !atts.length) return;
    if (!modelId) {
      if (connecting) return;          // 防止两个 Ctrl+Enter/按钮同时 await connect
      connecting = true;
      try { await connect(); } finally { connecting = false; }
      if (!modelId) return;
    }
    // 先上锁再做任何 await：否则 buildSystem/maybeSummarize 期间用户能再发一条，
    // 两个流会互相覆盖 ctrl / streamingConv
    setBusy(true);
    streamingConv = conv().id;
    const myCtrl = new AbortController();
    ctrl = myCtrl;
    if (imgs.length && !visionOk()) {
      toast(I18N.t("当前模型不支持图片：先在控制台打开「视觉投影」并重启该模型"));
      releaseBusy(myCtrl);
      return;
    }
    // 会话之前用的是别的模型 → 发送前提醒（取消时输入框内容保持原样）
    {
      const prev = conv().model || lastAssistantModel(conv()) || "";
      if (prev && modelId && prev !== modelId) {
        const go = await dialog({
          title: I18N.t("这个会话换了模型"),
          body: '<div class="dlg-tip">' +
                I18N.t("本会话之前使用的是 <b>{prev}</b>，当前是 <b>{cur}</b>。",
                       { prev: esc(nameFor(prev)), cur: esc(nameFor(modelId)) }) + "</div>" +
                '<div class="hintx">' +
                I18N.t("换模型继续，上下文风格和能力会出现跳跃。建议先在控制台把模型换回「{prev}」，或新建一个会话再继续。",
                       { prev: esc(nameFor(prev)) }) + "</div>",
          ok: I18N.t("我已知晓，继续"),
          cancel: I18N.t("取消"),
          danger: false,
        });
        if (!go) {                // 取消：不发送、不清空输入
          releaseBusy(myCtrl);
          return;
        }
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
      releaseBusy(myCtrl);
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
          warn.textContent = "⚠ 达到 max_tokens 上限被截断（当前 " + maxtokFor(modelId) + "），可在控制台这张卡上改大";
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
                  if (ans.remember) {
                    const c0 = conv();
                    if (c0) {
                      const list = (c0.autoApprove || []).slice();
                      if (!list.includes(tc.function.name)) list.push(tc.function.name);
                      c0.autoApprove = list;
                    }
                  }
                  if (ans.remember || trust.ask !== "always") markAsked(askKeyFor(tc.function.name, args));
                  try { r = await apiPost("/api/tools/exec", { name: tc.function.name, args, level: effectivePerm(), role: roleOfAlias(modelId), workspace: sandboxRoot(), lang: I18N.getLang(), confirm: true }); }
                  catch (e) { r = { ok: false, error: String(e.message || e) }; }
                }
              } else {
                try { r = await apiPost("/api/tools/exec", { name: tc.function.name, args, level: effectivePerm(), role: roleOfAlias(modelId), workspace: sandboxRoot(), lang: I18N.getLang(), confirm: autoApproved(tc.function.name) }); }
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
        // 用户中止时会话可能刚好被删掉/切走（renderChat 已重建空线程），
        // 线程末尾就不一定是带 .bub 的消息行，这里要判空，否则会抛未捕获异常
        const last = $("thread").lastElementChild;
        const bub = last && last.querySelector(".bub");
        if (bub) bub.innerHTML += '<div style="color:var(--amber);font-size:11.5px;margin-top:6px">已停止</div>';
      } else {
        const last = $("thread").lastElementChild;
        const bub = last && last.querySelector(".bub");
        if (bub) {
          const em = String(e.message || e);
          const truncated = /parse tool call|parse_error|missing closing quote|truncat/i.test(em);
          const hint = truncated
            ? '<div style="color:var(--amber);font-size:11.5px;margin-top:6px">'
              + "看起来是模型输出被截断（单次生成上限 " + maxtokFor(modelId) + " token），工具调用参数不完整。"
              + "可以把任务拆小（例如分章写入），或在设置里调大 max_tokens。</div>"
            : "";
          bub.innerHTML =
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
