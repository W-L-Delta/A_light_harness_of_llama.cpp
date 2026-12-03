(function () {
// send.js —— 对话页模块
// 说明：与同目录模块共享全局作用域（classic script），加载顺序见 HTML。

  // ---------------- 发送 ----------------
  let listingCache = { path: "", at: 0, text: "" };
  // 目录清单里的分隔符跟随路径本身：Windows 用 \，POSIX 用 /（以前 Linux 也显示反斜杠）
  function localPathSep(path) {
    const p = String(path || "");
    if (/^[a-zA-Z]:[\\/]/.test(p) || p.indexOf("\\") >= 0) return "\\";
    return "/";
  }
  async function dirListing(path) {
    const now = Date.now();
    if (listingCache.path === path && now - listingCache.at < 20000) return listingCache.text;
    const j = await apiGet("/api/fs?path=" + encodeURIComponent(path));
    // 后端回落到别的目录时不能把它的条目当成本目录的清单
    if (j && (j.fell_back || j.exists === false || j.error)) return "";
    const sep = localPathSep(j && j.path ? j.path : path);
    const dirs = (j.entries || []).filter((e) => e.dir).map((e) => e.name + sep);
    const files = (j.entries || []).filter((e) => !e.dir).map((e) => e.name);
    const text = [].concat(dirs.slice(0, 40), files.slice(0, 40)).join("\n");
    listingCache = { path, at: now, text };
    return text;
  }
  async function buildSystem() {
    // 注意：userName / userAvatar 是纯显示字段，绝不能拼进系统提示词或消息里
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
    // 发送按钮保持可用：忙碌时按它就是「排队」，本轮结束后自动发
    $("btnStop").disabled = !on;
    const sendBtn = $("btnSend");
    if (sendBtn) {
      sendBtn.disabled = false;
      sendBtn.dataset.i18n = on ? "排队" : "发送";
      sendBtn.textContent = I18N.t(on ? "排队" : "发送");
    }
    // 流式输出期间禁止切换模型：中途改 modelId 会让这一轮后续请求串模型
    const sel = $("model");
    if (sel) sel.disabled = on;
    if (!on) {
      // 收尾时焦点可能落在刚被禁用的停止按钮上：交还输入框
      const a = document.activeElement;
      if (!a || a === document.body || a.id === "btnStop" || a.id === "btnSend") {
        $("input").focus();
      }
    }
    if (typeof renderQueue === "function") renderQueue();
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

  // ---------------- 本地图片路径识别 ----------------
  // 浏览器读不了 file://，粘贴/拖放时给的常常是本地路径或 file:// URI。
  // Linux 只认 POSIX 绝对路径（保持原有行为）；Windows 额外支持 C:\...、D:/...、
  // file:///C:/...、\\server\share\...，统一成正斜杠后交给 /api/fs/attach。
  function isWinClient() {
    return /Windows/i.test(navigator.userAgent || "");
  }
  const IMG_EXT_RE = /\.(png|jpe?g|webp|gif|bmp)$/i;

  // file:///C:/a/b.png → C:/a/b.png；file:///home/me/a.png → /home/me/a.png
  function fileUriToLocal(t) {
    let rest = String(t).slice(5);                    // 去掉 "file:"
    if (rest.startsWith("//")) rest = rest.slice(2);  // file:///C:/x → /C:/x
    if (/^localhost\//i.test(rest)) rest = "/" + rest.slice(10);
    try { rest = decodeURIComponent(rest); } catch (e) { /* 保留原样 */ }
    if (/^\/[a-zA-Z]:[\\/]/.test(rest)) rest = rest.slice(1);   // file:///C:/x → C:/x
    if (isWinClient() && rest && !rest.startsWith("/") && !/^[a-zA-Z]:[\\/]/.test(rest)) {
      rest = "//" + rest;                             // file://server/share/x → UNC
    }
    return rest;
  }

  function normalizeLocalImagePath(raw) {
    let t = String(raw || "").trim();
    if (!t) return "";
    t = t.split(/\r?\n/)[0].trim();                   // 多行粘贴只取第一行
    t = t.replace(/^["'<]+|["'>]+$/g, "").trim();     // 资源管理器「复制为路径」带引号
    if (!t) return "";
    if (/^file:/i.test(t)) t = fileUriToLocal(t).trim();
    if (!t || !IMG_EXT_RE.test(t)) return "";
    if (isWinClient()) {
      if (/^[a-zA-Z]:[\\/]/.test(t) || t.startsWith("\\\\")) {
        t = t.replace(/\\/g, "/");                    // 统一分隔符再交给后端
      } else if (!t.startsWith("/")) {
        return "";                                    // 相对路径不认
      }
    } else if (!t.startsWith("/")) {
      return "";                                      // Linux：行为不变，只认 / 开头
    }
    return t;
  }

  // 兼容旧调用点：从 file:// URI 或纯路径里取出本地图片路径
  function localImagePath(raw) {
    return normalizeLocalImagePath(raw);
  }

  // 整段文字里夹着图片路径（先写问题再粘路径）：返回 { path, rawText }
  function findImagePathInText(raw) {
    const text = String(raw || "");
    if (!text) return null;
    // Windows 盘符/UNC 优先：否则 "C:/a/b.png" 会被 POSIX 规则从 "/a/b.png" 处截掉盘符
    // 必须从行首/空白/引号/括号开始，避免把 https:// 里的 "s:/" 误认成盘符
    if (isWinClient()) {
      let w = /(?:^|[\s"'“”‘’(（\[<])((?:[a-zA-Z]:[\\/]|\\\\\\)[^\r\n"<>|]*?\.(?:png|jpe?g|webp|gif|bmp))/i.exec(text);
      if (w) {
        const p = normalizeLocalImagePath(w[1]);
        if (p) return { path: p, rawText: w[1] };
      }
    }
    // POSIX：路径里允许空格/中文（沿用旧正则，Linux 行为不变）
    const m = /((?:\/[\w\u4e00-\u9fff .()\-]+)+\.(?:png|jpe?g|webp|gif|bmp))/i.exec(text);
    if (m) {
      const p = normalizeLocalImagePath(m[1]);
      if (p) return { path: p, rawText: m[1] };
    }
    return null;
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
    const target = normalizeLocalImagePath(path) || String(path || "").trim();
    if (!target) { toast("无法识别这个图片路径"); return; }
    try {
      const r = await fetch("/api/fs/attach?path=" + encodeURIComponent(target));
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

  // ---- 显式导出：classic script 之间只通过这份清单通信 ----
  window.localPathSep = localPathSep;
  window.dirListing = dirListing;
  window.buildSystem = buildSystem;
  window.countTurns = countTurns;
  window.splitIndex = splitIndex;
  window.summarizeHistory = summarizeHistory;
  window.ctxRatio = ctxRatio;
  window.summarizeNow = summarizeNow;
  window.maybeSummarize = maybeSummarize;
  window.autoTitle = autoTitle;
  window.setBusy = setBusy;
  window.stopStream = stopStream;
  window.showImage = showImage;
  window.attachLabel = attachLabel;
  window.renderAttach = renderAttach;
  window.downscale = downscale;
  window.uiLog = uiLog;
  window.isWinClient = isWinClient;
  window.fileUriToLocal = fileUriToLocal;
  window.normalizeLocalImagePath = normalizeLocalImagePath;
  window.localImagePath = localImagePath;
  window.findImagePathInText = findImagePathInText;
  window.shrinkDataUrl = shrinkDataUrl;
  window.attachFromPath = attachFromPath;
  window.addFiles = addFiles;
  window.visionOk = visionOk;
  window.TEXT_EXT = TEXT_EXT;
  window.IMG_EXT_RE = IMG_EXT_RE;
  // 可变量用访问器导出：别的文件赋值也能落到本文件的闭包里
  Object.defineProperty(window, "listingCache", {
    get: () => listingCache, set: (v) => { listingCache = v; }, configurable: true,
  });
  Object.defineProperty(window, "pendingAtts", {
    get: () => pendingAtts, set: (v) => { pendingAtts = v; }, configurable: true,
  });
  Object.defineProperty(window, "lightboxBound", {
    get: () => lightboxBound, set: (v) => { lightboxBound = v; }, configurable: true,
  });
})();
