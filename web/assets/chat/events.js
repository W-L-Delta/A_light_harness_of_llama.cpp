// events.js —— 对话页模块
// 说明：与同目录模块共享全局作用域（classic script），加载顺序见 HTML。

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
      <div class="profile-box">
        <div class="profile-head">我的资料</div>
        <div class="fld"><label>名字</label><input id="sUserName" maxlength="20" placeholder="我"></div>
        <div class="fld"><label>头像</label>
          <div class="rowline">
            <img id="sUserAvatarImg" class="av-preview" alt="">
            <button id="btnUserAvatar" type="button">上传…</button>
            <button id="btnUserAvatarReset" type="button">默认</button>
            <input type="file" id="userAvatarFile" accept="image/*" hidden>
          </div>
        </div>
        <div class="hintx profile-note">仅用于界面显示：名字和头像不会进入模型上下文，也不影响回答、权限或任何功能。</div>
      </div>
      <hr class="dlg-sep">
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
    $("accentHint").textContent = "跟随皮肤";
    state.settings.accent = "";
    $("sAccent").value = currentAccent();
    syncSkinCfg();
  };

  $("sSave").onclick = () => {
    const s = state.settings;
    s.system = $("sSystem").value;
    s.userName = ($("sUserName").value || "").trim();
    s.userAvatar = userAvatarDraft || "";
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
    userAvatarDraft = "";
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
