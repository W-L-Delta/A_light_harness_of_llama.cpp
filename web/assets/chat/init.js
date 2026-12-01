// init.js —— 对话页模块
// 说明：与同目录模块共享全局作用域（classic script），加载顺序见 HTML。

  // ---------------- 启动 ----------------
  (async () => {
    state = await loadState();
    // 用上次持久化的信任签名做基线：没变就不要清「已批准」记录
    trustSig = (state.settings && state.settings.trustSig) || "";
    await ensureRootAndMigrate();
    await loadPanelDefaults();
    await loadTools();
    syncSkinCfg();          // 启动时把外观设置交给皮肤引擎
    renderAll();
    applyDraft();          // 恢复上次没发出的草稿（按会话存）
    connect();
    setInterval(() => { if (!busy) connect(); }, 8000);
    // 信任等级/卡设置改了要尽快生效：20s 轮询 + 切回标签页时立刻刷新一次
    setInterval(() => { loadPanelDefaults(); }, 20000);
    window.addEventListener("focus", () => { loadPanelDefaults(); });
    document.addEventListener("visibilitychange", () => {
      if (document.visibilityState === "visible") loadPanelDefaults();
    });
    $("input").focus();
  })();
