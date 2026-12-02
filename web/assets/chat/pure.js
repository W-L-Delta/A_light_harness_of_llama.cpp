(function () {
// pure.js —— 纯函数（不碰 DOM），可以在 Node 里直接跑测试
//
// 这些函数原本散在 render-msg / events-input / render-ctx 里，抽出来的目的只有一个：
// **能被单元测试覆盖**（tests/test_chat_pure_js.py 用 node 跑）。调用点没有改，
// 因为模块化之后它们仍然从 window 上取。
//
// 新增纯函数请放这里，并在测试里补一条断言。
const MAX_REASONING = 20000;

function sanitizeAnswer(text) {
    let t = String(text || "");
    let guard = 0;
    // 开头的 think 残片
    while (guard++ < 4) {
      const m = /^\s*<\/?think>\s*/i.exec(t);
      if (!m) break;
      t = t.slice(m[0].length);
    }

    return t.replace(/^\s+/, "");
  }

function capReasoning(s) {
    const t = s || "";
    return t.length > MAX_REASONING ? (t.slice(0, MAX_REASONING) + "\n…（思考过长，已截断）") : t;
  }

function fmtTok(n) {
    const v = Math.max(0, Number(n) || 0);
    if (v >= 1e6) return (v / 1e6).toFixed(1) + "M";
    if (v >= 1e4) return Math.round(v / 1e3) + "K";
    if (v >= 1e3) return (v / 1e3).toFixed(1) + "K";
    return String(v);
  }

function fmtClock(at) {
    const d = new Date(Number(at) || Date.now());
    return String(d.getHours()).padStart(2, "0") + ":" + String(d.getMinutes()).padStart(2, "0");
  }

function looksLikeCode(text) {
    const raw = text.replace(/\r/g, "");
    const lines = raw.split("\n").filter((l) => l.trim());
    if (!lines.length) return false;
    const symbols = (raw.match(/[(){}\[\];<>=]/g) || []).length;
    const nonspace = raw.replace(/\s/g, "").length || 1;
    if (lines.length === 1 && !(raw.length >= 40 && symbols / nonspace > 0.06)) return false;
    const cjk = (raw.match(/[\u4e00-\u9fff]/g) || []).length;
    if (cjk / nonspace > 0.4) return false;
    const KW = /(^\s*(#include|def |class |function |import |from |package |public |private |return |const |let |var |if |for |while |switch |case |SELECT|INSERT|UPDATE|DELETE|CREATE|<\/?[a-z]+))/i;
    let hit = 0;
    for (const line of lines) {
      const t = line.trim();
      if (KW.test(line)) { hit++; continue; }
      if (/^\s{2,}\S/.test(line)) { hit++; continue; }
      if (/(=>|::|->|==|!=|<=|>=|\+=|\+\+|&&|\|\||\/\/|\/\*|;\s*$|[,{]\s*$)/.test(t)) { hit++; continue; }
      if (/[{}();\[\]]/.test(t) && /[=<>]/.test(t)) { hit++; continue; }
      // C 风格函数定义（int main() { ... }）没有 = < >，但明显是代码；
      // 中文散文会先被上面的 CJK 比例拦掉，放宽这一条不会误判自然语言。
      if (/[{}]/.test(t) && /[;()]/.test(t)) hit++;
    }
    return hit / lines.length >= 0.6;
  }

function estimateTokens(convRef) {
    let chars = 0;
    ((convRef && convRef.messages) || []).forEach((m) => {
      chars += (m.content || "").length;
      (m.images || []).forEach(() => { chars += 800; });
      (m.tool_calls || []).forEach((tc) => { chars += ((tc.function || {}).arguments || "").length + 40; });
    });
    return Math.round(chars / 1.6);
  }

  // ---- 显式导出：classic script 之间只通过这份清单通信 ----
  window.MAX_REASONING = MAX_REASONING;
  window.sanitizeAnswer = sanitizeAnswer;
  window.capReasoning = capReasoning;
  window.fmtTok = fmtTok;
  window.fmtClock = fmtClock;
  window.looksLikeCode = looksLikeCode;
  window.estimateTokens = estimateTokens;
})();
