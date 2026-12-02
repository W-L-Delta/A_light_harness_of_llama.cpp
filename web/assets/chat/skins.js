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
    if (!skin) return;
    window.__lastThemePayload = skin;      // 便于自检：确认发出去的是 hex
    const wv = window.chrome && window.chrome.webview;
    if (!wv) return;
    try {
      wv.postMessage(JSON.stringify({
        type: "theme",
        caption: skin.caption,
        text: skin.text,
        border: skin.border || "#1e2632",
        accent: skin.accent,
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

  // 把「一个主题色」推导成整套配色。
  // 亮/暗由底色明度决定：深色底配浅字，浅色底配深字（文字始终是 tinted 中性色，不是纯黑纯白）。
  const VARS = ["--bg", "--bg0", "--bg1", "--panel", "--panel2", "--line", "--line2",
    "--text", "--dim", "--dim2", "--accent", "--accent-soft", "--user-bg", "--user-line",
    "--border", "--caption",
    // 语义变量：控件底色 / 悬停 / 深底 / 强调色上的文字 / 危险色 / 条纹
    "--field", "--hover", "--sunken", "--accent-fg", "--accent-text",
    "--danger-bg", "--danger-line", "--danger-fg", "--stripe"];

  function hexToHsl(hex) {
    const m = /^#?([0-9a-f]{6})$/i.exec(String(hex || "").trim());
    if (!m) return null;
    const n = parseInt(m[1], 16);
    const r = ((n >> 16) & 255) / 255, g = ((n >> 8) & 255) / 255, b = (n & 255) / 255;
    const max = Math.max(r, g, b), min = Math.min(r, g, b);
    const l = (max + min) / 2;
    let h = 0, s = 0;
    if (max !== min) {
      const d = max - min;
      s = l > 0.5 ? d / (2 - max - min) : d / (max + min);
      if (max === r) h = ((g - b) / d + (g < b ? 6 : 0));
      else if (max === g) h = ((b - r) / d + 2);
      else h = ((r - g) / d + 4);
      h *= 60;
    }
    return { h, s: s * 100, l: l * 100 };
  }
  const hsl = (h, s, l) => "hsl(" + h.toFixed(0) + ", " + Math.max(0, Math.min(100, s)).toFixed(0) + "%, "
    + Math.max(0, Math.min(100, l)).toFixed(0) + "%)";

  // 外壳（WinForms）只认 #rrggbb：把 HSL 再转回 hex 再发过去，否则 ColorFromHex 解析失败
  // 会退回默认深色，表现就是「网页变浅了、顶部菜单还是黑的」。
  function hslToHex(h, s, l) {
    const S = Math.max(0, Math.min(100, s)) / 100, L = Math.max(0, Math.min(100, l)) / 100;
    const k = (n) => (n + h / 30) % 12;
    const a = S * Math.min(L, 1 - L);
    const f = (n) => L - a * Math.max(-1, Math.min(k(n) - 3, Math.min(9 - k(n), 1)));
    const to = (x) => Math.round(255 * x).toString(16).padStart(2, "0");
    return "#" + to(f(0)) + to(f(8)) + to(f(4));
  }
  const hsla = (h, s, l, a) => "hsla(" + h.toFixed(0) + ", " + Math.max(0, Math.min(100, s)).toFixed(0) + "%, "
    + Math.max(0, Math.min(100, l)).toFixed(0) + "%, " + a + ")";

  // 主题文字色：深底给浅字、浅底给深字（与 derivePalette 的判定一致）
  function hudlText(c) {
    return c.l > 58 ? hslToHex(c.h, c.s * 0.35, 12) : hslToHex(c.h, c.s * 0.18, 94);
  }

  function derivePalette(hex) {
    const c = hexToHsl(hex);
    if (!c) return null;
    const light = c.l > 58;          // 浅底 → 深字
    const base = /^#?[0-9a-f]{6}$/i.test(String(hex).trim())
      ? (String(hex).trim()[0] === "#" ? String(hex).trim() : "#" + String(hex).trim())
      : "#000000";
    if (light) {
      return {
        "--bg": hsl(c.h, c.s * 0.38, 97),
        "--bg0": hsl(c.h, c.s * 0.38, 96),
        "--bg1": hsl(c.h, c.s * 0.45, 89),
        "--panel": hsla(c.h, c.s * 0.20, 100, 0.86),
        "--panel2": hsla(c.h, c.s * 0.20, 99, 0.72),
        "--line": hsla(c.h, c.s * 0.30, 25, 0.14),
        "--line2": hsla(c.h, c.s * 0.30, 25, 0.22),
        "--text": hsl(c.h, c.s * 0.35, 12),
        "--dim": hsl(c.h, c.s * 0.25, 38),
        "--dim2": hsl(c.h, c.s * 0.20, 52),
        "--accent": base,
        "--accent-soft": hsla(c.h, c.s, 45, 0.18),
        "--user-bg": hsla(c.h, c.s * 0.55, 92, 0.90),
        "--user-line": hsla(c.h, c.s * 0.55, 55, 0.55),
        "--border": hsl(c.h, c.s * 0.30, 78),
        "--caption": hsl(c.h, c.s * 0.30, 96),
        "--field": hsl(c.h, c.s * 0.22, 100),
        "--hover": hsl(c.h, c.s * 0.22, 95),
        "--sunken": hsl(c.h, c.s * 0.22, 94),
        "--accent-fg": c.l > 72 ? hsl(c.h, c.s * 0.40, 10) : "#ffffff",
        "--accent-text": hsl(c.h, c.s * 0.55, 34),
        "--danger-bg": hsl(0, 60, 96),
        "--danger-line": hsl(0, 55, 78),
        "--danger-fg": hsl(0, 62, 38),
        "--stripe": "rgba(0, 0, 0, 0.03)",
      };
    }
    return {
      "--bg": hsl(c.h, c.s * 0.85, 10),
      "--bg0": hsl(c.h, c.s * 0.85, 10),
      "--bg1": hsl(c.h, c.s * 0.90, 19),
      "--panel": hsla(c.h, c.s * 0.80, 9, 0.82),
      "--panel2": hsla(c.h, c.s * 0.75, 8, 0.74),
      "--line": hsla(c.h, c.s * 0.45, 60, 0.14),
      "--line2": hsla(c.h, c.s * 0.45, 65, 0.22),
      "--text": hsl(c.h, c.s * 0.18, 94),
      "--dim": hsl(c.h, c.s * 0.16, 66),
      "--dim2": hsl(c.h, c.s * 0.14, 50),
      "--accent": base,
      "--accent-soft": hsla(c.h, c.s, 45, 0.22),
      "--user-bg": hsla(c.h, c.s * 0.50, 20, 0.62),
      "--user-line": hsla(c.h, c.s * 0.55, 45, 0.55),
      "--border": hsl(c.h, c.s * 0.45, 18),
      "--caption": hsl(c.h, c.s * 0.45, 10),
      "--field": hsl(c.h, c.s * 0.80, 12),
      "--hover": hsl(c.h, c.s * 0.80, 18),
      "--sunken": hsl(c.h, c.s * 0.85, 6),
      "--accent-fg": c.l > 72 ? hsl(c.h, c.s * 0.40, 10) : "#ffffff",
      "--accent-text": hsl(c.h, c.s * 0.65, 78),
      "--danger-bg": hsl(0, 45, 14),
      "--danger-line": hsl(0, 40, 30),
      "--danger-fg": hsl(0, 75, 76),
      "--stripe": "rgba(255, 255, 255, 0.03)",
    };
  }

  // 默认主题（没设主题色）时的整份变量，来自 /api/skins 的 default 家族
  function defaultVars(skin) {
    return {
      "--bg": skin.bg0,
      "--bg0": skin.bg0,
      "--bg1": skin.bg1,
      "--panel": skin.panel,
      "--panel2": skin.panel2,
      "--line": skin.line,
      "--line2": skin.line2,
      "--text": skin.text,
      "--dim": skin.dim,
      "--dim2": skin.dim2 || skin.dim,
      "--accent": skin.accent,
      "--accent-soft": skin.accentSoft,
      "--user-bg": skin.userBg,
      "--user-line": skin.userLine,
      "--border": skin.border || "#1e2632",
      "--caption": skin.caption || "#000000",
      "--field": skin.field || "#0f141b",
      "--hover": skin.hover || "#161d27",
      "--sunken": skin.sunken || "#080b10",
      "--accent-fg": skin.accentFg || "#ffffff",
      "--accent-text": skin.accentText || "#a9c8ff",
      "--danger-bg": skin.dangerBg || "#3a1a1a",
      "--danger-line": skin.dangerLine || "#5c2a2a",
      "--danger-fg": skin.dangerFg || "#ff9d95",
      "--stripe": skin.stripe || "rgba(255, 255, 255, 0.02)",
    };
  }

  // 强调色只覆盖「有色的胶囊/按钮」，不动背景与文字
  function applyAccent(vars, hex) {
    const c = hexToHsl(hex);
    if (!c) return;
    vars["--accent"] = hex;
    vars["--accent-soft"] = hsla(c.h, c.s, 45, 0.24);
  }

  function applySkin(skin, themeColor, imageUrl, accentColor) {
    if (!skin) return;
    // 主题色 = 整套配色（背景/面板/边框/文字）；强调色 = 胶囊/按钮
    const vars = (themeColor && derivePalette(themeColor)) || defaultVars(skin);
    if (accentColor) applyAccent(vars, accentColor);
    VARS.forEach((k) => setVar(k, vars[k]));
    crossfade(imageUrl || "");
    const tint = $("tint");
    if (tint) tint.style.opacity = imageUrl ? String(skin.tint || 0.55) : "1";
    const logo = $("brandLogo");
    if (logo && skin.logo) logo.src = LOGO_DIR + skin.logo;
    // 统一转成 hex 再交给外壳（见 hslToHex 的注释）
    const hexOf = (v, fallback) => (/^#[0-9a-f]{6}$/i.test(v) ? v : fallback);
    const c = hexToHsl(themeColor || "");
    // 标题栏/菜单的底色要跟着亮暗走：浅色主题配浅标题栏，否则会出现「网页白、标题栏黑」
    const captionHex = c ? hslToHex(c.h, c.s * 0.30, c.l > 58 ? 96 : 6) : "#0b0e14";
    const textHex = c ? hudlText(c) : "#d8dfe9";
    const borderHex = c ? hslToHex(c.h, c.s * 0.30, c.l > 58 ? 78 : 18) : "#1e2632";
    postTheme({
      caption: captionHex,
      text: textHex,
      border: borderHex,
      accent: hexOf(vars["--accent"], "#4c8dff"),
    });
  }

  let lastModel = "";
  function currentModel() {
    const sel = $("model");
    // 以前这里要求状态文字恰好是「已连接」才认模型 —— 打开设置/重连时状态一变，
    // 模型就变成空串，主题立刻落回默认黑、背景也被清掉。现在只认下拉框，
    // 下拉框为空时才用上次记住的模型。
    if (sel && sel.value) { lastModel = sel.value; return sel.value; }
    return lastModel;
  }

  // 每个模型卡的主题：{accent, image}。由面板在 state 里下发，绑定到 window.__themeCfg
  let lookCache = {};
  function themeFor(model) {
    const map = window.__themeCfg;
    if (map && typeof map === "object" && Object.keys(map).length) lookCache = map;
    const hit = model && lookCache[model];
    return hit && typeof hit === "object" ? hit : {};
  }

  function tick() {
    const skin = skinFor();
    if (!skin) return;
    const cfg = window.__skinCfg || {};
    const model = currentModel();
    const custom = themeFor(model);
    // 主题色：模型卡 > 设置里的默认主题色 > 默认主题（黑）
    const themeColor = custom.theme || cfg.accent || "";
    // 强调色：模型卡单独配的；没配就跟主题色一致
    const accentColor = custom.accent || "";
    // sidecar 里的字段叫 background（不是 image）
    const imageUrl = custom.background || "";
    const brandName = $("brandName");
    if (brandName) {
      const label = skin.title || "llama.cpp";
      brandName.textContent = label;
      brandName.title = model ? (label + " · " + model) : label;
    }
    const key = themeColor + "|" + accentColor + "|" + imageUrl + "|" + (skin.caption || "");
    if (key === curKey) return;
    curKey = key;
    applySkin(skin, themeColor, imageUrl, accentColor);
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
