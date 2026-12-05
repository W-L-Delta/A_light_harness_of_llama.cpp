// dropdown.js —— 控制台模块
// 说明：与同目录模块共享全局作用域（classic script），加载顺序见 HTML。
//
// 原生 <select> 的弹出层由浏览器/GTK 绘制，Linux 深色系统主题下会出现
// 「浅色页面 + 纯黑下拉框」的割裂（用户反馈）。这里把指定的 select 包一层
// 自绘菜单，颜色全部走控制台主题变量；原生 select 仍保留（值/change 都照旧）。
(function () {
  function sync(sel) {
    if (!sel || !sel._tlsel) return;
    const btn = sel._tlsel.btn;
    const opt = sel.options[sel.selectedIndex];
    btn.querySelector(".tlsel-label").textContent = opt ? opt.textContent : "";
    btn.disabled = !!sel.disabled;
    sel._tlsel.menu.querySelectorAll(".tlsel-item").forEach((it, i) => {
      it.classList.toggle("sel", i === sel.selectedIndex);
    });
  }

  function close(sel) {
    if (!sel || !sel._tlsel) return;
    sel._tlsel.menu.classList.remove("show");
    sel._tlsel.wrap.classList.remove("open");
  }

  function enhance(sel) {
    if (!sel || sel._tlsel) return sel;
    const wrap = document.createElement("span");
    wrap.className = "tlsel";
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

    Array.from(sel.options).forEach((opt, i) => {
      const it = document.createElement("div");
      it.className = "tlsel-item";
      it.setAttribute("role", "option");
      it.textContent = opt.textContent;
      it.dataset.index = String(i);
      it.addEventListener("click", (ev) => {
        ev.stopPropagation();
        if (sel.disabled) return;
        if (sel.selectedIndex !== i) {
          sel.selectedIndex = i;
          sel.dispatchEvent(new Event("change", { bubbles: true }));
        }
        close(sel);
        sync(sel);
      });
      menu.appendChild(it);
    });

    wrap.appendChild(btn);
    wrap.appendChild(menu);
    sel._tlsel = { wrap: wrap, btn: btn, menu: menu };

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
      document.querySelectorAll(".tlsel-menu.show").forEach((m) => {
        m.classList.remove("show");
        if (m.parentNode) m.parentNode.classList.remove("open");
      });
      if (open) {
        menu.classList.add("show");
        wrap.classList.add("open");
      }
    });
    sel.addEventListener("change", () => sync(sel));
    document.addEventListener("click", () => close(sel));
    document.addEventListener("keydown", (ev) => {
      if (ev.key === "Escape") close(sel);
    });
    sync(sel);
    return sel;
  }

  window.TLSelect = { enhance: enhance, sync: sync, close: close };
})();
