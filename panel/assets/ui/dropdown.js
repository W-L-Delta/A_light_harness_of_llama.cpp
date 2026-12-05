// dropdown.js —— 控制台模块
// 说明：与同目录模块共享全局作用域（classic script），加载顺序见 HTML。
//
// 原生 <select> 的弹出层由浏览器/GTK 绘制，Linux 深色系统主题下会出现
// 「浅色页面 + 纯黑下拉框」的割裂（用户反馈）。这里把所有 select 包一层
// 自绘菜单，颜色全部走控制台主题变量；原生 select 仍保留（值/change 都照旧）。
// 动态插入的弹窗（一键推荐、新建模型卡）由 MutationObserver 自动接管。
(function () {
  let docObserver = null;

  function sync(sel) {
    if (!sel || !sel._tlsel) return;
    const btn = sel._tlsel.btn;
    const opt = sel.options[sel.selectedIndex];
    btn.querySelector(".tlsel-label").textContent = opt ? opt.textContent : "";
    btn.disabled = !!sel.disabled;
    Array.from(sel._tlsel.menu.children).forEach((it, i) => {
      const on = i === sel.selectedIndex;
      it.classList.toggle("sel", on);
      it.setAttribute("aria-selected", on ? "true" : "false");
    });
  }

  function buildMenu(sel) {
    if (!sel || !sel._tlsel) return;
    const menu = sel._tlsel.menu;
    menu.innerHTML = "";
    Array.from(sel.options).forEach((opt, i) => {
      const it = document.createElement("div");
      it.className = "tlsel-item" + (opt.disabled ? " disabled" : "");
      it.setAttribute("role", "option");
      it.textContent = opt.textContent;
      it.dataset.index = String(i);
      it.addEventListener("click", (ev) => {
        ev.stopPropagation();
        if (sel.disabled || opt.disabled) return;
        if (sel.selectedIndex !== i) {
          sel.selectedIndex = i;
          // 模拟原生 <select> 的用户选择：先 input 后 change，两个都冒泡。
          // 以前只派发 change，监听 input 的模块收不到更新——「自定义」信任里选完
          // 「只问高危」后 trustDraft 不更新，2.5s 轮询又用服务端旧值把下拉弹回去。
          sel.dispatchEvent(new Event("input", { bubbles: true }));
          sel.dispatchEvent(new Event("change", { bubbles: true }));
        }
        close(sel);
        sync(sel);
      });
      menu.appendChild(it);
    });
  }

  function refresh(sel) {
    if (!sel || !sel._tlsel) return;
    buildMenu(sel);
    sync(sel);
  }

  function close(sel) {
    if (!sel || !sel._tlsel) return;
    sel._tlsel.menu.classList.remove("show");
    sel._tlsel.wrap.classList.remove("open");
  }

  function closeAll() {
    document.querySelectorAll(".tlsel-menu.show").forEach((m) => {
      m.classList.remove("show");
    });
    document.querySelectorAll(".tlsel.open").forEach((w) => w.classList.remove("open"));
  }

  function placeMenu(sel) {
    const btn = sel._tlsel.btn;
    const menu = sel._tlsel.menu;
    const r = btn.getBoundingClientRect();
    menu.style.minWidth = Math.max(80, r.width) + "px";
    menu.style.left = "0px";
    menu.style.top = "0px";
    // 先显示再量高度，避免弹层被对话框的 overflow:auto 裁掉
    menu.classList.add("show");
    const w = menu.offsetWidth;
    const h = menu.offsetHeight;
    let left = r.left;
    let top = r.bottom + 4;
    if (top + h > window.innerHeight - 8) top = r.top - h - 4;
    if (left + w > window.innerWidth - 8) left = Math.max(8, window.innerWidth - w - 8);
    menu.style.left = Math.max(8, left) + "px";
    menu.style.top = Math.max(8, top) + "px";
  }

  function enhance(sel) {
    if (!sel || sel._tlsel) return sel;
    if (sel.multiple || Number(sel.size) > 1) return sel;
    const wrap = document.createElement("span");
    wrap.className = "tlsel";
    // 保留原来的布局意图（有的 select 在 flex 行里靠 flex:1 / width 撑开）
    if (sel.style) {
      if (sel.style.width) wrap.style.width = sel.style.width;
      if (sel.style.flex) wrap.style.flex = sel.style.flex;
    }
    sel.parentNode.insertBefore(wrap, sel);
    wrap.appendChild(sel);

    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "tlsel-btn";
    btn.setAttribute("aria-haspopup", "listbox");
    btn.innerHTML = '<span class="tlsel-label"></span><span class="tlsel-caret">▾</span>';

    const menu = document.createElement("div");
    menu.className = "tlsel-menu";
    menu.setAttribute("role", "listbox");

    wrap.appendChild(btn);
    document.body.appendChild(menu);   // 挂 body：不被对话框/卡片的 overflow 裁掉
    sel._tlsel = { wrap: wrap, btn: btn, menu: menu };
    sel.tabIndex = -1;   // 原生 select 被藏起来了，Tab 只停在按钮上

    // 代码里直接 `sel.value = x` 时也刷新按钮文案
    const proto = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, "value");
    if (proto && proto.get && proto.set) {
      Object.defineProperty(sel, "value", {
        configurable: true,
        get() { return proto.get.call(sel); },
        set(v) { proto.set.call(sel, v); sync(sel); },
      });
    }

    btn.addEventListener("click", (ev) => {
      ev.stopPropagation();
      const open = !menu.classList.contains("show");
      closeAll();
      if (open) {
        buildMenu(sel);
        placeMenu(sel);
        wrap.classList.add("open");
      }
    });
    sel.addEventListener("change", () => sync(sel));
    document.addEventListener("click", () => close(sel));
    document.addEventListener("keydown", (ev) => {
      if (ev.key === "Escape") close(sel);
    });
    // 选项是后来填进去的（模型卡、推荐弹窗）：选项一变就重建菜单
    const mo = new MutationObserver(() => refresh(sel));
    mo.observe(sel, { childList: true, subtree: true, attributes: true, attributeFilter: ["disabled"] });
    sel._tlsel.mo = mo;

    buildMenu(sel);
    sync(sel);
    return sel;
  }

  function enhanceAll(root) {
    if (!root || root.nodeType !== 1) return;
    if (root.tagName === "SELECT") enhance(root);
    if (!root.querySelectorAll) return;
    root.querySelectorAll("select").forEach(enhance);
  }

  function start() {
    enhanceAll(document.body || document.documentElement);
    // 滚动/缩放后按钮位置变了，菜单跟着关掉，避免悬空
    document.addEventListener("scroll", (ev) => {
      if (ev.target && ev.target.closest && ev.target.closest(".tlsel-menu")) return;
      closeAll();
    }, true);
    window.addEventListener("resize", closeAll);
    if (docObserver) return;
    docObserver = new MutationObserver((muts) => {
      muts.forEach((m) => {
        (m.addedNodes || []).forEach((n) => {
          if (n.nodeType === 1) enhanceAll(n);
        });
      });
    });
    docObserver.observe(document.body || document.documentElement, { childList: true, subtree: true });
  }

  window.TLSelect = { enhance: enhance, refresh: refresh, sync: sync, enhanceAll: enhanceAll, start: start };
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start);
  else start();
})();
