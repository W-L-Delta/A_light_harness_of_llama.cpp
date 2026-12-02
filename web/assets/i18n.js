// i18n.js —— 共享界面语言（简体中文 / English）
// 说明：聊天页与控制台共用；语言存在 localStorage，聊天设置保存后同步。
(function () {
  "use strict";
  const STORE_KEY = "llama-lang";
  const EN = Object.create(null);
  let lang = "zh";

  function normalize(v) {
    return String(v || "").toLowerCase().startsWith("en") ? "en" : "zh";
  }

  function readSaved() {
    try { return normalize(localStorage.getItem(STORE_KEY)); } catch (e) { return "zh"; }
  }

  function format(text, vars) {
    if (!vars) return text;
    return String(text).replace(/\{([A-Za-z0-9_]+)\}/g, (m, k) =>
      Object.prototype.hasOwnProperty.call(vars, k) ? String(vars[k]) : m);
  }

  function t(key, vars) {
    const source = String(key == null ? "" : key);
    const text = (lang === "en" && EN[source] != null) ? EN[source] : source;
    return format(text, vars);
  }

  function register(map) {
    for (const k of Object.keys(map || {})) EN[k] = map[k];
  }

  function apply(root) {
    const scope = root || document;
    scope.querySelectorAll("[data-i18n]").forEach((el) => {
      el.textContent = t(el.getAttribute("data-i18n"));
    });
    scope.querySelectorAll("[data-i18n-placeholder]").forEach((el) => {
      el.setAttribute("placeholder", t(el.getAttribute("data-i18n-placeholder")));
    });
    scope.querySelectorAll("[data-i18n-title]").forEach((el) => {
      el.setAttribute("title", t(el.getAttribute("data-i18n-title")));
    });
    if (document.documentElement) document.documentElement.lang = lang === "en" ? "en" : "zh-CN";
  }

  function setLang(next, opts) {
    const value = normalize(next);
    const changed = value !== lang;
    lang = value;
    if (!opts || opts.persist !== false) {
      try { localStorage.setItem(STORE_KEY, lang); } catch (e) {}
    }
    apply(document);
    if (changed) {
      document.dispatchEvent(new CustomEvent("llama-langchange", { detail: { lang } }));
    }
    return lang;
  }

  function init() {
    lang = readSaved();
    apply(document);
  }

  window.addEventListener("storage", (e) => {
    if (e.key === STORE_KEY && e.newValue) setLang(e.newValue, { persist: false });
  });
  document.addEventListener("DOMContentLoaded", init);

  window.I18N = {
    t, register, apply, setLang, init,
    getLang: () => lang,
    isEnglish: () => lang === "en",
    STORE_KEY,
  };
})();
