// chat_p2.test.cjs —— 聊天页 P2（9/10/16/18）行为测试
//
// 这三块是「逻辑在 JS 里、后端测不到」的部分，用 node + vm 给模块搭最小沙箱直接跑：
//   * P2-9  请求失败必须落库成带 failure 的 assistant 占位，且队列暂停（不自动发下一条）；
//   * P2-10 摘要阶段把 AbortSignal 传进 fetch；用户在这阶段停止时不写空的「用户中断」占位；
//   * P2-16 队列发送早退（send 返回 false）时条目放回队首，queueAfterTurn 只动「这一轮所属会话」；
//   * P2-18 accent 迁移标记存服务端 settings.accentMigrated，而不是只靠 localStorage。
//
// 运行：node tests/js/chat_p2.test.cjs   （退出码 0 = 全过）
const assert = require("assert");
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const CHAT = path.join(__dirname, "..", "..", "web", "assets", "chat");
const read = (name) => fs.readFileSync(path.join(CHAT, name), "utf8");

let passed = 0;
const failures = [];
async function check(name, fn) {
  try {
    await fn();
    passed++;
  } catch (e) {
    failures.push(`${name}: ${e.message}`);
  }
}
const tick = (ms) => new Promise((r) => setTimeout(r, ms));

// I18N.t 的简化实现：中文源文原样返回并替换 {var}
function fmt(text, vars) {
  return String(text).replace(/\{([A-Za-z0-9_]+)\}/g, (m, k) =>
    (vars && Object.prototype.hasOwnProperty.call(vars, k)) ? String(vars[k]) : m);
}
const I18N = { t: fmt, getLang: () => "zh" };

// pure.js 是 classic script：跑完后把 window 上的导出拷成 vm 全局，后续模块才能直接调。
function loadPure(ctx) {
  vm.runInContext(read("pure.js"), ctx, { filename: "pure.js" });
  for (const k of Object.keys(ctx.window)) ctx[k] = ctx.window[k];
}

// ---------------------------------------------------------------- P2-16 队列
async function queueTests() {
  const convA = { id: "cA", queue: [], messages: [] };
  const convB = { id: "cB", queue: [], messages: [] };
  const state = { workspaces: [{ id: "w1", convs: [convA, convB] }], activeWs: "w1", activeConv: "cA" };
  const toasts = [];
  let sendCalls = [];
  let saveCalls = 0;
  let sendImpl = async () => true;

  const ctx = {
    window: {},
    state,
    conv: () => state.workspaces[0].convs.find((c) => c.id === state.activeConv),
    I18N,
    esc: (s) => String(s),
    save: () => { saveCalls++; },
    renderQueue: () => {},
    toast: (m) => toasts.push(m),
    $: () => null,
    busy: false,
    modelId: "m1",
    send: (opts) => { sendCalls.push(opts); return sendImpl(opts); },
    setTimeout,
    clearTimeout,
  };
  vm.createContext(ctx);
  vm.runInContext(read("queue.js"), ctx, { filename: "queue.js" });
  const Q = ctx.window;

  const reset = () => {
    sendCalls = [];
    toasts.length = 0;
    convA.queue = [];
    convB.queue = [];
    state.activeConv = "cA";
    ctx.busy = false;
    Q.queueSetPaused(false);
    sendImpl = async () => true;
  };

  // P2-16：send 早退（false）时条目必须回到队首并暂停，不能静默丢
  await check("queueStartNext 在 send 早退时把条目放回队列并暂停", async () => {
    reset();
    convA.queue = [{ id: "q1", text: "第一条" }, { id: "q2", text: "第二条" }];
    sendImpl = async () => false;
    const ok = await Q.queueStartNext();
    assert.strictEqual(ok, false);
    // 注意：vm 里 new 出来的数组和宿主 realm 的 Array 原型不同，deepStrictEqual 会误报，
    // 这里用 join 比较内容。
    assert.strictEqual(convA.queue.map((x) => x.id).join(","), "q1,q2", "条目应原样回到队首");
    assert.strictEqual(Q.queuePaused("cA"), true, "放回后应暂停，避免立刻重试死循环");
    assert.ok(toasts.some((t) => t.includes("放回队列")), "应提示条目已放回队列");
  });

  // 正常情况：send 返回 true → 条目被消费
  await check("queueStartNext 成功时消费条目", async () => {
    reset();
    convA.queue = [{ id: "q1", text: "第一条" }];
    sendImpl = async () => true;
    const ok = await Q.queueStartNext();
    assert.strictEqual(ok, true);
    assert.strictEqual(convA.queue.length, 0);
    assert.strictEqual(sendCalls.length, 1);
    assert.strictEqual(sendCalls[0].fromQueue, true);
    assert.strictEqual(sendCalls[0].convId, "cA");
  });

  // 防呆：send 还在飞的时候再点一次「立即发送」，不能同时出队第二条
  await check("queueStartNext 防重入（send 未返回时第二次直接拒绝）", async () => {
    reset();
    convA.queue = [{ id: "q1", text: "一" }, { id: "q2", text: "二" }];
    let release;
    sendImpl = (opts) => new Promise((resolve) => { sendCalls.push(opts); release = () => resolve(true); });
    const p1 = Q.queueStartNext();
    await tick(0);
    const r2 = await Q.queueStartNext();
    assert.strictEqual(r2, false, "第二次调用应被 queueSending 挡住");
    assert.strictEqual(convA.queue.map((x) => x.id).join(","), "q2", "只允许出队一条");
    release();
    assert.strictEqual(await p1, true);
  });

  // P2-16：queueAfterTurn 必须用「这一轮所属会话」的队列，用户切走后不能串会话
  await check("queueAfterTurn 用指定会话的队列，不自动发到别的会话", async () => {
    reset();
    state.activeConv = "cB";
    convA.queue = [{ id: "qa", text: "A 的排队" }];
    convB.queue = [{ id: "qb", text: "B 的排队" }];
    Q.queueAfterTurn(false, "cA");
    await tick(260);   // 正常结束会 setTimeout 200ms 后自动发
    assert.strictEqual(sendCalls.length, 0, "当前会话是 B，不能把 A 的队列发出去");
    assert.strictEqual(convA.queue.map((x) => x.id).join(","), "qa", "A 的队列应原样保留");
    assert.strictEqual(convB.queue.map((x) => x.id).join(","), "qb", "B 的队列不能被误动");
  });

  // P2-9：请求失败（failed=true）时队列暂停，不自动发下一条
  await check("queueAfterTurn 失败时暂停，不自动发下一条", async () => {
    reset();
    convA.queue = [{ id: "q1", text: "下一条" }];
    Q.queueAfterTurn(false, "cA", true);
    await tick(260);
    assert.strictEqual(sendCalls.length, 0, "失败后不能继续自动发队列");
    assert.strictEqual(Q.queuePaused("cA"), true);
    assert.strictEqual(convA.queue.map((x) => x.id).join(","), "q1");
  });

  // P2-16：停止（aborted）同样只暂停、不丢条目
  await check("queueAfterTurn 被停止时暂停队列", async () => {
    reset();
    convA.queue = [{ id: "q1", text: "下一条" }];
    Q.queueAfterTurn(true, "cA");
    await tick(260);
    assert.strictEqual(sendCalls.length, 0);
    assert.strictEqual(Q.queuePaused("cA"), true);
    assert.strictEqual(convA.queue.map((x) => x.id).join(","), "q1");
  });

  // 正常结束 + 仍在同一会话 → 自动发下一条
  await check("queueAfterTurn 正常结束自动发下一条", async () => {
    reset();
    convA.queue = [{ id: "q1", text: "下一条" }];
    Q.queueAfterTurn(false, "cA");
    await tick(320);
    assert.strictEqual(sendCalls.length, 1, "应自动发出一条");
    assert.strictEqual(sendCalls[0].text, "下一条");
    assert.strictEqual(convA.queue.length, 0, "发出后队列清空");
  });

  assert.ok(saveCalls > 0, "队列变更应落盘（save 至少调用一次）");
}

// ------------------------------------------------------------ P2-10 摘要中止
async function summarizeTests() {
  const fetched = [];
  let flushCalls = 0;
  let summary = null;
  const response = () => ({ ok: true, json: async () => ({ choices: [{ message: { content: "SUM" } }] }) });
  const ctx = {
    window: {},
    I18N,
    chatCfg: { summarize: true, sum_threshold: 0.5, sum_keep: 1 },
    ctxLimit: 100,
    modelId: "m1",
    currentBase: () => "http://127.0.0.1:8080",
    fetch: async (url, init) => { fetched.push({ url, init }); return response(); },
    save: () => {},
    flush: async () => { flushCalls++; },
    refreshCtx: () => {},
    busy: false,
    toast: () => {},
    $: () => ({ classList: { add() {}, remove() {} }, textContent: "" }),
  };
  vm.createContext(ctx);
  loadPure(ctx);
  vm.runInContext(read("summarize.js"), ctx, { filename: "summarize.js" });
  const S = ctx.window;

  const newConv = () => ({
    messages: [
      { role: "user", content: "u1" }, { role: "assistant", content: "a1" },
      { role: "user", content: "u2" }, { role: "assistant", content: "a2" },
    ],
    ctxUsed: 100, summary: "", summaryUpTo: 0,
  });

  await check("maybeSummarize 把 AbortSignal 传进摘要 fetch", async () => {
    fetched.length = 0;
    flushCalls = 0;
    summary = newConv();
    const signal = { aborted: false };
    const out = await S.maybeSummarize(summary, signal);
    assert.strictEqual(out, "SUM");
    assert.strictEqual(fetched.length, 1);
    assert.strictEqual(fetched[0].init.signal, signal, "fetch 必须收到同一个 AbortSignal");
    assert.strictEqual(summary.summary, "SUM");
    assert.strictEqual(summary.summaryUpTo, 2);
    assert.strictEqual(flushCalls, 1, "摘要后应立即落盘");
  });

  await check("maybeSummarize 预中止时不发请求，直接抛 AbortError", async () => {
    fetched.length = 0;
    summary = newConv();
    const signal = { aborted: true };
    let err = null;
    try { await S.maybeSummarize(summary, signal); } catch (e) { err = e; }
    assert.ok(err && err.name === "AbortError", "应当抛 AbortError，让发送流程知道这一轮没开始");
    assert.strictEqual(fetched.length, 0, "已经中止就不该再发摘要请求");
    assert.strictEqual(summary.summary, "", "中止后不能写摘要");
  });

  await check("maybeSummarize 在 fetch 返回后检查 aborted，不写摘要", async () => {
    fetched.length = 0;
    flushCalls = 0;
    summary = newConv();
    const signal = { aborted: false };
    // 模拟 fetch 进行中被用户停止：请求回来时 signal 已经 abort
    ctx.fetch = async (url, init) => { fetched.push({ url, init }); init.signal.aborted = true; return response(); };
    let err = null;
    try { await S.maybeSummarize(summary, signal); } catch (e) { err = e; }
    assert.ok(err && err.name === "AbortError");
    assert.strictEqual(summary.summary, "", "await 之后发现中止，不能再把摘要写进会话");
    assert.strictEqual(flushCalls, 0);
  });

  await check("无 signal 时保持原行为（手动摘要路径）", async () => {
    fetched.length = 0;
    flushCalls = 0;
    summary = newConv();
    ctx.fetch = async (url, init) => { fetched.push({ url, init }); return response(); };
    const out = await S.maybeSummarize(summary);
    assert.strictEqual(out, "SUM");
    assert.strictEqual(fetched[0].init.signal, undefined, "没传 signal 时不应伪造一个");
  });
}

// ---------------------------------------------- P2-9 请求失败落库（send 行为）
async function sendFailureTests() {
  const toasts = [];
  const queueHook = [];
  const metaCalls = [];
  const summarizeSignals = [];
  let renderChatCalls = 0;
  let saveCalls = 0;
  const inputEl = { value: "hi", style: {}, focus() {} };
  const threadEl = { appendChild() {}, innerHTML: "" };

  function fakeEl() {
    return {
      style: {}, className: "", innerHTML: "", textContent: "", hidden: false,
      appendChild() {}, querySelector() { return null; }, setAttribute() {},
      classList: { add() {}, remove() {}, toggle() {} },
      closest() { return { remove() {} }; },
    };
  }
  function fakeBub() {
    return {
      innerHTML: "", isConnected: true,
      appendChild() {}, querySelector() { return null; },
      closest() { return { remove() {} }; },
    };
  }

  const convA = { id: "c1", model: "m1", title: "T", messages: [], queue: [], draft: "" };
  const ctx = {
    window: {},
    I18N,
    esc: (s) => String(s),
    document: { createElement: () => fakeEl() },
    performance: { now: () => Date.now() },
    setTimeout, clearTimeout, AbortController, TextDecoder,
    state: { workspaces: [{ id: "w1", convs: [convA] }], activeWs: "w1", activeConv: "c1", settings: {} },
    conv: () => convA,
    $: (id) => (id === "input" ? inputEl : id === "thread" ? threadEl : fakeEl()),
    busy: false, modelId: "m1", connecting: false, pendingAtts: [],
    ctrl: null, streamingConv: null,
    save: () => { saveCalls++; },
    toast: (m) => toasts.push(m),
    renderConvs() {},
    renderChat() { renderChatCalls++; },
    renderHeader() {},
    scrollBottom() {}, autoGrow() {}, renderAttach() {},
    appendUserMeta() {},
    appendMsgMeta: (bub, meta, text, isLast) => { metaCalls.push({ text, isLast }); },
    appendInterruptedMark() {},
    renderTrace() {}, renderFilePill() {}, refreshCtx() {},
    addRow: () => fakeBub(),
    maxtokFor: () => 4096,
    connect: async () => {},
    setBusy: (on) => { ctx.busy = !!on; },
    loadPanelDefaults: async () => {},
    buildSystem: async () => "",
    maybeSummarize: async (c, sig) => { summarizeSignals.push(sig); return ""; },
    permTools: () => null,
    trustPolicy: () => ({ steps: 2, level: "standard", ask: "kind" }),
    toolMeta: () => null,
    apiPost: async () => ({}),
    loadApproval: async () => ({}),
    approveTool: async () => ({}),
    effectivePerm: () => "off", roleOfAlias: () => "", sandboxRoot: () => "",
    estimateTokens: () => 0, decodeTps: () => 0, capReasoning: (s) => s || "",
    toApiMessage: (m) => ({ role: m.role, content: m.content }),
    ctxCut: () => 0,
    autoTitle: (c, text) => { if (c.title === "新会话") c.title = String(text).slice(0, 24); },
    lastAssistantModel: () => "",
    dialog: async () => null, visionOk: () => true,
    currentBase: () => "http://127.0.0.1:8080",
    fence: (t) => "```\n" + t + "\n```", CODE_LANG: {},
  };
  vm.createContext(ctx);
  loadPure(ctx);
  vm.runInContext(read("tools.js"), ctx, { filename: "tools.js" });
  const S = ctx.window;
  // send 里用 window.queueAfterTurn 判断队列钩子；裸函数调用再走全局
  ctx.queueAfterTurn = (aborted, convId, failed) => queueHook.push({ aborted, convId, failed });
  ctx.window.queueAfterTurn = ctx.queueAfterTurn;

  const reset = () => {
    convA.messages = [];
    convA.title = "T";
    convA.draft = "";
    inputEl.value = "hi";
    toasts.length = 0;
    queueHook.length = 0;
    metaCalls.length = 0;
    summarizeSignals.length = 0;
    renderChatCalls = 0;
    saveCalls = 0;
    ctx.busy = false;
    ctx.ctrl = null;
    ctx.streamingConv = null;
    // 真实 streamRound 会先 fetch：让它失败即可模拟「请求失败」
    ctx.fetch = async () => { throw new Error("HTTP 500"); };
  };

  // P2-9：非 Abort 失败 → 落库一条带 failure 的 assistant 占位 + 提问标记可删 + 队列暂停
  await check("请求失败落库 failure 占位（刷新后仍可见，可重新生成/删除）", async () => {
    reset();
    const started = await S.send();
    assert.strictEqual(started, true, "请求已经开始过，send 应返回 true（队列条目已消费）");
    assert.strictEqual(convA.messages.length, 2, "应当有提问 + failure 占位");
    assert.strictEqual(convA.messages[0].role, "user");
    assert.strictEqual(convA.messages[0].interrupted, true, "提问要标记可整轮删除");
    const failMsg = convA.messages[1];
    assert.strictEqual(failMsg.role, "assistant");
    assert.strictEqual(failMsg.failed, true);
    assert.ok(/HTTP 500/.test(failMsg.failure || ""), "failure 要带失败原因");
    assert.strictEqual(typeof failMsg.meta, "object");
    assert.strictEqual(failMsg.meta.at > 0, true);
    assert.ok(saveCalls > 0, "失败记录必须落盘");
    assert.ok(renderChatCalls > 0, "失败后按落库历史重画，才有删除/重新生成入口");
    assert.ok(metaCalls.some((m) => m.isLast === true), "底栏要带重新生成/删除（isLast）");
    const hook = queueHook[queueHook.length - 1];
    assert.deepStrictEqual(hook, { aborted: false, convId: "c1", failed: true },
      "失败时队列钩子必须拿到会话 id 且 failed=true（暂停，不自动发下一条）");
    assert.ok(toasts.some((t) => t.includes("请求失败")), "失败要有 toast 提示");
  });

  // P2-9 非中止：AbortError 走中断占位，而不是 failure
  await check("流式中止落 interrupted 占位并暂停队列", async () => {
    reset();
    // fetch 成功但流读到一半抛 AbortError：模拟用户点停止
    ctx.fetch = async () => ({
      ok: true,
      body: { getReader: () => ({ read: async () => { const e = new Error("aborted"); e.name = "AbortError"; throw e; } }) },
    });
    const started = await S.send();
    assert.strictEqual(started, true);
    assert.strictEqual(convA.messages.length, 2);
    assert.strictEqual(convA.messages[1].interrupted, true);
    assert.strictEqual(convA.messages[1].failed, undefined, "中止不是失败，不能写 failed");
    assert.deepStrictEqual(queueHook[queueHook.length - 1],
      { aborted: true, convId: "c1", failed: false });
  });

  // P2-10：准备/摘要阶段（还没真正发出聊天请求）被停止 → 不写空的「用户中断」占位
  await check("准备阶段停止不写空占位、撤销提问并还原输入", async () => {
    reset();
    summarizeSignals.length = 0;
    ctx.maybeSummarize = async () => { throw ctx.abortError("aborted"); };
    const started = await S.send();
    assert.strictEqual(started, false, "请求没开始，send 返回 false（队列条目由上层放回）");
    assert.strictEqual(convA.messages.length, 0, "不能留下无回答的提问，也不能写空的中断占位");
    assert.strictEqual(inputEl.value, "hi", "输入框内容要还原，方便重发");
    assert.strictEqual(queueHook.length, 0, "没开始的一轮不触发队列钩子");
    assert.ok(renderChatCalls > 0, "要重画线程把刚加的提问行撤掉");
    assert.strictEqual(toasts.length, 0, "用户自己点的停止不用弹失败提示");
  });

  // P2-10：prepare 阶段确实把 signal 传给了 maybeSummarize
  await check("prepare 阶段把自己的 AbortSignal 传给 maybeSummarize", async () => {
    reset();
    ctx.maybeSummarize = async (c, sig) => { summarizeSignals.push(sig); return ""; };
    ctx.streamRound = async () => ({ interrupted: true, answer: "", reasoning: "", usage: null, ms: 5, toolCalls: [] });
    await S.send();
    assert.strictEqual(summarizeSignals.length, 1);
    const sig = summarizeSignals[0];
    assert.ok(sig && typeof sig.aborted === "boolean", "maybeSummarize 必须收到 AbortSignal");
  });

  // 「重新生成」路径的提问本来就存在：准备阶段被停止时不能把它当成本次新加的删掉
  await check("重新生成时准备阶段停止不误删原有提问", async () => {
    reset();
    const oldUser = { role: "user", content: "旧问题" };
    const oldAnswer = { role: "assistant", content: "旧回答" };
    convA.messages = [oldUser, oldAnswer];
    ctx.lastUserIndex = () => 0;
    ctx.maybeSummarize = async () => { throw ctx.abortError("aborted"); };
    const started = await S.send({ regen: true });
    assert.strictEqual(started, false);
    assert.strictEqual(convA.messages.length, 2, "重新生成的旧提问/旧回答不能被回滚逻辑删掉");
    assert.strictEqual(convA.messages[0], oldUser);
  });
}

// ------------------------------------------- P2-18 accent 迁移标记存服务端
async function accentTests() {
  const store = {};
  const posted = [];
  let remote = null;
  const ctx = {
    window: { addEventListener() {} },
    localStorage: {
      getItem: (k) => (Object.prototype.hasOwnProperty.call(store, k) ? store[k] : null),
      setItem: (k, v) => { store[k] = String(v); },
      removeItem: (k) => { delete store[k]; },
    },
    DEF_SETTINGS: { accent: "", accentColor: "", rootWorkspace: "", language: "zh", system: "" },
    uid: () => "u1",
    newConv: () => ({ id: "c1", title: "新会话", messages: [], queue: [], draft: "" }),
    newWs: (name) => ({ id: "w1", name: name || "工作区", folder: "", convs: [{ id: "c1", title: "新会话", messages: [], queue: [], draft: "" }] }),
    CACHE_KEY: "llama-chat-cache-v3",
    apiGet: async () => ({ exists: true, data: remote }),
    fetch: async (url, init) => {
      posted.push(JSON.parse(init.body));
      return { ok: true, status: 200, json: async () => ({}) };
    },
    $: () => ({ textContent: "", classList: { toggle() {} } }),
    navigator: { sendBeacon() {} },
    renderAll: () => {},
    setTimeout,
    clearTimeout,
    // 这两个在真实页面里来自 core.js 的闭包（save/flush 依赖），单测里补成全局
    saveTimer: 0,
    dirty: false,
  };
  vm.createContext(ctx);
  vm.runInContext(read("state.js"), ctx, { filename: "state.js" });
  const St = ctx.window;

  await check("旧 accent 按服务端标记迁移一次（不再只看 localStorage）", async () => {
    delete store["llama-theme-v2"];
    const out = St.normalize({ settings: { accent: "#4dfcff" }, workspaces: [] });
    assert.strictEqual(out.settings.accent, "", "旧语义的 accent 应清掉");
    assert.strictEqual(out.settings.accentMigrated, true, "迁移标记必须写进 state.settings");
  });

  await check("服务端已有 accentMigrated 时不再清自定义 accent", async () => {
    const out = St.normalize({ settings: { accent: "#123456", accentMigrated: true }, workspaces: [] });
    assert.strictEqual(out.settings.accent, "#123456", "已迁移过的自定义 accent 不能被清");
  });

  await check("localStorage 旧标记只当兼容提示（不清 accent）", async () => {
    store["llama-theme-v2"] = "1";
    const out = St.normalize({ settings: { accent: "#abcdef" }, workspaces: [] });
    assert.strictEqual(out.settings.accent, "#abcdef");
    assert.strictEqual(out.settings.accentMigrated, true);
    delete store["llama-theme-v2"];
  });

  await check("loadState 会把迁移标记 flush 回服务端", async () => {
    delete store["llama-theme-v2"];
    delete store["llama-chat-cache-v3"];
    posted.length = 0;
    remote = {
      settings: { accent: "#4dfcff" },
      workspaces: [{ id: "w1", name: "工作区", folder: "", convs: [{ id: "c1", messages: [] }] }],
      activeWs: "w1", activeConv: "c1", updatedAt: 1,
    };
    await St.loadState();
    // 真实页面里 state 变量由 core.js 声明；单测沙箱里它落在全局 ctx.state 上
    assert.strictEqual(ctx.state.settings.accent, "");
    assert.strictEqual(ctx.state.settings.accentMigrated, true);
    await tick(700);   // finishLoad 用 save() 的 500ms 防抖
    assert.ok(posted.length >= 1, "迁移标记应写回 /api/sessions");
    const body = posted[posted.length - 1];
    assert.strictEqual(body.settings.accentMigrated, true, "服务端 settings 里必须有 accentMigrated");
    assert.strictEqual(body.settings.accent, "");
  });
}

const main = async () => {
  await queueTests();
  await summarizeTests();
  await sendFailureTests();
  await accentTests();
  if (failures.length) {
    failures.forEach((f) => console.error("FAIL " + f));
    console.error(`\n有断言失败（通过 ${passed} 项）`);
    process.exitCode = 1;
  } else {
    console.log(`聊天 P2 行为测试：${passed} 项断言全部通过`);
  }
};

main().catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
