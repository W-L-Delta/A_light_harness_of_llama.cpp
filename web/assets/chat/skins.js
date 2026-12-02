/* 主题引擎 v3 —— 单一默认主题 + 每个模型卡自己的主题色（不再按模型「家族」切皮肤）
 *
 * 颜色优先级：当前模型卡配的 accent > 设置里的「默认主题色」> 默认主题（黑）
 * 背景图：当前模型卡配的背景（由面板提供 URL）；没有就不铺图，只留默认渐变。
 * 渐变（--bg0 / --bg1）保留，换模型/换主题色时仍然走 crossfade 过渡。
 */
(() => {
  const $ = (id) => document.getElementById(id);
  const LOGO_DIR = "/skins/";
  let manifest = null, curKey = "", curImage = "", active = 0, layers = [];

  function setVar(k, v) { if (v) document.documentElement.style.setProperty(k, v); }

  function hexToRgba(hex, a) {
    const m = /^#?([0-9a-f]{6})$/i.exec(String(hex || "").trim());
    if (!m) return "";
    const n = parseInt(m[1], 16);
    return "rgba(" + ((n >> 16) & 255) + ", " + ((n >> 8) & 255) + ", " + (n & 255) + ", " + a + ")";
  }

  // 只剩一个默认主题；manifest 保留 families 结构，兼容 /api/skins 的既有形状
  function skinFor() {
    if (!manifest || !manifest.families) return null;
    return manifest.families[manifest.fallback] || Object.values(manifest.families)[0] || null;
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

  // 接受完整 URL（模型卡背景来自面板），空串表示不铺图、只留渐变
  function crossfade(url) {
    const next_url = url || "";
    if (next_url === curImage) return;
    curImage = next_url;
    if (!layers.length) return;
    if (!next_url) { layers.forEach((l) => l.classList.remove("on")); return; }
    const next = layers[1 - active], prev = layers[active];
    next.style.backgroundImage = 'url("' + next_url + '")';
    next.classList.add("on");
    prev.classList.remove("on");
    active = 1 - active;
  }

  function applySkin(skin, accent, imageUrl) {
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
    crossfade(imageUrl || "");
    const tint = $("tint");
    if (tint) tint.style.opacity = imageUrl ? String(skin.tint || 0.55) : "1";
    const logo = $("brandLogo");
    if (logo && skin.logo) logo.src = LOGO_DIR + skin.logo;
    postTheme(skin);
  }

  function currentModel() {
    const sel = $("model");
    const stat = $("stat");
    if (!sel || !sel.value) return "";
    // 没连上时不认下拉里的旧值，避免显示上次模型的配色
    if (stat && stat.textContent !== I18N.t("已连接")) return "";
    return sel.value;
  }

  // 每个模型卡的主题：{accent, image}。由面板在 state 里下发，绑定到 window.__themeCfg
  function themeFor(model) {
    const map = window.__themeCfg || {};
    const hit = model && map[model];
    return hit && typeof hit === "object" ? hit : {};
  }

  function tick() {
    const skin = skinFor();
    if (!skin) return;
    const cfg = window.__skinCfg || {};
    const model = currentModel();
    const custom = themeFor(model);
    // 优先级：模型卡主题色 > 设置里的默认主题色 > 默认主题自带色
    const accent = custom.accent || cfg.accent || "";
    // sidecar 里的字段叫 background（不是 image）
    const imageUrl = custom.background || "";
    const brandName = $("brandName");
    if (brandName) {
      const label = skin.title || "llama.cpp";
      brandName.textContent = label;
      brandName.title = model ? (label + " · " + model) : label;
    }
    const key = accent + "|" + imageUrl + "|" + (skin.caption || "");
    if (key === curKey) return;
    curKey = key;
    applySkin(skin, accent, imageUrl);
  }

  async function boot() {
    layers = [$("bgA"), $("bgB")].filter(Boolean);
    await loadManifest();
    window.__skinRefresh = () => { curKey = ""; tick(); };
    window.__themeRefresh = () => { curKey = ""; tick(); };
    tick();
    setInterval(tick, 1500);
    const sel = $("model");
    if (sel) sel.addEventListener("change", () => { curKey = ""; tick(); });
  }

  boot();
})();
