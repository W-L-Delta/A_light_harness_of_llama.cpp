(function () {
// tooltip.js —— 控制台页的主题化提示（和聊天页同一套逻辑，样式走 ui.css 的变量）
// 原理：hover 时把 title 摘下来放进 data-tip，原生黑框就不会再弹；移开再还原。

  let box = null;
  let timer = 0;
  let target = null;

  function ensure() {
    if (box && box.isConnected) return box;
    box = document.createElement("div");
    box.className = "tip";
    box.hidden = true;
    document.body.appendChild(box);
    return box;
  }

  function textOf(el) {
    const title = el.getAttribute("title");
    if (title && title.trim()) {
      el.setAttribute("data-tip", title);
      el.removeAttribute("title");
      return title.trim();
    }
    const saved = el.getAttribute("data-tip");
    return saved && saved.trim() ? saved.trim() : "";
  }

  function restore(el) {
    if (!el || !el.getAttribute) return;
    const saved = el.getAttribute("data-tip");
    if (saved != null && !el.getAttribute("title")) el.setAttribute("title", saved);
  }

  function place(el, text) {
    const tip = ensure();
    tip.textContent = text;
    tip.hidden = false;
    const r = el.getBoundingClientRect();
    const w = tip.offsetWidth;
    const h = tip.offsetHeight;
    let left = r.left + r.width / 2 - w / 2;
    left = Math.max(6, Math.min(left, window.innerWidth - w - 6));
    let top = r.top - h - 8;
    if (top < 6) top = r.bottom + 8;
    tip.style.left = Math.round(left) + "px";
    tip.style.top = Math.round(top) + "px";
  }

  function hide() {
    clearTimeout(timer);
    if (target) restore(target);
    target = null;
    if (box) box.hidden = true;
  }

  function over(e) {
    const el = e.target && e.target.closest ? e.target.closest("[title],[data-tip]") : null;
    if (!el) { hide(); return; }
    if (el === target) return;
    hide();
    if (e.relatedTarget && el.contains(e.relatedTarget)) return;
    const text = textOf(el);
    if (!text) return;
    target = el;
    timer = setTimeout(() => {
      if (target === el && el.isConnected) place(el, text);
    }, 220);
  }

  document.addEventListener("mouseover", over, true);
  document.addEventListener("mouseout", (e) => {
    if (!target) return;
    if (e.relatedTarget && target.contains(e.relatedTarget)) return;
    hide();
  }, true);
  window.addEventListener("scroll", hide, true);
  window.addEventListener("blur", hide);
  document.addEventListener("mousedown", hide, true);
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") hide(); }, true);
})();
