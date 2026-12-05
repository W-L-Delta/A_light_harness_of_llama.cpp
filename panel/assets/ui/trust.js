// trust.js —— 控制台模块
// 说明：与同目录模块共享全局作用域（classic script），加载顺序见 HTML。

  // ---------------- 信任等级 ----------------
  const TRUST_META = {
    conservative: { label: "保守", ask: "always", steps: 3, desc: "每次写 / 删 / 执行都确认（读取不弹）" },
    standard: { label: "标准", ask: "kind", steps: 8, desc: "写 / 删 / 执行每类第一次问（读取不弹）" },
    lenient: { label: "宽松", ask: "risk", steps: 15, desc: "只有执行命令 / 删除 / 工作区外写才问" },
    custom: { label: "自定义", ask: "kind", steps: 8, desc: "自己定询问策略和步数" },
  };
  const TRUST_ASK_TEXT = { always: "每次都问", kind: "同类问一次", risk: "只问高危", never: "从不询问" };
  const TRUST_TOOLS_TEXT = { off: "关闭", read: "只读", write: "可写", full: "可执行" };
  const TRUST_RANK = { conservative: 0, standard: 1, lenient: 2, custom: 1 };
  const trustSuggestCache = {};

  function trustCard() {
    const ms = (state.data && state.data.models) || {};
    return ms[state.selected] || {};
  }

  function renderTrust() {
    const m = trustCard();
    const level = m.trust || "standard";
    $("#trustWho").textContent = m.label ? T("当前卡片：{label}", { label: m.label }) : "—";
    document.querySelectorAll("#trustPills button").forEach((b) => {
      b.classList.toggle("on", b.dataset.trust === level);
    });
    const ask = m.trust_ask || (TRUST_META[level] || {}).ask || "kind";
    const steps = m.trust_steps || (TRUST_META[level] || {}).steps || 8;
    $("#trustLine").innerHTML = T("询问：<b>{ask}</b> · 最多 <b>{steps}</b> 步", {
      ask: esc(T(TRUST_ASK_TEXT[ask] || ask)),
      steps: steps,
    })
      + (level === "custom" ? "" : T("（{desc}）", { desc: esc(T((TRUST_META[level] || {}).desc || "")) }));
    $("#trustCustom").style.display = level === "custom" ? "flex" : "none";
    if (level === "custom") {
      $("#trustAsk").value = ask;
      $("#trustSteps").value = steps;
    }
    const toolsSel = $("#trustTools");
    if (toolsSel) toolsSel.value = m.tools_level || "off";
    const toolsHint = $("#trustToolsHint");
    if (toolsHint) {
      toolsHint.textContent = T("只对这张卡生效：只读 = 只能读文件，可写 = 能改文件，可执行 = 能跑命令");
    }
    renderTrustAuto(m.role, m);
  }

  async function renderTrustAuto(role, m) {
    if (!role) return;
    let j = trustSuggestCache[role];
    if (!j) {
      try {
        const r = await fetch("/api/trust/suggest?model=" + encodeURIComponent(role), { cache: "no-store" });
        j = await r.json();
        if (!r.ok) throw new Error(j.error || ("HTTP " + r.status));
        trustSuggestCache[role] = j;
      } catch (e) {
        $("#trustAuto").textContent = "";
        return;
      }
    }
    const reasons = (j.reasons || []).map(trustReasonText).join(" · ");
    const manual = m && m.trust_explicit && m.trust !== j.level;
    $("#trustAuto").innerHTML = T("自动判定：<b>{label}</b>（{reasons}）", {
      label: esc(T(j.label || j.level)),
      reasons: esc(reasons),
    })
      + (manual ? T(" · 当前为手动选择") : "")
      + (j.lenient_ok ? "<br>" + esc(T("这个模型能力足以用「宽松」——但宽松等于基本不设防，想清楚再选。")) : "");
  }

  async function setTrust(level, ask, steps) {
    const m = trustCard();
    if (!m || !m.exists) { toast(T("先选一张有模型文件的卡"), true); return; }
    const payload = { model: state.selected, trust: level };
    if (level === "custom") {
      payload.ask = ask || $("#trustAsk").value;
      payload.steps = steps != null ? steps : Number($("#trustSteps").value);
    }
    try {
      await api("/api/trust", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      trustSuggestCache[state.selected] = null;
      await refresh();
      toast(T("信任等级已改：{label}", { label: T((TRUST_META[level] || {}).label || level) }));
    } catch (e) { toast(e.message, true); }
  }

  document.querySelectorAll("#trustPills button").forEach((b) => {
    b.addEventListener("click", () => {
      const level = b.dataset.trust;
      if (level === "custom") {
        $("#trustCustom").style.display = "flex";
        $("#trustAsk").value = trustCard().trust_ask || "kind";
        $("#trustSteps").value = trustCard().trust_steps || 8;
        document.querySelectorAll("#trustPills button").forEach((x) => x.classList.toggle("on", x === b));
        return;
      }
      const cur = trustCard().trust || "standard";
      if (TRUST_RANK[level] > TRUST_RANK[cur]
        && !confirm(T("放宽到「{label}」：{desc}\n\n模型误操作的机会会变大，确定改吗？", {
          label: T(TRUST_META[level].label),
          desc: T(TRUST_META[level].desc),
        }))) return;
      setTrust(level);
    });
  });
  const trustToolsSel = $("#trustTools");
  if (trustToolsSel) {
    trustToolsSel.addEventListener("change", async () => {
      const m = trustCard();
      if (!m || !m.exists) { toast(T("先选一张有模型文件的卡"), true); return; }
      try {
        await api("/api/trust", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ model: state.selected, tools_level: trustToolsSel.value }),
        });
        await refresh();
        toast(T("工具权限已改：{label}", {
          label: T(TRUST_TOOLS_TEXT[trustToolsSel.value] || trustToolsSel.value),
        }));
      } catch (e) { toast(e.message, true); }
    });
  }
  $("#trustSave").addEventListener("click", () => {
    setTrust("custom", $("#trustAsk").value, Number($("#trustSteps").value));
  });
