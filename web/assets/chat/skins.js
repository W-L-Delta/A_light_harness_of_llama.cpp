/* 皮肤引擎 v2：按模型家族（deepseek / qwen / 其他）切换主题、对话区背景图与品牌图标 */
(() => {
  const $ = (id) => document.getElementById(id);
  const LOGO_DIR = "/skins/";
  let manifest = null, curKey = "", curImage = "", active = 0, layers = [];

  function setVar(k, v) { if (v) document.documentElement.style.setProperty(k, v); }

  // 家族别名表：模型 id、别名、文件名都可能出现，尽量都认得
  const FAMILY_ALIASES = {
    deepseek: ["deepseek", "deep-seek", "r1-distill", "qwq-32b-deepseek"],
    qwen: ["qwen", "qwq", "tongyi", "通义"],
  };
  function normName(v) {
    return String(v || "").toLowerCase().replace(/[\s_]+/g, "-");
  }
  function matchFamily(v) {
    const m = normName(v);
    if (!m) return "";
    for (const fam of Object.keys(FAMILY_ALIASES)) {
      if (m.includes(fam)) return fam;
      for (const alias of FAMILY_ALIASES[fam]) { if (m.includes(alias)) return fam; }
    }
    return "";
  }
  function familyOf(model) {
    // 1) 下拉里的模型 id  2) 服务端实际加载的模型文件 / 面板报告的名字
    const sources = [model];
    try { if (window.__modelHints) sources.push.apply(sources, window.__modelHints); } catch (e) {}
    for (const src of sources) {
      const hit = matchFamily(src);
      if (hit) return hit;
    }
    return "none";
  }
  function hexToRgba(hex, a) {
    const m = /^#?([0-9a-f]{6})$/i.exec(String(hex || "").trim());
    if (!m) return "";
    const n = parseInt(m[1], 16);
    return "rgba(" + ((n >> 16) & 255) + ", " + ((n >> 8) & 255) + ", " + (n & 255) + ", " + a + ")";
  }
  function skinFor(family) {
    if (!manifest || !manifest.families) return null;
    return manifest.families[family] || manifest.families[manifest.fallback] || null;
  }
  async function loadManifest() {
    try {
      const r = await fetch("/api/skins", { cache: "no-store" });
      if (r.ok) manifest = await r.json();
    } catch (e) { manifest = null; }
  }
  function postTheme(skin) {
    const wv = window.chrome && window.chrome.webview;
    if (!wv) return;
    try {
      wv.postMessage(JSON.stringify({
        type: "theme",
        caption: skin.caption,
        text: skin.text,
        border: skin.border || "#1e2632",
        accent: skin.accent
      }));
    } catch (e) {}
  }
  function crossfade(image) {
    if (image === curImage) return;
    curImage = image;
    if (!image) { layers.forEach((l) => l.classList.remove("on")); return; }
    const next = layers[1 - active], prev = layers[active];
    next.style.backgroundImage = 'url("' + "/skins/" + image + '")';
    next.classList.add("on");
    prev.classList.remove("on");
    active = 1 - active;
  }
  function applySkin(skin, accent) {
    if (!skin) return;
    setVar("--bg", skin.bg0);
    setVar("--bg0", skin.bg0);
    setVar("--bg1", skin.bg1);
    setVar("--panel", skin.panel);
    setVar("--panel2", skin.panel2);
    setVar("--line", skin.line);
    setVar("--line2", skin.line2);
    setVar("--text", skin.text);
    setVar("--dim", skin.dim);
    setVar("--accent", (accent || skin.accent));
    setVar("--accent-soft", accent ? (hexToRgba(accent, 0.18) || skin.accentSoft) : skin.accentSoft);
    setVar("--user-bg", skin.userBg);
    setVar("--user-line", skin.userLine);
    crossfade(skin.image || "");
    const tint = $("tint");
    if (tint) tint.style.opacity = skin.image ? String(skin.tint || 0.55) : "1";
    const logo = $("brandLogo");
    if (logo && skin.logo) logo.src = LOGO_DIR + skin.logo;
    postTheme(skin);
  }
  function tick() {
    const sel = $("model");
    const stat = $("stat");
    const connected = stat ? stat.textContent === I18N.t("已连接") : true;
    const model = connected && sel && sel.value ? sel.value : "";
    const cfg = window.__skinCfg || {};
    const forced = new URLSearchParams(location.search).get("family");
    const picked = cfg.skin && cfg.skin !== "auto" ? cfg.skin : "";
    const accent = cfg.accent || "";
    const autoFamily = familyOf(model);
    const family = forced || picked || autoFamily;
    const skin = skinFor(family);
    if (!skin) return;
    const brandName = $("brandName");
    if (brandName) {
      const label = skin.title || "llama.cpp";
      brandName.textContent = label;
      brandName.title = model ? (label + " · " + model) : label;
    }
    const key = family + "|" + (skin.image || "") + "|" + (skin.caption || "") + "|" + accent
      + "|";
    if (key === curKey) return;
    curKey = key;
    applySkin(skin, accent);
  }
  async function boot() {
    layers = [$("bgA"), $("bgB")].filter(Boolean);
    await loadManifest();
    window.__skinRefresh = () => { curKey = ""; tick(); };
    tick();
    setInterval(tick, 1500);
    const sel = $("model");
    if (sel) sel.addEventListener("change", tick);
  }
  boot();
})();
