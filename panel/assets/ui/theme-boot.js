// theme-boot.js —— 控制台首屏配色（必须在 <head> 里同步执行，不能 defer）
//
// 刷新/首次打开时先别让页面用 :root 的兜底色画一遍：把上一次的整套调色板
// （theme.js 写进 localStorage["llama-console-palette"]）直接贴到 <html> 上，
// 等 /api/sessions 回来再平滑覆盖。没有缓存时退回 CSS 里的默认白/蓝，不会闪黑。
(function () {
  try {
    var raw = localStorage.getItem("llama-console-palette");
    if (!raw) return;
    var cached = JSON.parse(raw);
    var vars = cached && cached.vars ? cached.vars : cached;
    if (!vars || typeof vars !== "object") return;
    var root = document.documentElement;
    Object.keys(vars).forEach(function (key) {
      if (key.indexOf("--") !== 0) return;
      if (typeof vars[key] === "string") root.style.setProperty(key, vars[key]);
    });
    if (cached && typeof cached.light === "boolean") root.style.colorScheme = cached.light ? "light" : "dark";
    root.setAttribute("data-theme-boot", "1");
  } catch (e) {
    // 缓存坏了就忽略：CSS 默认值仍然是白/蓝，不会黑屏
  }
})();
