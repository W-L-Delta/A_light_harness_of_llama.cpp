(function () {
// tools.js —— 对话页模块
// 说明：与同目录模块共享全局作用域（classic script），加载顺序见 HTML。

  // 工具策略/权限层（分级、风险、信任等级、会话权限菜单）已拆到 tools-policy.js，
  // 该文件在 chat.html 里先于本文件加载；本文件只保留工具循环与结果渲染。

  async function apiPost(url, body, signal) {
    const r = await fetch(url, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body), signal,
    });
    let j = null;
    try { j = await r.json(); } catch (e) {}
    if (!r.ok) throw new Error((j && j.error) || ("HTTP " + r.status));
    return j;
  }

  let streamBub = null, streamConv = "";

  async function streamRound(messages, bub, tools) {
    const r0 = performance.now();     // 只统计这一轮请求，工具往返不摊进来
    const payload = {
      model: modelId,
      messages,
      max_tokens: maxtokFor(modelId),
      stream: true,
      stream_options: { include_usage: true },
    };
    if (tools && tools.length) { payload.tools = tools; payload.tool_choice = "auto"; }

    let answer = "", reasoning = "", finishReason = null, usage = null;
    let think = null, thinkBody = null;
    let firstTokAt = 0;               // 第一个 token（正文/思考/工具参数都算）
    const calls = [];

    const resp = await fetch(currentBase() + "/v1/chat/completions", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload), signal: ctrl.signal,
    });
    if (!resp.ok || !resp.body) {
      let detail = "HTTP " + resp.status;
      try {
        const txtBody = await resp.text();
        try {
          const jj = JSON.parse(txtBody);
          detail = (jj.error && jj.error.message) || detail;
        } catch (e2) { if (txtBody && txtBody.length < 400) detail = txtBody; }
      } catch (e3) {}
      const err = new Error(detail);
      err.httpStatus = resp.status;
      throw err;
    }

    const reader = resp.body.getReader();
    const dec = new TextDecoder();
    let buf = "";
    let interrupted = false, failure = "";
    while (true) {
      let chunk;
      try {
        chunk = await reader.read();
      } catch (e) {
        // 用户点「停止」：把已经生成的部分留着，交给上层落库成「中断」消息
        if (e.name === "AbortError") { interrupted = true; break; }
        // 模型那头被关掉 / 断流：只要已经收到过内容，也按中断处理，保留半截
        if (answer || reasoning) { interrupted = true; failure = String((e && e.message) || e); break; }
        throw e;
      }
      const { value, done } = chunk;
      if (done) break;
      buf += dec.decode(value, { stream: true });
      const lines = buf.split("\n");
      buf = lines.pop();
      for (const raw of lines) {
        const line = raw.trim();
        if (!line.startsWith("data:")) continue;
        const data = line.slice(5).trim();
        if (data === "[DONE]") continue;
        let j; try { j = JSON.parse(data); } catch (e) { continue; }
        if (j.usage) usage = j.usage;
        const choice = (j.choices || [])[0] || {};
        if (choice.finish_reason) finishReason = choice.finish_reason;
        const d = choice.delta || {};
        // 首 token 时间：解码速度的分母从这里开始，不把 prompt 预填充算进去
        if (!firstTokAt && (d.content || d.reasoning_content || d.tool_calls)) {
          firstTokAt = performance.now();
        }

        if (d.tool_calls) {
          for (const tc of d.tool_calls) {
            const i = typeof tc.index === "number" ? tc.index : calls.length;
            if (!calls[i]) calls[i] = { id: "", type: "function", function: { name: "", arguments: "" } };
            if (tc.id) calls[i].id = tc.id;
            if (tc.function) {
              if (tc.function.name) calls[i].function.name += tc.function.name;
              if (tc.function.arguments) calls[i].function.arguments += tc.function.arguments;
            }
          }
        }
        if (d.reasoning_content) {
          reasoning += d.reasoning_content;
          if (!think) {
            const det = document.createElement("details");
            det.className = "think";
            det.innerHTML = '<summary>思考中…</summary><div class="body"></div>';
            bub.appendChild(det);
            think = det; thinkBody = det.querySelector(".body");
          }
          thinkBody.textContent = reasoning;
          scrollBottom();
        }
        if (d.content) {
          answer += d.content;
          bub.innerHTML = (think ? think.outerHTML : "") + md(answer, { noMath: true });
          if (think) {
            think = bub.querySelector("details.think");
            thinkBody = think ? think.querySelector(".body") : null;
            if (thinkBody) thinkBody.textContent = reasoning;
          }
          scrollBottom();
        }
      }
    }
    // 流式结束：先清掉漏出来的标签/前缀，再整段重绘（公式与 Markdown 才排版）
    answer = sanitizeAnswer(answer);
    if (reasoning || answer) {
      bub.innerHTML = (reasoning ? buildThink(reasoning) : "") + md(answer);
      enhanceCode(bub);
    }
    return { answer, reasoning, finishReason: interrupted ? "abort" : finishReason, usage, ms: Math.max(1, performance.now() - r0),
             ttft_ms: firstTokAt ? Math.round(firstTokAt - r0) : 0,
             decode_ms: firstTokAt ? Math.round(Math.max(1, performance.now() - firstTokAt)) : 0,
             toolCalls: interrupted ? [] : calls.filter(Boolean), interrupted, failure };
  }

  function releaseBusy(myCtrl) {
    if (ctrl === myCtrl) {
      streamingConv = null;
      setBusy(false);
      ctrl = null;
    }
  }

  async function send(opts) {
    const regen = !!(opts && opts.regen);   // 重新生成：提问已经在会话里了，只重跑这一轮
    const fromQueue = !!(opts && opts.fromQueue);   // 队列任务：正文来自队列，不动输入框
    const text = regen ? "" : (fromQueue ? String(opts.text || "") : $("input").value.trim());
    const atts = (regen || fromQueue) ? [] : pendingAtts.slice();
    const imgs = atts.filter((a) => a.kind === "image");
    const txts = atts.filter((a) => a.kind === "text");
    if (busy) return;
    if (!regen && !text && !atts.length) return;
    if (!modelId) {
      if (connecting) return;          // 防止两个 Ctrl+Enter/按钮同时 await connect
      connecting = true;
      try { await connect(); } finally { connecting = false; }
      if (!modelId) return;
    }
    // 先上锁再做任何 await：否则 buildSystem/maybeSummarize 期间用户能再发一条，
    // 两个流会互相覆盖 ctrl / streamingConv
    setBusy(true);
    streamingConv = conv().id;
    const myCtrl = new AbortController();
    ctrl = myCtrl;
    if (imgs.length && !visionOk()) {
      toast(I18N.t("当前模型不支持图片：先在控制台打开「视觉投影」并重启该模型"));
      releaseBusy(myCtrl);
      return;
    }
    // 会话之前用的是别的模型 → 发送前提醒（取消时输入框内容保持原样）
    {
      const prev = conv().model || lastAssistantModel(conv()) || "";
      if (prev && modelId && prev !== modelId) {
        const go = await dialog({
          title: I18N.t("这个会话换了模型"),
          body: '<div class="dlg-tip">' +
                I18N.t("本会话之前使用的是 <b>{prev}</b>，当前是 <b>{cur}</b>。",
                       { prev: esc(nameFor(prev)), cur: esc(nameFor(modelId)) }) + "</div>" +
                '<div class="hintx">' +
                I18N.t("换模型继续，上下文风格和能力会出现跳跃。建议先在控制台把模型换回「{prev}」，或新建一个会话再继续。",
                       { prev: esc(nameFor(prev)) }) + "</div>",
          ok: I18N.t("我已知晓，继续"),
          cancel: I18N.t("取消"),
          danger: false,
        });
        if (!go) {                // 取消：不发送、不清空输入
          releaseBusy(myCtrl);
          return;
        }
      }
    }
    if (!regen && !fromQueue) {
      // 等待期间用户可能已经开始打下一句：只有输入框还是刚才那句时才清空
      const untouched = $("input").value.trim() === text;
      if (untouched) {
        $("input").value = ""; autoGrow();
        const c0 = conv(); if (c0) c0.draft = "";
      }
      pendingAtts = []; renderAttach();
      // 焦点还给输入框：连续打字不用再点一次
      $("input").focus();
    }

    let content = text;
    for (const a of txts) {
      const ext = (a.name.split(".").pop() || "").toLowerCase();
      content += "\n\n【附件：" + a.name + "】\n" + fence(a.text, CODE_LANG[ext] || "");
    }

    const convRef = conv();
    // 停止时要取消「已排队但还没执行」的工具；已经发出的工具调用补一条取消结果，
    // 否则历史里会留下没有 tool 回执的 assistant.tool_calls，下一轮模板可能直接报错。
    let pendingTools = null, pendingIdx = 0;
    const abortErr = () => {
      const err = new Error("aborted");
      err.name = "AbortError";
      return err;
    };
    const cancelPendingTools = () => {
      if (!pendingTools) return;
      for (let i = pendingIdx; i < pendingTools.length; i++) {
        convRef.messages.push({
          role: "tool", tool_call_id: pendingTools[i].id, content: "（已取消：用户停止）",
        });
      }
      pendingTools = null;
    };
    let userMsgRef = null;
    if (!regen) {
      // at 是「实际发出去/被模型收到」的时间（队列里的任务是在出队发送时才记）
      const umsg = { role: "user", content: content, at: Date.now() };
      if (imgs.length) umsg.images = imgs.map((x) => x.url);
      if (txts.length) umsg.files = txts.map((a) => ({ name: a.name, chars: a.text.length }));
      convRef.messages.push(umsg);
      userMsgRef = umsg;
      autoTitle(convRef, text || (txts[0] && txts[0].name) || "图片");
      const ubub = addRow("user", text, umsg.images, umsg.files);
      // 提问气泡底部：发出时间 + 复制（被中断后再补删除入口）
      if (ubub && typeof appendUserMeta === "function") appendUserMeta(ubub, umsg);
      if (convRef.messages.length === 1) renderChat();
    } else if (typeof lastUserIndex === "function") {
      // 重新生成：被中断时也算在这一轮的提问上
      const ui = lastUserIndex(convRef);
      if (ui >= 0) userMsgRef = convRef.messages[ui];
    }

    if (!convRef.model && modelId) { convRef.model = modelId; save(); }
    let sys = "";
    let summaryText = "";
    try {
      await loadPanelDefaults();
      sys = await buildSystem();
      summaryText = await maybeSummarize(convRef);
    } catch (e) {
      toast("准备请求失败：" + (e && e.message ? e.message : e));
      releaseBusy(myCtrl);
      return;
    }
    const tools = permTools();

    streamingConv = convRef.id;
    const t0 = performance.now();
    let usage = null, aborted = false, interruptedSaved = false, finalizer = null;

    try {
      // 用户点停止 / 模型半路断开：把已经生成的部分连同「中断」标记落库。
      // 历史里留一条 assistant 占位，模型才知道这一轮没说完；用户也可以整轮删掉。
      const finalizeInterrupted = (res, bubble) => {
        const pTok = res.usage ? (Number(res.usage.prompt_tokens) || 0) : 0;
        const cTok = res.usage ? (Number(res.usage.completion_tokens) || 0) : 0;
        const msg = {
          role: "assistant", content: res.answer || "", model: modelId, interrupted: true,
          meta: { p: pTok, c: cTok, t: pTok + cTok, ms: Math.round(res.ms || 0),
                  spd: Number((decodeTps(cTok, res.decode_ms) || 0).toFixed(1)),
                  ttft: Math.round(res.ttft_ms || 0), at: Date.now() },
        };
        if (res.reasoning) msg.reasoning = capReasoning(res.reasoning);
        if (res.failure) msg.failure = String(res.failure).slice(0, 200);
        if (turnFiles.length) msg.created = turnFiles;
        convRef.messages.push(msg);
        if (userMsgRef) userMsgRef.interrupted = true;   // 允许在提问上删除这一轮
        save();
        if (bubble) appendInterruptedMark(bubble, msg);
        interruptedSaved = true;
        renderConvs();
      };
      finalizer = finalizeInterrupted;
      const toolUse = { web_search: 0, web_fetch: 0 };
      toolBudgetLeft = 20000;   // 每轮重置工具输出预算
      const turnMsgs = [];   // 仅本轮请求使用，不写进会话、不显示
      const turnFiles = [];   // 本轮生成的文件，回答后显示气泡
      const WEB_SEARCH_CAP = 3;
      const WEB_FETCH_CAP = 4;
      let nudged = false;
      // 信任等级：步数按「一条用户消息」重置，一次工具调用算一步
      const trust = trustPolicy();
      let stepsLeft = trust.steps;
      let stepsWarned = false;
      let answered = false;

      // 收尾统一走这里：正常最终回答、以及步数用尽后的兜底轮都用它
      const settle = (res, bub) => {
        if (!res.answer && !res.reasoning) {
          bub.innerHTML = '<span style="color:var(--dim2)">（空回复，可能是 max_tokens 太小被思考吃光）</span>';
        }
        if (res.finishReason === "length") {
          const warn = document.createElement("div");
          warn.style.cssText = "color:var(--amber);font-size:11.5px;margin-top:8px";
          warn.textContent = "⚠ 达到 max_tokens 上限被截断（当前 " + maxtokFor(modelId) + "），可在控制台这张卡上改大";
          bub.appendChild(warn);
        }
        const pTok = res.usage ? (Number(res.usage.prompt_tokens) || 0) : 0;
        const cTok = res.usage ? (Number(res.usage.completion_tokens) || 0) : 0;
        const finalMsg = {
          role: "assistant", content: res.answer, model: modelId,
          meta: { p: pTok, c: cTok, t: pTok + cTok,
                  ms: Math.round(res.ms || 0),
                  spd: Number((decodeTps(cTok, res.decode_ms) || 0).toFixed(1)),
                  ttft: Math.round(res.ttft_ms || 0), at: Date.now() },
        };
        if (res.reasoning) finalMsg.reasoning = capReasoning(res.reasoning);
        if (turnFiles.length) finalMsg.created = turnFiles;
        convRef.messages.push(finalMsg);
        if (turnFiles.length) turnFiles.forEach((f) => renderFilePill($("thread"), f));
        appendMsgMeta(bub, finalMsg.meta, res.answer, true);
        usage = res.usage;
        convRef.ctxUsed = usage
          ? (usage.prompt_tokens || 0) + (usage.completion_tokens || 0)
          : estimateTokens(convRef);
        save();
        answered = true;
      };

      for (let round = 0; round <= trust.steps; round++) {
        // 停止后不要再发下一轮（尤其是模型已经吐出 tool_calls 时）
        if (myCtrl.signal.aborted) throw abortErr();
        // 联网工具用够次数就收走，避免小模型无限搜索
        // 注意：步数用尽也不要收走 tools —— 否则模型会把 <tool_call> 当正文吐出来；
        //       留着工具、在执行前拒绝，能看到「步数已用尽」的干净提示
        let roundTools = tools;
        if (roundTools) {
          roundTools = roundTools.filter((t) => {
            const n = t.function.name;
            if (n === "web_search" && toolUse.web_search >= WEB_SEARCH_CAP) return false;
            if (n === "web_fetch" && toolUse.web_fetch >= WEB_FETCH_CAP) return false;
            return true;
          });
        }
        // 只保留一条 system：部分模板（如 Qwen）只允许 system 出现在第 0 条，
        // 第二条 system 会直接抛 "System message must be at the beginning"
        const sysText = [sys, summaryText ? "【较早对话的摘要】\n" + summaryText : ""]
          .filter(Boolean).join("\n\n");
        const sysParts = sysText ? [{ role: "system", content: sysText }] : [];
        // 提醒必须追加在历史之后（模型才看得到“刚刚超预算了”）；
        // 且 role 用 user：llama.cpp 模板要求 system 只能在最开头，中途插 system 会直接报错
        const msgs = sysParts
          // 只发摘要之后的消息：被压缩掉的部分由 system 里的摘要代表。
          // 否则「压缩」只是往 system 里多加一段，历史照旧全发，越压越长。
          .concat(convRef.messages.slice(ctxCut(convRef)).map((m) => toApiMessage(m, null)))
          .concat(turnMsgs);
        const bub = (streamBub = addRow("assistant", "", null, null, null, modelId));
        streamConv = convRef.id;
        const rowEl = bub.closest(".row");
        const res = await streamRound(msgs, bub, roundTools);

        if (res.interrupted) {
          // 停止 / 断流：把这一轮的半截回答与思考落库，然后收尾（不重试、不计入工具结果）
          finalizeInterrupted(res, bub);
          aborted = true;
          break;
        }

        if (res.toolCalls.length) {
          const asstMsg = { role: "assistant", content: res.answer || "", tool_calls: res.toolCalls,
                            reasoning: capReasoning(res.reasoning), model: modelId };
          convRef.messages.push(asstMsg);
          save();
          pendingTools = res.toolCalls;
          pendingIdx = 0;
          for (let ti = 0; ti < res.toolCalls.length; ti++) {
            const tc = res.toolCalls[ti];
            pendingIdx = ti;
            if (myCtrl.signal.aborted) { cancelPendingTools(); throw abortErr(); }
            let args = {};
            try { args = JSON.parse(tc.function.arguments || "{}"); } catch (e) {}
            const meta = toolMeta(tc.function.name);
            let r = null;
            if (!meta) {
              r = { ok: false, error: "未知工具 " + tc.function.name,
                    hint: "可用工具见系统提示词里的 tools 列表" };
            } else if (stepsLeft <= 0) {
              // 信任等级给的步数用完了：不执行，直接把「没步数了」回给模型让它收尾
              r = { ok: false,
                    error: "工具步数已用尽（信任等级：" + (TRUST_LABEL[trust.level] || trust.level)
                           + "，最多 " + trust.steps + " 步）",
                    hint: "直接用已经拿到的信息回答，不要再调用工具" };
            } else {
              stepsLeft -= 1;
              // 审批走服务端（v0.2.5）：要不要问人由 /api/tools/check 判定，
              // 需要问时拿一张一次性票据，执行时由后端核销；票据缺失一律拒绝。
              const convId = convRef.id;
              const req = {
                name: tc.function.name, args, level: effectivePerm(),
                role: roleOfAlias(modelId), workspace: sandboxRoot(), conv: convId,
              };
              let r2 = null;
              try {
                const chk = await apiPost("/api/tools/check", req, myCtrl.signal);
                let ticket = "";
                if (chk && chk.needs_confirm) {
                  const t = await apiPost("/api/tools/confirm/request", req, myCtrl.signal);
                  if (!t || !t.ticket) {
                    r2 = { ok: false, error: (t && t.error) || "无法申请审批票据",
                           hint: "重试一次；一直失败就看控制台日志 panel/data/approval.log" };
                  } else {
                    const ans = await approveTool(tc.function.name, args, chk);
                    if (myCtrl.signal.aborted) { cancelPendingTools(); throw abortErr(); }
                    const allow = !!(ans && ans.ok);
                    try {
                      await apiPost("/api/tools/confirm/decide",
                        { ticket: t.ticket, allow, remember: !!(ans && ans.remember) }, myCtrl.signal);
                    } catch (e) {
                      if (myCtrl.signal.aborted) { cancelPendingTools(); throw abortErr(); }
                      /* 决定没送到后端时下面的 exec 也会被拒（fail closed） */
                    }
                    if (!allow) {
                      r2 = { ok: false, error: "用户拒绝执行",
                             hint: "换一种不需要批准的做法，或请用户在弹窗里点允许" };
                    } else {
                      ticket = t.ticket;
                    }
                  }
                }
                if (!r2) {
                  r2 = await apiPost("/api/tools/exec",
                    { ...req, ticket, lang: I18N.getLang() }, myCtrl.signal);
                }
              } catch (e) {
                if (myCtrl.signal.aborted) { cancelPendingTools(); throw abortErr(); }
                r2 = { ok: false, error: String(e.message || e) };
              }
              r = r2;
              await loadApproval(convId).catch(() => {});
            }
            // 失败统一成「❌ 工具 失败：原因 + 提示」，成功保持原样（read/grep 自带行号与路径）
            let out = r && r.ok ? String(r.output || "")
              : ("❌ " + tc.function.name + " 失败：" + ((r && r.error) || "未知错误")
                 + (r && r.hint ? "\n提示：" + r.hint : ""));
            out = clipToolOutput(out);
            renderTrace(bub, tc, out);
            trimWrittenArgs(tc, args, out);   // 正文已落盘，上下文里只留路径和字数
            { const cp = createdPath(tc, out); if (cp) turnFiles.push({ path: cp, name: cp.split(/[\\/]/).pop() }); }
            if (toolUse[tc.function.name] !== undefined) toolUse[tc.function.name] += 1;
            convRef.messages.push({ role: "tool", tool_call_id: tc.id, content: out });
            pendingIdx = ti + 1;
          }
          pendingTools = null;
          if (stepsLeft <= 0 && !stepsWarned) {
            stepsWarned = true;
            // 注意：llama.cpp 的 chat template 要求 system 只能出现在最开头，
            // 中途插 role:system 会让模板直接抛 "System message must be at the beginning"，
            // 所以这类提醒一律用 user 角色，并带【系统提醒】前缀
            turnMsgs.push({
              role: "user",
              content: "【系统提醒】工具步数已用尽（信任等级：" + (TRUST_LABEL[trust.level] || trust.level)
                       + "，最多 " + trust.steps + " 步）。不要再调用工具，直接根据已有信息回答用户。",
            });
          }
          if (!nudged && toolUse.web_search >= WEB_SEARCH_CAP) {
            nudged = true;
            turnMsgs.push({
              role: "user",
              content: "【系统提醒】已经检索到足够资料。请直接根据上面的搜索结果回答用户，不要再调用搜索工具；信息不足就说明不足。",
            });
          }
          if (!res.answer && !res.reasoning && rowEl) rowEl.remove();
          save();
          continue;
        }

        // 没有工具调用 → 这就是最终回答
        settle(res, bub);
        break;
      }

      if (!answered && !aborted) {
        // 步数用尽后模型还在调工具：强制一轮「不带工具」的收尾，保证一定有回答
        turnMsgs.push({
          role: "user",
          content: "【系统提醒】工具预算已经用完，这一轮不允许再调用工具。请直接用已经拿到的信息回答用户；信息不足就明说。",
        });
        const sysText2 = [sys, summaryText ? "【较早对话的摘要】\n" + summaryText : ""]
          .filter(Boolean).join("\n\n");
        const sysParts2 = sysText2 ? [{ role: "system", content: sysText2 }] : [];
        const msgs2 = sysParts2
          .concat(convRef.messages.slice(ctxCut(convRef)).map((m) => toApiMessage(m, null)))
          .concat(turnMsgs);
        const bub2 = addRow("assistant", "", null, null, null, modelId);
        const res2 = await streamRound(msgs2, bub2, null);
        if (res2.interrupted) { finalizeInterrupted(res2, bub2); aborted = true; }
        else settle(res2, bub2);
      }

      refreshCtx();
    } catch (e) {
      // 只认「这一轮的气泡」：会话切走了 / 气泡被重绘掉了，就什么都不写
      const bub = (conv() && conv().id === streamConv && streamBub && streamBub.isConnected)
        ? streamBub : null;
      if (e.name === "AbortError") {
        aborted = true;
        cancelPendingTools();
        // 没走到 streamRound（例如卡在准备请求 / 等工具）也要留一条中断占位，
        // 否则这一轮会变成「有提问、没回答」，之后既删不掉也说不清
        if (!interruptedSaved && finalizer) finalizer({ answer: "", reasoning: "", usage: null, ms: 0 }, bub);
        else if (!interruptedSaved && bub) {
          bub.innerHTML += '<div style="color:var(--amber);font-size:11.5px;margin-top:6px">已停止</div>';
        }
      } else {
        if (bub) {
          const em = String(e.message || e);
          const truncated = /parse tool call|parse_error|missing closing quote|truncat/i.test(em);
          const hint = truncated
            ? '<div style="color:var(--amber);font-size:11.5px;margin-top:6px">'
              + "看起来是模型输出被截断（单次生成上限 " + maxtokFor(modelId) + " token），工具调用参数不完整。"
              + "可以把任务拆小（例如分章写入），或在设置里调大 max_tokens。</div>"
            : "";
          bub.innerHTML =
            '<span style="color:var(--red)">请求失败：' + esc(em.slice(0, 600)) + "</span>" + hint;
        }
      }
    } finally {
      if (ctrl === myCtrl) {
        streamingConv = null;
        setBusy(false);
        ctrl = null;
      }
      if (!aborted) renderConvs();
      else renderChat();   // 中断：按落库后的历史重画，提问底栏才会出现「删除这条提问」
      // 队列：被停止 → 暂停；正常结束 → 自动发下一条（提前布置的任务）
      if (window.queueAfterTurn) queueAfterTurn(aborted);
    }
  }

  function autoGrow() {
    const t = $("input");
    t.style.height = "auto";
    t.style.height = Math.min(180, t.scrollHeight) + "px";
  }

  // ---- 显式导出：classic script 之间只通过这份清单通信 ----
  window.apiPost = apiPost;

  window.streamRound = streamRound;
  window.releaseBusy = releaseBusy;
  window.send = send;
  window.autoGrow = autoGrow;
})();
