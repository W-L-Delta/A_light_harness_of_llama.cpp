// theme-boot.js —— 首屏配色（必须在 <head> 里同步执行，不能 defer）
//
// 刷新时先别让页面用 :root 的兜底色画一遍：把上一次的整套调色板（skins.js 写进
// localStorage["llama-palette"]）直接贴到 <html> 上，等 /api/skins 和会话状态回来
// 再平滑地覆盖。没有缓存时退回 CSS 里的默认白/蓝，也不会闪黑。
(function () {
  try {
    var raw = localStorage.getItem("llama-palette");
    if (!raw) return;
    var vars = JSON.parse(raw);
    if (!vars || typeof vars !== "object") return;
    var root = document.documentElement;
    Object.keys(vars).forEach(function (key) {
      if (key.indexOf("--") !== 0) return;
      if (typeof vars[key] === "string") root.style.setProperty(key, vars[key]);
    });
    root.setAttribute("data-theme-boot", "1");
  } catch (e) {
    // 缓存坏了就忽略：CSS 默认值仍然是白/蓝，不会黑屏
  }
})();
