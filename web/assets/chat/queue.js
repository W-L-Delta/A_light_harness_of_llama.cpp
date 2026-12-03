(function () {
// queue.js —— 提前布置任务：AI 还在回答时先排队，本轮结束后按顺序自动发送
// 说明：与同目录模块共享全局作用域（classic script），加载顺序见 HTML。

  // 被「停止」暂停的会话 id；只影响自动发送，队列本身还在，点 ▶ 可以继续。
  // 刷新后不保留（队列持久化在会话里，暂停状态不持久化）。
  let pausedConv = "";

  function queueList() {
    const c = conv();
    return c && Array.isArray(c.queue) ? c.queue : [];
  }

  function queueCount() { return queueList().length; }

  function queuePaused() {
    const c = conv();
    return !!c && pausedConv === c.id;
  }

  function queueSetPaused(on) {
    const c = conv();
    if (!c) return;
    pausedConv = on ? c.id : "";
    renderQueue();
  }

  function queueEnqueue(text) {
    const c = conv();
    const body = String(text || "").trim();
    if (!c || !body) return false;
    c.queue = queueList().concat([{
      id: "q" + Date.now().toString(36) + Math.random().toString(36).slice(2, 6),
      text: body.slice(0, 20000),
      at: Date.now(),
    }]);
    pausedConv = "";
    save();
    renderQueue();
    return true;
  }

  function queueRemove(id) {
    const c = conv();
    if (!c) return;
    c.queue = queueList().filter((it) => it.id !== id);
    if (!c.queue.length) pausedConv = "";
    save();
    renderQueue();
  }

  function queueTakeNext() {
    const c = conv();
    if (!c) return null;
    const list = queueList().slice();
    if (!list.length) return null;
    const item = list.shift();
    c.queue = list;
    if (!list.length) pausedConv = "";
    save();
    renderQueue();
    return item;
  }

  // 现在就把下一条发出去（用户点 ▶，或上一轮正常结束后自动调用）
  function queueStartNext() {
    if (busy) return false;
    if (!modelId) {
      toast(I18N.t("模型还没连上，稍后再试"));
      return false;
    }
    const item = queueTakeNext();
    if (!item) return false;
    queueSetPaused(false);
    send({ text: item.text, fromQueue: true });
    return true;
  }

  // 本轮结束后的钩子：被停止 → 暂停队列；正常结束 → 自动发下一条
  function queueAfterTurn(aborted) {
    if (!queueCount()) return;
    if (aborted) { queueSetPaused(true); return; }
    if (queuePaused()) return;
    setTimeout(() => {
      if (!busy && queueCount() && !queuePaused()) queueStartNext();
    }, 200);
  }

  function renderQueue() {
    const dock = $("queueDock");
    if (!dock) return;
    const list = queueList();
    if (!list.length) {
      dock.hidden = true;
      dock.innerHTML = "";
      return;
    }
    dock.hidden = false;
    const paused = queuePaused();
    const head = '<div class="qhead">' +
      '<span class="qcount">' + esc(I18N.t("队列 {n} 条", { n: list.length })) + '</span>' +
      (paused ? '<span class="qpaused">' + esc(I18N.t("已暂停")) + '</span>' : '') +
      '<span class="spacer"></span>' +
      '<button type="button" class="qgo" title="' + esc(I18N.t("立即发送下一条")) + '"' +
      (busy ? " disabled" : "") + '>' + (busy ? "…" : "▶") + "</button></div>";
    const rows = list.map((it) =>
      '<div class="qrow" data-qid="' + esc(it.id) + '">' +
      '<span class="qtext" title="' + esc(it.text) + '">' + esc(it.text) + "</span>" +
      '<button type="button" class="qx" title="' + esc(I18N.t("移除")) + '">×</button></div>').join("");
    dock.innerHTML = head + '<div class="qlist">' + rows + "</div>";
    const go = dock.querySelector(".qgo");
    if (go) {
      go.addEventListener("click", () => {
        queueSetPaused(false);
        queueStartNext();
      });
    }
    dock.querySelectorAll(".qx").forEach((btn) => {
      btn.addEventListener("click", () => {
        const row = btn.closest(".qrow");
        if (row) queueRemove(row.getAttribute("data-qid"));
      });
    });
  }

  // ---- 显式导出：classic script 之间只通过这份清单通信 ----
  window.queueEnqueue = queueEnqueue;
  window.queueRemove = queueRemove;
  window.queueStartNext = queueStartNext;
  window.queueAfterTurn = queueAfterTurn;
  window.queueCount = queueCount;
  window.queuePaused = queuePaused;
  window.queueSetPaused = queueSetPaused;
  window.renderQueue = renderQueue;
})();
