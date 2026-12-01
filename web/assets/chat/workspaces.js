// workspaces.js —— 总工作区 / 工作区目录 / 首次选择与迁移
// 说明：与同目录模块共享全局作用域（classic script），加载顺序见 HTML。
//
// 结构：总工作区（设置里唯一）→ 工作区（根下一级目录）→ 会话
// 旧结构的工作区允许保留原路径，标记 legacy；新建工作区一定在总工作区下。

  function rootWorkspace() {
    return String((state && state.settings && state.settings.rootWorkspace) || "").trim();
  }

  function wsFolderName(name) {
    let s = String(name || "").replace(/[\\/:*?"<>|]/g, "_").replace(/\s+/g, " ").trim();
    s = s.replace(/^[.\s]+|[.\s]+$/g, "");
    return s || "工作区";
  }

  function cleanRootPath(root) {
    let s = String(root || "").trim();
    if (/^[a-zA-Z]:[\\/]?$/.test(s)) return s.slice(0, 2) + "\\";
    s = s.replace(/[\\/]+$/, "");
    return s || "/";
  }

  function joinPath(root, name) {
    const base = String(root || "").replace(/[\\/]+$/, "");
    const sep = /^[a-zA-Z]:$/.test(base) || base.includes("\\") ? "\\" : "/";
    return base + sep + name;
  }


  function isUnderRoot(folder, root) {
    if (!folder || !root) return false;
    const p = normPath(folder), r = normPath(root);
    if (!r) return true;
    return p === r || p.startsWith(r + "/");
  }

  async function postJSON(url, body) {
    const r = await fetch(url, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
    });
    let j = {};
    try { j = await r.json(); } catch (e) {}
    if (!r.ok) throw new Error(j.error || ("HTTP " + r.status));
    return j;
  }

  async function fsEntries(path) {
    try {
      const j = await apiGet("/api/fs?path=" + encodeURIComponent(path));
      return j.entries || [];
    } catch (e) { return []; }
  }

  async function uniqueSubdir(root, name) {
    const base = wsFolderName(name);
    const names = new Set((await fsEntries(root)).map((e) => String(e.name || "").toLowerCase()));
    let candidate = base, i = 2;
    while (names.has(candidate.toLowerCase())) { candidate = base + "-" + i; i += 1; }
    return candidate;
  }

  async function ensureDir(path) {
    await postJSON("/api/fs/mkdir", { path });
  }

  async function askRoot(initial) {
    const box = await dialog({
      title: "选择总工作区",
      body: fieldHTML({ id: "rootPath", label: "总工作区", value: initial || "",
                        placeholder: "例如 D:\\llama工作区 或 /home/me/llama工作区",
                        button: { act: "pick", text: "浏览…" } }) +
            '<div class="dlg-tip">所有工作区都会作为子目录放在这里，会话本身仍存在面板数据里。' +
            '首次使用必须选择；点“退出”会先不启用工作区，可稍后在设置里补选。</div>',
      ok: "使用这个目录",
      cancel: "退出",
      onOpen(b, close) {
        b.querySelector('[data-act="pick"]').onclick = async () => {
          const p = await pickFolder(b.querySelector("#rootPath").value.trim());
          if (p) b.querySelector("#rootPath").value = p;
        };
        b.querySelector("[data-yes]").onclick = () => {
          const p = b.querySelector("#rootPath").value.trim();
          if (!p) { toast("请先选择目录"); return; }
          if (!/^([a-zA-Z]:[\\/]|\\\\|\/)/.test(p)) { toast("需要绝对路径"); return; }
          close(p);
        };
      },
    });
    return box ? String(box).trim() : null;
  }

  async function migrateDialog(root) {
    const items = [];
    for (const w of state.workspaces) {
      if (!w.folder || isUnderRoot(w.folder, root)) {
        if (w.folder) w.legacy = false;
        continue;
      }
      const entries = await fsEntries(w.folder);
      items.push({ w, count: entries.length });
    }
    if (!items.length) return;
    const body = '<div class="dlg-tip">这些工作区不在新总工作区下。勾选的会移动目录；不勾选的保留原路径，标记为「旧路径」。</div>' +
      items.map((it, i) =>
        `<label class="dlg-tip" style="display:flex;gap:8px;align-items:center">` +
        `<input type="checkbox" data-mv="${i}" checked> ${esc(it.w.name)} · ${it.count} 项` +
        `<span class="hintx" style="margin:0">${esc(it.w.folder)}</span></label>`).join("");
    const box = await dialog({
      title: "迁移工作区",
      body,
      ok: "迁移勾选的",
      cancel: "都不迁移",
      onOpen(b, close) {
        b.querySelector("[data-yes]").onclick = () => {
          const ids = Array.from(b.querySelectorAll("[data-mv]:checked")).map((x) => Number(x.dataset.mv));
          close({ ids });
        };
      },
    });
    const ids = box && box.ids ? box.ids : [];
    for (const it of items) {
      if (!ids.includes(items.indexOf(it))) { it.w.legacy = true; continue; }
      try {
        const sub = await uniqueSubdir(root, it.w.name);
        const dst = joinPath(root, sub);
        await postJSON("/api/fs/move", { src: it.w.folder, dst });
        it.w.folder = dst;
        it.w.legacy = false;
      } catch (e) {
        it.w.legacy = true;
        toast("迁移失败：" + it.w.name + "：" + e.message);
      }
    }
    save();
    renderAll();
  }

  async function createDefaultWorkspace(root) {
    const name = "默认工作区";
    const sub = await uniqueSubdir(root, name);
    const dst = joinPath(root, sub);
    await ensureDir(dst);
    const w = newWs(name, dst);
    state.workspaces.push(w);
    state.activeWs = w.id;
    state.activeConv = w.convs[0].id;
    return w;
  }

  async function applyRoot(root) {
    const clean = cleanRootPath(root);
    await ensureDir(clean);
    state.settings.rootWorkspace = clean;
    // 先落盘：迁移时后端只允许在新总工作区范围内移动目录
    save();
    await flush(true);
    if (!state.workspaces.length) {
      await createDefaultWorkspace(clean);
    } else {
      // 旧数据里没设文件夹的工作区：补到根下
      for (const w of state.workspaces) {
        if (!w.folder) {
          const sub = await uniqueSubdir(clean, w.name);
          const dst = joinPath(clean, sub);
          await ensureDir(dst);
          w.folder = dst;
          w.legacy = false;
        }
      }
      await migrateDialog(clean);
    }
    state.workspaces.forEach((w) => { if (!w.convs.length) w.convs.push(newConv()); });
    save();
    renderAll();
  }

  async function ensureRootAndMigrate() {
    let root = rootWorkspace();
    if (!root) {
      root = await askRoot("");
      if (!root) {
        toast("未设置总工作区，可稍后在设置里补选");
        return false;
      }
      try {
        await applyRoot(root);
      } catch (e) {
        toast("设置总工作区失败：" + (e && e.message ? e.message : e));
        return false;
      }
      return true;
    }
    if (!state.workspaces.length) {
      await createDefaultWorkspace(root);
      save();
    } else {
      for (const w of state.workspaces) {
        if (!w.folder) {
          const sub = await uniqueSubdir(root, w.name);
          const dst = joinPath(root, sub);
          await ensureDir(dst);
          w.folder = dst;
          w.legacy = false;
        } else {
          w.legacy = !isUnderRoot(w.folder, root);
        }
      }
    }
    state.workspaces.forEach((w) => { if (!w.convs.length) w.convs.push(newConv()); });
    save();
    return true;
  }

  async function createWorkspace(name) {
    let root = rootWorkspace();
    if (!root) {
      root = await askRoot("");
      if (!root) throw new Error("未设置总工作区");
      await applyRoot(root);
      root = rootWorkspace();
    }
    const sub = await uniqueSubdir(root, name);
    const dst = joinPath(root, sub);
    await ensureDir(dst);
    const w = newWs(name, dst);
    state.workspaces.push(w);
    state.activeWs = w.id;
    state.activeConv = w.convs[0].id;
    save();
    renderAll();
    return w;
  }
