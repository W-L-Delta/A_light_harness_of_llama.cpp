(function () {
// tools-policy.js —— 工具策略与权限（分级 / 风险 / 信任等级 / 会话权限菜单）
// 说明：与同目录模块共享全局作用域（classic script）。
//       必须在 tools.js 之前加载（chat.html 的顺序 + 26-update-ui.sh 的清单同步）。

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

  // ---- 显式导出：classic script 之间只通过这份清单通信 ----
  window.loadTools = loadTools;
  window.toolMeta = toolMeta;
  window.normPath = normPath;
  window.sandboxRoot = sandboxRoot;
  window.outsideWorkspace = outsideWorkspace;
  window.trustPolicy = trustPolicy;
  window.toolKind = toolKind;
  window.riskOf = riskOf;
  window.askedKinds = askedKinds;
  window.markAsked = markAsked;
  window.shouldAsk = shouldAsk;
  window.askKeyFor = askKeyFor;
  window.permText = permText;
  window.permDesc = permDesc;
  window.convPerm = convPerm;
  window.cardOf = cardOf;
  window.cardCeiling = cardCeiling;
  window.effectivePerm = effectivePerm;
  window.permTools = permTools;
  window.updatePermChip = updatePermChip;
  window.closePermMenu = closePermMenu;
  window.openPermMenu = openPermMenu;
  window.IS_WINDOWS = IS_WINDOWS;
  window.TOOL_KIND = TOOL_KIND;
  window.KIND_LABEL = KIND_LABEL;
  window.KIND_RISK = KIND_RISK;
  window.RISK_LABEL = RISK_LABEL;
  window.TRUST_LABEL = TRUST_LABEL;
  window.ASK_LABEL = ASK_LABEL;
  window.PERM_RANK = PERM_RANK;
  window.PERM_LABEL = PERM_LABEL;
  window.PERM_DESC = PERM_DESC;
  // 可变量用访问器导出：别的文件赋值也能落到本文件的闭包里
  Object.defineProperty(window, "toolCfg", {
    get: () => toolCfg, set: (v) => { toolCfg = v; }, configurable: true,
  });
  Object.defineProperty(window, "connecting", {
    get: () => connecting, set: (v) => { connecting = v; }, configurable: true,
  });
})();
