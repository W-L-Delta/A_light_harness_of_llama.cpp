// events.js —— 对话页模块
// 说明：与同目录模块共享全局作用域（classic script），加载顺序见 HTML。

  // ---------------- 事件 ----------------
  function updateToolHint() {
    const on = (toolCfg.tools || []).filter((t) => t.enabled).map((t) => t.name);
    const base = toolCfg.level === "off"
      ? I18N.t("关闭：新会话默认不带工具")
      : I18N.t("新会话默认 {perm}（{tools}）", { perm: permText(toolCfg.level), tools: on.join(" / ") });
    const root = sandboxRoot();
    let hint = base + I18N.t(" · 沙箱根 {root}", { root: root || "—" });
    if (!((ws() && ws().folder) || "").trim() && toolCfg.workspace_note) {
      hint += "（⚠ " + toolCfg.workspace_note + "）";
    }
    hint += I18N.t(" · 单个会话的权限在输入框左边的 🔒 按钮里改");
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
    if (e.isComposing || e.keyCode === 229) return;   // 输入法组合中（回车用于选词）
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
    // 有些平台只给 file:// 路径（在文件管理器里复制文件就属于这种）；
    // Windows 资源管理器给的是 C:\... 或 file:///C:/...，同样交给面板代读
    if (!files.length) {
      const raw = (cd.getData && (cd.getData("text/uri-list") || cd.getData("text/plain"))) || "";
      const path = localImagePath(raw);
      if (path) {
        e.preventDefault();
        await attachFromPath(path);
        return;
      }
      // 粘贴的是一整段话里夹着图片路径（很常见：先写问题，再粘路径）
      const hit = findImagePathInText(raw);
      if (hit) {
        e.preventDefault();
        const rest = raw.replace(hit.rawText, "").trim();
        if (rest) insertAtCursor(rest);
        await attachFromPath(hit.path);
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
  $("input").addEventListener("input", () => {
    autoGrow();
    // 草稿跟着会话走：实时记到当前会话上，切走/刷新都不会串
    const c = conv();
    if (c) { c.draft = $("input").value; save(); }
  });
  $("model").addEventListener("change", async (e) => {
    if (busy) {                             // 流式输出期间不允许切模型（下拉框同时也被禁用）
      e.target.value = conv().model || modelId;
      return;
    }
    const next = e.target.value;
    const prev = conv().model || modelId;
    const ok = await handleModelChange(next);
    if (!ok) e.target.value = prev;      // 取消/未载入 → 下拉回退
  });

  // 切换模型后的统一处理：可载入性检查 → 询问「单纯切换 / AI 间对话」→ 生效
  async function handleModelChange(next) {
    if (busy) return false;              // 输出中改 modelId 会让这一轮后续请求串模型
    const c = conv();
    const inst = (poolCfg.instances || {})[roleOfAlias(next)] || null;
    const resident = !!(inst && inst.running);
    if (resident) {
      // 常驻实例：base 由 currentBase() 按会话模型现算，这里只换模型
      modelId = next;
      c.model = next;
      save(); renderHeader();
      toast(I18N.t("已切到常驻实例：{name}（端口 {port}）", { name: nameFor(next), port: inst.port }));
      connect();          // 立刻连到新实例，不用等 8 秒轮询
      return true;
    }
    const loadable = loadedIds.has(next);
    if (!loadable) {
      const go = await dialog({
        title: I18N.t("这个模型还没载入"),
        body: `<div class="dlg-tip">` +
               I18N.t("「{name}」目前不在显存里，只有已载入的模型能直接切换。", { name: esc(nameFor(next)) }) +
               `</div><div class="hintx">` +
               (poolCfg.enabled
                 ? I18N.t("想让它随时可用：去控制台「加载的模型」里给它勾上「常驻」。否则需要把当前模型切成它并重启服务（20~40 秒）。")
                 : I18N.t("需要打开控制台把当前模型切到它并重启服务（大约 20–40 秒，视模型大小而定）。")) +
               `</div>`,
        ok: I18N.t("打开控制台"),
        cancel: I18N.t("取消"),
        danger: false,
      });
      if (go) openConsole();
      return false;
    }

    modelId = next;
    c.model = next;
    save(); renderHeader();
    toast(I18N.t("本会话模型：{name}", { name: nameFor(next) }));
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

  // 新建工作区：连点只允许一个在飞（会 await 弹窗 + 创建目录，不锁会叠弹窗/并发建目录）
  let wsNewBusy = false;
  $("wsNew").addEventListener("click", async () => {
    if (wsNewBusy) return;
    wsNewBusy = true;
    const newBtn = $("wsNew");
    if (newBtn) newBtn.disabled = true;
    try {
      const root = rootWorkspace();
      if (!root) { await ensureRootAndMigrate(); }
      const box = await dialog({
        title: I18N.t("新建工作区"),
        body: fieldHTML({ id: "nwName", label: I18N.t("名称"), value: I18N.t("工作区 {n}", { n: state.workspaces.length + 1 }) }) +
              '<div class="hintx">' + I18N.t("会在总工作区下创建同名子目录。") + '</div>',
        ok: I18N.t("创建"),
        onOpen(b, close) {
          b.querySelector("[data-yes]").onclick = () => {
            const name = b.querySelector("#nwName").value.trim() || I18N.t("工作区");
            close({ name });
          };
        },
      });
      if (!box) return;
      try {
        await createWorkspace(box.name);
      } catch (e) {
        toast(I18N.t("创建工作区失败：{msg}", { msg: e.message }));
      }
      $("input").focus();
    } finally {
      wsNewBusy = false;
      if (newBtn) newBtn.disabled = false;
    }
  });

  $("convNew").addEventListener("click", () => {
    saveDraft();
    const c = newConv();
    ws().convs.unshift(c);
    state.activeConv = c.id;
    save(); renderAll(); applyDraft(); $("input").focus();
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
    <div class="dlg-h"><span data-i18n="设置">设置</span><span class="spacer"></span><button class="ghost" data-close="1" data-i18n="关闭">关闭</button></div>
    <div class="dlg-b">
      <div class="profile-box">
        <div class="profile-head" data-i18n="我的资料">我的资料</div>
        <div class="fld"><label data-i18n="名字">名字</label><input id="sUserName" maxlength="20" data-i18n-placeholder="我" placeholder="我"></div>
        <div class="fld"><label data-i18n="头像">头像</label>
          <div class="rowline">
            <img id="sUserAvatarImg" class="av-preview" alt="">
            <button id="btnUserAvatar" type="button" data-i18n="上传…">上传…</button>
            <button id="btnUserAvatarReset" type="button" data-i18n="默认">默认</button>
            <input type="file" id="userAvatarFile" accept="image/*" hidden>
          </div>
        </div>
        <div class="hintx profile-note" data-i18n="仅用于界面显示：名字和头像不会进入模型上下文，也不影响回答、权限或任何功能。">仅用于界面显示：名字和头像不会进入模型上下文，也不影响回答、权限或任何功能。</div>
      </div>
      <hr class="dlg-sep">
      <div class="fld"><label data-i18n="默认主题色">默认主题色</label>
        <div class="rowline">
          <input id="sAccent" type="color" style="flex:0 0 60px;width:60px;height:32px;padding:2px;border-radius:6px;cursor:pointer">
          <button id="sAccentAuto" data-i18n="恢复默认（黑）">恢复默认（黑）</button>
          <span class="hintx" style="margin:0" id="accentHint">未设置（黑）</span>
        </div>
        <div class="hintx" data-i18n="模型卡没单独特配色时用这个；单个模型的配色在控制台「模型外观」里改。">模型卡没单独特配色时用这个；单个模型的配色在控制台「模型外观」里改。</div>
      </div>
      <div class="fld"><label data-i18n="默认强调色">默认强调色</label>
        <div class="rowline">
          <input id="sAccentColor" type="color" style="flex:0 0 60px;width:60px;height:32px;padding:2px;border-radius:6px;cursor:pointer">
          <button id="sAccentColorAuto" data-i18n="跟随主题色">跟随主题色</button>
          <span class="hintx" style="margin:0" id="accentColorHint">跟随主题色</span>
        </div>
        <div class="hintx" data-i18n="只影响有色的胶囊和按钮；未设置时跟随主题色。">只影响有色的胶囊和按钮；未设置时跟随主题色。</div>
      </div>
            <div class="fld"><label data-i18n="语言">语言</label>
        <select id="sLang">
          <option value="zh" data-i18n="简体中文">简体中文</option>
          <option value="en" data-i18n="English">English</option>
        </select>
        <div class="hintx" data-i18n="界面语言。技术日志、模型输出和部分动态技术文案仍保留原文。">界面语言。技术日志、模型输出和部分动态技术文案仍保留原文。</div>
      </div>
<div class="fld"><label data-i18n="总工作区">总工作区</label>
        <div class="rowline"><input id="sRootFolder"><button data-act="pickRoot" type="button" data-i18n="浏览…">浏览…</button><button id="sMigrateLegacy" type="button" disabled data-i18n="迁入旧路径">迁入旧路径</button></div>
        <div class="hintx" data-i18n="所有工作区都在这个目录下；修改时可选择是否迁移旧工作区。旧路径工作区也可以随时用右边按钮迁入当前总工作区。">所有工作区都在这个目录下；修改时可选择是否迁移旧工作区。旧路径工作区也可以随时用右边按钮迁入当前总工作区。</div>
      </div>
      <label class="dlg-tip" style="display:flex;align-items:center;gap:7px;margin:-4px 0 14px">
        <input type="checkbox" id="sWsListing" style="width:auto"> <span data-i18n="把目录清单放进上下文">把目录清单放进上下文</span>
      </label>
      <div class="fld"><label data-i18n="系统提示词">系统提示词</label><textarea id="sSystem" rows="3" style="width:100%"></textarea></div>
      <label class="dlg-tip" style="display:flex;align-items:center;gap:7px;margin:-4px 0 10px">
        <input type="checkbox" id="sShowSpaces" style="width:auto"> <span data-i18n="代码块里用「·」显示空格">代码块里用「·」显示空格</span>
      </label>
      <div class="hintx" id="sumHint">—</div>
      <div class="fld"><label data-i18n="新会话默认工具权限">新会话默认工具权限</label>
        <select id="sToolLevel">
          <option value="off" data-i18n="权限关闭">关闭</option>
          <option value="read" data-i18n="只读（列目录 / 读文件 / 搜索）">只读（列目录 / 读文件 / 搜索）</option>
          <option value="write" data-i18n="工作区可写（+ 写文件 / 改文件 / 删除）">工作区可写（+ 写文件 / 改文件 / 删除）</option>
          <option value="full" data-i18n="完全访问（+ 执行命令）">完全访问（+ 执行命令）</option>
        </select>
      </div>
      <div class="hintx" id="toolHint">—</div>
      <div class="hintx" id="modelPromptHint">—</div>
      <div class="hintx" data-i18n="temperature / top_p / 重复惩罚等采样参数，以及单轮回答 token 上限，都按模型存在控制台里。">temperature / top_p / 重复惩罚等采样参数，以及单轮回答 token 上限，都按模型存在控制台里。</div>
    </div>
    <div class="dlg-f">
      <button class="danger" id="sDelete" data-i18n="删除当前工作区">删除当前工作区</button><span class="spacer"></span>
      <button id="sReset" data-i18n="恢复默认">恢复默认</button><button class="primary" id="sSave" data-i18n="保存">保存</button>
    </div>
  </div>`;
  document.body.appendChild(setMask);
  if (window.I18N) I18N.apply(setMask);
  const setClose = () => { setMask.style.display = "none"; };
  // Esc 关闭设置弹窗（与 dialog 行为一致）：输入法组合中不关，
  // 更上层还开着子对话框时也不关（交给子对话框自己的 Esc 处理）
  function otherDialogOpen() {
    return Array.from(document.querySelectorAll(".dlg-mask")).some(
      (m) => m !== setMask && m.style.display !== "none");
  }
  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape") return;
    if (e.isComposing || e.keyCode === 229) return;   // 输入法取消候选时不关弹窗
    if (setMask.style.display === "none") return;
    if (otherDialogOpen()) return;
    e.preventDefault();
    setClose();
  });
  setMask.querySelector("[data-close]").onclick = setClose;
  setMask.addEventListener("mousedown", (e) => { if (e.target === setMask) setClose(); });
  setMask.querySelector('[data-act="pickRoot"]').onclick = async () => {
    const p = await pickFolder($("sRootFolder").value.trim());
    if (p) $("sRootFolder").value = p;
  };
  document.addEventListener("click", (e) => {
    const fly = $("modelsFlyout");
    if (fly && fly.open && !fly.contains(e.target)) fly.open = false;
  });

  $("btnUserAvatar").onclick = () => $("userAvatarFile").click();
  $("userAvatarFile").addEventListener("change", async () => {
    const f = $("userAvatarFile").files && $("userAvatarFile").files[0];
    if (!f) return;
    try {
      userAvatarDraft = await resizeImageToDataUrl(f, 128);
      $("sUserAvatarImg").src = userAvatarDraft;
    } catch (e) {
      toast("头像读取失败：" + e.message);
    }
    $("userAvatarFile").value = "";
  });
  $("btnUserAvatarReset").onclick = () => {
    userAvatarDraft = "";
    $("sUserAvatarImg").src = "/assets/avatars/user.png";
  };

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
    $("accentHint").textContent = "未设置（黑）";
    state.settings.accent = "";
    $("sAccent").value = currentAccent();
    syncSkinCfg();
  };
  $("sAccentColor").addEventListener("input", () => {
    accentColorCustom = true;
    $("accentColorHint").textContent = "自定义";
    state.settings.accentColor = $("sAccentColor").value;
    syncSkinCfg();
  });
  $("sAccentColorAuto").onclick = () => {
    accentColorCustom = false;
    $("accentColorHint").textContent = "跟随主题色";
    state.settings.accentColor = "";
    $("sAccentColor").value = currentAccent();
    syncSkinCfg();
  };

  // 旧路径工作区迁入入口：复用 migrateDialog，正常保存流程不受影响
  let migrateLegacyBusy = false;
  $("sMigrateLegacy").onclick = async () => {
    if (migrateLegacyBusy) return;
    const current = rootWorkspace();
    const typed = ($("sRootFolder").value || "").trim();
    if (!current) { toast("请先设置总工作区"); return; }
    if (typed && typed !== current) { toast("总工作区改过了，请先保存再迁入旧工作区"); return; }
    migrateLegacyBusy = true;
    const btn = $("sMigrateLegacy");
    if (btn) btn.disabled = true;
    try {
      await migrateLegacyEntry(current);
    } finally {
      migrateLegacyBusy = false;
      if (typeof refreshMigrateLegacyBtn === "function") refreshMigrateLegacyBtn();
      else if (btn) btn.disabled = false;
    }
  };

  // 保存设置：连点保护 + 先校验后赋值（校验失败时不动任何内存字段）
  let sSaving = false;
  $("sSave").onclick = async () => {
    if (sSaving) return;
    const root = ($("sRootFolder").value || "").trim();
    if (!root) { toast("请先选择总工作区"); return; }
    if (!/^([a-zA-Z]:[\\/]|\\\\|\/)/.test(root)) { toast("总工作区需要绝对路径"); return; }
    if (isFilesystemRoot(root)) { toast("总工作区不能是盘符根/文件系统根，请选一个子目录"); return; }

    sSaving = true;
    const saveBtn = $("sSave");
    if (saveBtn) { saveBtn.disabled = true; saveBtn.textContent = "保存中…"; }
    try {
      // 校验通过后才改内存字段：以前先赋值后校验 root，保存失败时
      // system/skin 等字段已被改掉，会被下一次任意 save() 顺带写盘。
      // 先快照表单：applyRoot 内部会 renderAll/fillSettings，不能让它把用户
      // 尚未保存的 system/skin/头像等编辑覆盖掉。
      const draft = {
        system: $("sSystem").value,
        userName: ($("sUserName").value || "").trim(),
        userAvatar: userAvatarDraft || "",
        showSpaces: $("sShowSpaces").checked,
        accent: accentCustom ? ($("sAccent").value || "") : "",
    accentColor: accentColorCustom ? ($("sAccentColor").value || "") : "",
        includeListing: $("sWsListing").checked,
        language: $("sLang").value === "en" ? "en" : "zh",
      };
      const w = ws();
      let migration = null;
      if (root !== rootWorkspace()) {
        try {
          migration = await applyRoot(root);
        } catch (e) {
          toast("修改总工作区失败：" + e.message);
          return;
        }
      }
      const s = state.settings;
      s.system = draft.system;
      s.userName = draft.userName;
      s.userAvatar = draft.userAvatar;
      s.showSpaces = draft.showSpaces;
      s.skin = draft.skin;
      s.accent = draft.accent;
    s.accentColor = draft.accentColor;
      s.language = draft.language;
      w.includeListing = draft.includeListing;
      I18N.setLang(draft.language, { persist: true });

      save(); syncSkinCfg(); renderAll(); connect(); setClose();
      // 迁移失败/目录缺失的提示放在最后，不能被「设置已保存」覆盖
      toast(migrationSummary(migration, "设置已保存") || "设置已保存");
    } finally {
      sSaving = false;
      if (saveBtn) { saveBtn.disabled = false; saveBtn.textContent = "保存"; }
    }
  };
  $("sReset").onclick = () => {
    const keepRoot = state.settings.rootWorkspace || "";
    state.settings = Object.assign({}, DEF_SETTINGS, { rootWorkspace: keepRoot });
    accentCustom = false;
    userAvatarDraft = "";
    I18N.setLang("zh", { persist: true });
    save(); syncSkinCfg(); renderAll(); connect(); toast(I18N.t("已恢复默认设置"));
  };
  $("sDelete").onclick = async () => {
    const w = ws();
    if (state.workspaces.length <= 1) { toast("至少保留一个工作区"); return; }
    const ok = await confirmDlg(I18N.t("删除工作区"), I18N.t("删除「{name}」及其 {n} 个会话？此操作不可撤销。", { name: w.name, n: w.convs.length }));
    if (!ok) return;
    state.workspaces = state.workspaces.filter((x) => x.id !== w.id);
    state.activeWs = state.workspaces[0].id;
    state.activeConv = state.workspaces[0].convs[0].id;
    save(); renderAll(); setClose();
  };
