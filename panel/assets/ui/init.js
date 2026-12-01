// init.js —— 控制台模块
// 说明：与同目录模块共享全局作用域（classic script），加载顺序见 HTML。

  // ---------------- 启动 ----------------
  (async () => {
    const types = ["f16", "bf16", "q8_0", "q5_1", "q5_0", "q4_1", "q4_0", "iq4_nl"];
    $("#ctk").innerHTML = types.map((t) => `<option>${t}</option>`).join("");
    $("#ctv").innerHTML = types.map((t) => `<option>${t}</option>`).join("");
    await refresh();
    state.pollTimer = setInterval(refresh, 2500);
    state.logTimer = setInterval(() => { if ($("#logAuto").checked) renderLogs(); }, 3000);
    renderLogs();
  })();
