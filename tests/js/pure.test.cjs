// pure.test.cjs —— 用 Node 直接测聊天前端的纯函数
//
// 为什么这层重要：前端是 classic script，平时只能靠 CDP 冒烟。把这些不碰 DOM 的
// 函数集中到 web/assets/chat/pure.js 之后，就可以像后端一样写断言、跑 CI。
//
// 运行：node tests/js/pure.test.cjs   （退出码 0 = 全过）
const assert = require("assert");
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const purePath = path.join(__dirname, "..", "..", "web", "assets", "chat", "pure.js");
const code = fs.readFileSync(purePath, "utf8");

// pure.js 只依赖 window：给一个干净的沙箱，不引 DOM
const sandbox = { window: {} };
vm.createContext(sandbox);
vm.runInContext(code, sandbox, { filename: "pure.js" });
const P = sandbox.window;

let passed = 0;
function check(name, fn) {
  try {
    fn();
    passed++;
  } catch (e) {
    console.error(`FAIL ${name}: ${e.message}`);
    process.exitCode = 1;
  }
}

// ---- fmtTok：token 数的紧凑显示 ----
check("fmtTok 小于 1000 原样输出", () => {
  assert.strictEqual(P.fmtTok(0), "0");
  assert.strictEqual(P.fmtTok(999), "999");
});
check("fmtTok 千分位", () => {
  assert.strictEqual(P.fmtTok(1500), "1.5K");
  assert.strictEqual(P.fmtTok(12345), "12K");
});
check("fmtTok 百万", () => {
  assert.strictEqual(P.fmtTok(1234567), "1.2M");
});
check("fmtTok 非法输入归零", () => {
  assert.strictEqual(P.fmtTok(-5), "0");
  assert.strictEqual(P.fmtTok("abc"), "0");
  assert.strictEqual(P.fmtTok(null), "0");
});

// ---- fmtClock：HH:MM ----
check("fmtClock 补零", () => {
  const s = P.fmtClock(Date.now());
  assert.match(s, /^\d{2}:\d{2}$/);
});

// ---- sanitizeAnswer：去掉开头的 think 残片 ----
check("sanitizeAnswer 去前导空白", () => {
  assert.strictEqual(P.sanitizeAnswer("   hello"), "hello");
});
check("sanitizeAnswer 去开头 think 标签", () => {
  assert.strictEqual(P.sanitizeAnswer("<think>abc"), "abc");
  assert.strictEqual(P.sanitizeAnswer("</think>abc"), "abc");
});
check("sanitizeAnswer 空输入", () => {
  assert.strictEqual(P.sanitizeAnswer(""), "");
  assert.strictEqual(P.sanitizeAnswer(null), "");
});

// ---- capReasoning：思考过程落盘上限 ----
check("capReasoning 短文本不动", () => {
  assert.strictEqual(P.capReasoning("短"), "短");
  assert.strictEqual(P.capReasoning(null), "");
});
check("capReasoning 超长截断并提示", () => {
  const long = "x".repeat(P.MAX_REASONING + 100);
  const out = P.capReasoning(long);
  assert.ok(out.length < long.length, "应当变短");
  assert.ok(out.endsWith("（思考过长，已截断）"), `实际结尾：${out.slice(-20)}`);
  assert.ok(out.startsWith("x".repeat(P.MAX_REASONING)), "保留前 MAX_REASONING 个字符");
});

// ---- looksLikeCode：粘贴内容要不要自动包成代码块 ----
check("looksLikeCode 认代码", () => {
  assert.strictEqual(P.looksLikeCode("const a = 1;\nfunction f() { return a; }"), true);
  assert.strictEqual(P.looksLikeCode("#include <stdio.h>\nint main() { return 0; }"), true);
});
check("looksLikeCode 不认中文散文", () => {
  assert.strictEqual(P.looksLikeCode("今天天气不错，我们出去走走吧。"), false);
  assert.strictEqual(P.looksLikeCode(""), false);
});

// ---- estimateTokens：粗算上下文 ----
check("estimateTokens 按字符数折算", () => {
  assert.strictEqual(P.estimateTokens({ messages: [{ content: "abcd" }] }), 3); // round(4/1.6)
  assert.strictEqual(P.estimateTokens({ messages: [] }), 0);
  assert.strictEqual(P.estimateTokens(null), 0);
});
check("estimateTokens 计入图片与工具调用", () => {
  const n = P.estimateTokens({ messages: [{ content: "", images: [1], tool_calls: [{ function: { arguments: "12345" } }] }] });
  assert.ok(n > 500, `图片应折算成较大的 token 数，实际 ${n}`);
});

if (process.exitCode) {
  console.error(`\n有断言失败（通过 ${passed} 项）`);
} else {
  console.log(`pure.js: ${passed} 项断言全部通过`);
}
