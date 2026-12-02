// i18n.js —— 控制台英文词表（中文源文作 key；没有英文时回退中文）
// 说明：静态 DOM 用 data-i18n / data-i18n-title / data-i18n-placeholder，
// 动态文案用 I18N.t("中文源")。语言跟随聊天设置（localStorage["llama-lang"]），
// 控制台不提供语言选择器；本页收到 storage 事件后由共享 i18n 自动切换。
(function () {
  "use strict";
  var I18N = window.I18N;
  if (!I18N) return;

  I18N.register({
    // ---------------- 顶部 / 外壳 ----------------
    "llama.cpp 控制台": "llama.cpp Console",
    "检测中": "Checking",
    "保活任务：每 3 分钟检查一次 llama-server": "Keep-alive task: checks llama-server every 3 minutes",
    "保活": "Keep-alive",
    "切换到对话面板": "Switch to the chat panel",
    "对话": "Chat",
    "重启": "Restart",
    "停止": "Stop",
    "重启全部": "Restart all",
    "停止全部": "Stop all",
    "逐个重启全部常驻实例（8080 单实例不参与）": "Restart every resident instance one by one (the 8080 single instance is not involved)",
    "重启 llama-server": "Restart llama-server",
    "停掉全部常驻实例（常驻集合保留）": "Stop all resident instances (residency set is kept)",
    "停止 llama-server": "Stop llama-server",
    "配置": "Config",
    "备份": "Backups",
    "仅本机可访问": "Local access only",
    "关闭面板": "Close panel",
    "关闭面板后端？llama-server 不受影响。": "Close the panel backend? llama-server is not affected.",
    "面板已关闭，可关闭此标签页。": "Panel closed. You can close this tab.",

    // ---------------- 模型卡 ----------------
    "加载的模型": "Loaded models",
    "同一时刻只能常驻一个模型": "Only one model can be resident at a time",
    "让多个模型同时占着显存，切模型就不用重启": "Keep several models in VRAM so switching doesn't need a restart",
    "多模型常驻": "Multi-model residency",
    "扫描 models\\ 目录": "Scan models\\ directory",
    "＋ 新建模型卡": "＋ New model card",
    "找出目录里还没配置的 gguf，可一键填到槽位": "Find gguf files not yet configured and assign them to a slot in one click",
    "models 目录里没有可用的 .gguf 模型，放入文件后刷新即可。": "No usable .gguf models in the models directory. Add files and refresh.",
    "空卡槽": "Empty slot",
    "未配置模型 · 在下方「扫描」列表里选一个 gguf": "No model configured · pick a gguf in the Scan list below",
    "原文件不在磁盘上：{file} · 重新选一个": "File not on disk: {file} · choose another",
    "勾选后这个模型会一直占着显存": "Keep this model in VRAM while checked",
    "常驻": "Resident",
    "常驻中": "Resident",
    "运行中": "Running",
    "复制": "Copy",
    "删除这张模型卡": "Delete this model card",
    " · 端口 {port} · 显存 {vram} MiB · 内存 {ram} MiB": " · port {port} · VRAM {vram} MiB · RAM {ram} MiB",
    " · 端口 {port} 被占用（{owner}）": " · port {port} is occupied ({owner})",
    " · 端口 {port} 被占用": " · port {port} is occupied",
    " · 未启动（端口 {port}）": " · not started (port {port})",
    "常驻集合：{list}": "Residency set: {list}",
    "（未选）": "(none selected)",
    " · 端口 {port} 起": " · starting at port {port}",
    "常驻 {on}/{total}": "Resident {on}/{total}",
    "常驻：实例未启动": "Resident: no instance running",
    "{on}/{total} 个实例运行中": "{on}/{total} instances running",
    "已配置 → {label}": "Configured → {label}",
    "目录里没有 gguf 文件": "No gguf files in the directory",
    "扫描中…": "Scanning…",
    "扫描到 {n} 个 gguf，其中 {u} 个未配置": "Found {n} gguf files, {u} not configured",
    "扫描失败：{msg}": "Scan failed: {msg}",
    "写入配置": "Write config",
    "写入中…": "Writing…",
    "{name} 已写入配置，重启后生效": "{name} written to config; takes effect after restart",
    "删除模型卡「{role}」？\n只删除配置项，不会删模型文件。": "Delete model card \"{role}\"?\nOnly the config entry is removed; model files are kept.",
    "删除失败：{msg}": "Delete failed: {msg}",

    // ---------------- 新建模型卡 ----------------
    "新建模型卡": "New model card",
    "槽位名（自动小写，空格/点/横线/中文会变成下划线）": "Slot name (lowercased automatically; spaces/dots/dashes/Chinese become underscores)",
    "例如 qwen3_8b": "e.g. qwen3_8b",
    "显示名（可留空，默认同槽位名）": "Display name (optional, defaults to slot name)",
    "例如 千问3.8": "e.g. Qwen3.8",
    "模型文件": "Model file",
    "（没扫描到 gguf，请先点「扫描」或手填路径）": "(no gguf scanned yet; click Scan or enter a path)",
    "或手动填路径（相对仓库根，或绝对路径）": "Or enter a path manually (relative to repo root, or absolute)",
    "视觉投影（自动匹配；可手动改，不匹配会警告）": "Vision projector (auto-matched; editable, mismatch warns)",
    "不使用视觉投影": "No vision projector",
    "取消": "Cancel",
    "创建": "Create",
    "创建中…": "Creating…",
    "将使用槽位名：{name}": "Slot name will be: {name}",
    "槽位名最终只能用 a-z、0-9、下划线，2-32 字符（首尾下划线会被去掉）": "Slot name allows only a-z, 0-9, underscores, 2-32 chars (leading/trailing underscores are stripped)",
    "未选择投影：这个槽位不能开视觉": "No projector selected: vision can't be enabled for this slot",
    "⚠ 该投影与模型名不匹配，加载很可能失败（确认后仍会写入）": "⚠ This projector doesn't match the model name; loading will likely fail (still written after confirmation)",
    "✓ 与模型名匹配": "✓ Matches the model name",
    "槽位名不合法": "Invalid slot name",
    "请选择或填写模型文件": "Choose or enter a model file",
    "这个视觉投影和模型名对不上，加载大概率会失败。\n确定还要这样配置吗？": "This vision projector doesn't match the model name; loading will likely fail.\nConfigure it this way anyway?",

    // ---------------- 模型参数 ----------------
    "模型参数": "Model parameters",
    "写入 [{section}] 段": "Writes to [{section}] section",
    "[{section}] 段": "[{section}] section",
    "改动写入 llama.conf.ini 后重启服务": "Changes are written to llama.conf.ini, then the service restarts",
    "按这台机器的硬件和你这张卡的用途，给出一套参数": "Suggest settings based on this machine's hardware and this card's purpose",
    "一键推荐": "Recommend",
    "应用并重启": "Apply & restart",
    "GPU 层数": "GPU layers",
    "上下文": "Context",
    "线程 / 并发": "Threads / concurrency",
    "线程": "Threads",
    "槽位": "Slots",
    "KV 缓存": "KV cache",
    "开启": "On",
    "关闭": "Off",
    "关闭窗口": "Close",
    "开": "On",
    "关": "Off",
    "视觉投影": "Vision projector",
    "可用": "Available",
    "当前模型不可用": "Not available for this model",
    "投影文件：{file}": "Projector file: {file}",
    "没有可用投影": "No projector available",
    "没有与模型匹配的投影文件（新建卡时会自动配对）": "No projector matching this model (auto-paired when creating a card)",
    "投影文件不存在：{file}": "Projector file not found: {file}",
    "投影与模型名不匹配，已禁用：{file}": "Projector doesn't match the model name; disabled: {file}",
    "视觉可用（{file}）": "Vision available ({file})",
    "联网": "Web access",
    "渲染": "Rendering",
    "关闭（最快）": "Off (fastest)",
    "自动（抓不到才渲染）": "Auto (render only when fetch fails)",
    "总是渲染（最慢）": "Always render (slowest)",
    "直连 403 或正文太短时用 Edge 无头渲染": "Use headless Edge rendering when direct fetch returns 403 or too little text",
    "站点接口": "Site APIs",
    "站点接口关": "Site APIs off",
    "B 站 / GitHub / 知乎走官方接口，比抓页面稳": "Bilibili / GitHub / Zhihu via official APIs — more stable than scraping",
    "搜索兜底": "Search fallback",
    "搜索兜底关": "Search fallback off",
    "前面都失败时用搜索摘要顶上（会标注不完整）": "Fall back to search snippets when everything fails (marked incomplete)",
    "Jina 兜底": "Jina fallback",
    "Jina 兜底关": "Jina fallback off",
    "直连失败时用 r.jina.ai 转正文（JS 重页面 / PDF）": "Convert the page via r.jina.ai when direct fetch fails (JS-heavy pages / PDFs)",
    "系统代理": "System proxy",
    "直连": "Direct",
    "走 Clash / 加速器；关掉则强制直连": "Use Clash / accelerators; off forces direct connections",
    "SearXNG": "SearXNG",
    "自建 SearXNG（零 key，最稳）；留空则不用": "Self-hosted SearXNG (no key, most stable); leave empty to disable",
    "自定义 API": "Custom API",
    "返回 JSON 的搜索接口，{q} 替换成查询词": "A JSON search endpoint; {q} is replaced by the query",
    "（熔断 {left}s）": " (cooling down {left}s)",
    "引擎：—": "Engines: —",
    "引擎：{list}": "Engines: {list}",
    "搜索 {engine} · 单页 {chars} 字符 · 内网访问已拦截": "Search {engine} · {chars} chars per page · LAN access blocked",
    "关闭后模型工具列表里不会出现联网工具": "When off, web tools don't appear in the model's tool list",
    "历史摘要": "History summary",
    "全局 · 上下文超过阈值时压缩旧对话": "Global · compress old turns when context exceeds the threshold",
    "占用超过": "Trigger above",
    "% 时触发 · 保留最近": "% · keep last",
    "轮原文": "turns verbatim",
    "单次上限": "Max tokens per request",
    "对话程序的默认上限；那边若单独改过会优先用自己的值": "Default cap for the chat app; its own setting wins if changed there",
    "显示名": "Display name",
    "对话里显示的名字": "Name shown in chat",
    "留空则用模型 id，例如：小南": "Leave empty to use the model id, e.g. Xiaonan",
    "改完自动保存；对话程序的头像、模型列表、模型列表都会用它": "Saves automatically; used by the chat app's avatars and model lists",
    "对话里显示为「{name}」": "Shown in chat as \"{name}\"",
    "留空则用模型 id（{id}）": "Leave empty to use model id ({id})",
    "无": "None",
    "头像": "Avatar",
    "对话里显示": "Shown in chat",
    "上传…": "Upload…",
    "恢复默认": "Reset to default",
    "默认图标": "Default icon",
    "全局主色": "Global main colour",
    "胶囊和按钮": "Pills and buttons",
    "用默认强调色": "Use the default accent colour",
    "只影响胶囊/按钮；未设置时跟随主题色": "Affects pills/buttons only; follows the theme colour when unset",
    "背景/面板/文字整套按它推导；未设置时用设置里的默认主题色": "The whole palette (background/panels/text) is derived from it; falls back to the default theme colour",
    "自定义强调色": "Custom accent colour",
    "跟随主题色": "Follows the theme colour",
    "（未配置）": " (not configured)",
    "命令审计": "Command audit",
    "清除": "Clear",
    "强调色": "Accent colour",
    "执行": "run",
    "拒绝": "refused",
    "风险：": "risks: ",
    "点「刷新」加载最近 50 条": "Click Refresh to load the latest 50 entries",
    "shell 每次执行或被拒都记一条；最多 4MB，超出轮转成 .log.1":
      "One entry per shell run or refusal; rotates at 4 MB",
    "还没有记录：shell 工具一次都没执行过": "Nothing yet: the shell tool has never run",
    "读取失败：{msg}": "Failed to read: {msg}",
    "跟随设置里的默认主题色": "Follows the default theme colour in settings",
    "关闭面板": "Close panel",
    "是否同时停止模型服务？停掉的话保活任务会关闭，下次打开面板时自动恢复。":
      "Also stop the model service? The keep-alive task will be disabled and restored next time the panel starts.",
    "只关面板（模型继续运行）": "Close panel only (model keeps running)",
    "停模型并关闭": "Stop model and close",
    "面板已关闭，模型服务也已停止。可以关闭此标签页了。": "Panel closed and model service stopped. You can close this tab.",
    "面板已关闭（模型仍在后台运行）。可以关闭此标签页了。": "Panel closed (the model keeps running in the background). You can close this tab.",
    "未设置（默认黑）": "Not set (black by default)",
    "模型外观": "Model appearance",
    "只影响这一个模型卡在对话页的显示": "Affects only how this model card appears in the chat page",
    "聊天背景": "Chat background",
    "只对这个模型生效": "Applies to this model only",
    "不传则只显示默认渐变": "Leave empty to keep the default gradient",
    "已设置自定义背景": "Custom background set",
    "主题色": "Theme colour",
    "用默认主题色": "Use the default theme colour",
    "整套配色按它推导；未设置时用设置里的默认主题色":
      "The whole palette is derived from it; falls back to the default theme colour in settings",
    "未设置（用默认主题色）": "Not set (using the default theme colour)",
    "自定义主题色": "Custom theme colour",
    "清除失败：{msg}": "Clear failed: {msg}",
    "自定义头像": "Custom avatar",
    "已保存自定义头像": "Custom avatar saved",
    "已恢复默认图标": "Reset to default icon",
    "上传失败：{msg}": "Upload failed: {msg}",
    "重置失败：{msg}": "Reset failed: {msg}",
    "模型提示词": "Model prompt",
    "仅对该模型生效": "Applies to this model only",
    "例如：你叫 Qwen，回答尽量简短，代码一律用 C 风格。": "e.g. You are Qwen. Keep answers short; always write code in C style.",
    "保存提示词": "Save prompt",
    "与对话程序设置里的系统提示词叠加；改完自动保存，下一条消息生效": "Layered on top of the chat app's system prompt; saves automatically and applies to the next message",
    "这条提示词只给「{label}」用，当前运行的是「{loaded}」，切过去才生效": "This prompt applies only to \"{label}\"; currently running \"{loaded}\", so switch to it to take effect",
    "已保存 · {time}（{size}）": "Saved · {time} ({size})",
    "{n} 字": "{n} chars",
    "已清空": "cleared",
    "保存失败：{msg}": "Save failed: {msg}",
    "已保存 · 对话里显示为「{name}」": "Saved · shown in chat as \"{name}\"",
    "已清空 · 对话里用模型 id（{id}）": "Cleared · chat uses model id ({id})",
    "未保存…（停手一会儿会自动存）": "Unsaved… (saves automatically when you pause)",
    "采样参数": "Sampling parameters",
    "该模型自己的段": "This model's own section",
    "空=关闭": "Empty = off",
    "Qwen 官方：temp 1.0 / top_p 0.95 / top_k 20 / presence 1.5 / repeat 1.0；代码任务把 presence 改 0、temp 改 0.6": "Qwen official: temp 1.0 / top_p 0.95 / top_k 20 / presence 1.5 / repeat 1.0; for coding tasks set presence to 0 and temp to 0.6",

    // ---------------- 一键推荐 ----------------
    "1（单会话）": "1 (single session)",
    "{n} 个": "{n} sessions",
    "这张卡主要干什么（可多选）": "What is this card mainly for? (multi-select)",
    "聊天": "Chat",
    "代码": "Code",
    "长文": "Long text",
    "翻译": "Translate",
    "角色/创意": "Role-play / creative",
    "速度 ↔ 质量：": "Speed ↔ quality: ",
    "（往右更准但更吃显存，往左更快）": "(right = more accurate but uses more VRAM; left = faster)",
    "每个会话上下文": "Context per session",
    "同时开几个会话": "Concurrent sessions",
    "显存不够时": "When VRAM is short",
    "允许溢出到内存（慢一点但跑得起来）": "Allow spilling into RAM (slower but it runs)",
    "能力开关": "Capability toggles",
    "图片": "Images",
    "工具权限上限": "Tool permission ceiling",
    "只读": "Read-only",
    "可写": "Writable",
    "可执行": "Executable",
    "高级：KV 量化 / extra_args": "Advanced: KV quantization / extra_args",
    "先选一张有模型文件的卡": "Select a card with a model file first",
    "（{section}）": " ({section})",
    "只写这张卡，不动别的卡；不会自动重启": "Writes this card only, leaves other cards alone; no auto restart",
    "生成建议": "Generate suggestions",
    "总上下文": "Total context",
    "并发槽": "Parallel slots",
    "工具上限": "Tool ceiling",
    "视觉": "Vision",
    "项": "Item",
    "当前": "Current",
    "建议（可改）": "Suggested (editable)",
    "装得下": "Fits",
    "装不下（会 OOM 或需要降配）": "Doesn't fit (OOM or lower settings needed)",
    "显存：<b>{total}</b> MiB 总 · 其它实例占 {others} · 预留 {reserve} → 可用 <b>{avail}</b> MiB": "VRAM: <b>{total}</b> MiB total · other instances {others} · reserved {reserve} → available <b>{avail}</b> MiB",
    "本次占用（GPU 侧）：权重 {weights}/{weightsAll} + KV {kv}/{kvAll} + 缓冲 {buffer}": "This run (GPU side): weights {weights}/{weightsAll} + KV {kv}/{kvAll} + buffer {buffer}",
    " + 投影 {mb}": " + projector {mb}",
    "（GPU 份额 {pct}%）": "(GPU share {pct}%)",
    "超出 {mb} MiB": "Over by {mb} MiB",
    "预计速度：<b>{tps}</b>（{src}）· 质量档：<b>{tier}</b>（经验值）": "Estimated speed: <b>{tps}</b> ({src}) · quality tier: <b>{tier}</b> (heuristic)",
    "待实测": "not measured yet",
    "采样：{list}": "Sampling: {list}",
    "GGUF：{layers} 层 · {heads} 头 / KV {kv} · 训练上下文 {ctx}": "GGUF: {layers} layers · {heads} heads / KV {kv} · trained context {ctx}",
    " · 专家 {n}": " · experts {n}",
    "当前配置保持不变：GPU 层数 {ngl} · 上下文 {ctx}": "Current settings kept: GPU layers {ngl} · context {ctx}",
    "返回修改": "Back to edit",
    "没有可写入的建议": "No suggestion to apply",
    "只写配置，不重启": "Writes config only, no restart",
    "写入这张卡": "Write to this card",
    "已写入这张卡，点「应用并重启」后生效": "Written to this card; click Apply & restart to take effect",
    "一键推荐已写入（未重启）；点「应用并重启」生效": "Recommendation written (not restarted); click Apply & restart to take effect",
    // 后端返回的判定标签（ttps 来源 / 质量档）
    "高": "High",
    "中高": "Medium-high",
    "中": "Medium",
    "低": "Low",
    "未知": "Unknown",
    "按带宽粗估": "rough estimate by bandwidth",
    "按带宽粗估（含专家下 CPU）": "rough estimate by bandwidth (experts on CPU)",
    "实测（近似配置）": "measured (similar config)",
    "探测不到显存": "VRAM not detected",

    // ---------------- 信任等级 ----------------
    "模型信任等级": "Model trust level",
    "保守": "Conservative",
    "标准": "Standard",
    "宽松": "Lenient",
    "自定义": "Custom",
    "保守 · 每次必问，最多 3 步": "Conservative · ask every time, up to 3 steps",
    "标准 · 同类问一次，最多 8 步": "Standard · ask once per kind, up to 8 steps",
    "宽松 · 只问高危，最多 15 步": "Lenient · high-risk only, up to 15 steps",
    "每次写 / 删 / 执行都确认（读取不弹）": "Confirm every write / delete / exec (reads don't prompt)",
    "写 / 删 / 执行每类第一次问（读取不弹）": "Ask once per kind for write / delete / exec (reads don't prompt)",
    "只有执行命令 / 删除 / 工作区外写才问": "Ask only for exec / delete / writes outside the workspace",
    "自己定询问策略和步数": "Define the ask policy and step limit yourself",
    "询问": "Ask",
    "每次都问": "Every time",
    "同类问一次": "Once per kind",
    "只问高危": "High-risk only",
    "从不询问": "Never",
    "最多步数": "Max steps",
    "保存": "Save",
    "这不是权限：权限决定能不能用工具，信任等级决定用的时候问不问、能连用几步。": "This is not a permission: permissions decide which tools can be used; trust decides whether to ask and how many steps can run in a row.",
    "当前卡片：{label}": "Current card: {label}",
    "询问：<b>{ask}</b> · 最多 <b>{steps}</b> 步": "Ask: <b>{ask}</b> · up to <b>{steps}</b> steps",
    "（{desc}）": " ({desc})",
    "自动判定：<b>{label}</b>（{reasons}）": "Auto decision: <b>{label}</b> ({reasons})",
    "模型模板里没找到工具调用支持": "No tool-call support found in the model template",
    "模板支持工具调用": "Template supports tool calls",
    "主流家族，工具调用相对稳定": "Mainstream family; tool use is relatively stable",
    "模板支持工具，但只有约 {n}B，工具调用容易跑偏": "Template supports tool calls, but only about {n}B — tool use is error-prone",
    "约 {n}B": "about {n}B",
    " · 当前为手动选择": " · manually set",
    "这个模型能力足以用「宽松」——但宽松等于基本不设防，想清楚再选。": "This model is capable enough for Lenient — but Lenient means almost no guard rails; choose carefully.",
    "这个模型能力足以用「宽松」，但宽松等于基本不设防。": "This model is capable enough for Lenient, but Lenient means almost no guard rails.",
    "⚠ 已偏离自动判定（{label}）：{desc}": "⚠ Differs from the auto decision ({label}): {desc}",
    "自动判定是「{auto}」，你要改成「{next}」。\n\n{desc}\n\n放宽后模型连续误操作的机会会变大（尤其小模型/工具调用不稳的）。确定改吗？": "The auto decision is \"{auto}\"; you want \"{next}\".\n\n{desc}\n\nRelaxing increases the chance of repeated model mistakes (especially small models / unstable tool use). Continue?",
    "自动判定是「{auto}」，收紧成「{next}」：\n\n{desc}\n\n会更频繁打断你。确定改吗？": "The auto decision is \"{auto}\"; tightening to \"{next}\":\n\n{desc}\n\nYou'll be interrupted more often. Continue?",
    "信任等级已改：{label}": "Trust level changed: {label}",
    "放宽到「{label}」：{desc}\n\n模型误操作的机会会变大，确定改吗？": "Relax to \"{label}\": {desc}\n\nModels are more likely to act by mistake. Continue?",

    // ---------------- 服务状态 ----------------
    "服务状态": "Service status",
    "加载中": "Loading",
    "加载中…": "Loading…",
    "未运行": "Not running",
    "已停止": "Stopped",
    "已运行 {uptime}": "Up for {uptime}",
    "{n} 秒": "{n}s",
    "{n} 分钟": "{n} min",
    "{h} 小时 {m} 分": "{h} h {m} min",
    "已加载上下文": "Loaded context",
    "量化 / 参数量": "Quant / params",
    "进程 PID": "Process PID",
    "上次生成速度": "Last generation speed",
    "保活任务": "Keep-alive task",
    "下次检查": "Next check",
    "系统内存 RAM": "System RAM",
    "本机 GPU": "Local GPU",
    "已隐藏": "Hidden",
    "（估算）": "(estimated)",
    "（未运行）": " (not running)",
    "其余/空闲 {pct}%": "Other / free {pct}%",
    "llama-server 工作集 {gb} GB": "llama-server working set {gb} GB",
    "systemd 已启用": "enabled in systemd",
    "systemd 未启用": "not enabled in systemd",
    "未注册": "not registered",
    "无法查询": "unavailable",
    "已启用": "Enabled",
    "已关闭": "Disabled",
    "计划任务 llama-keepalive 未注册": "Scheduled task llama-keepalive is not registered",
    "保活：每 3 分钟检查一次 llama-server": "Keep-alive: checks llama-server every 3 minutes",
    "\n上次：{time}": "\nLast: {time}",
    "\n下次：{time}": "\nNext: {time}",
    "空闲": "Idle",
    "处理中…": "Working…",
    "上次操作成功": "Last action succeeded",
    "上次操作失败": "Last action failed",
    "正在应用并重启…": "Applying and restarting…",
    "正在重启…": "Restarting…",
    "正在停止…": "Stopping…",
    "正在重启常驻实例…": "Restarting resident instances…",
    "正在重启全部常驻实例…": "Restarting all resident instances…",
    "正在恢复单实例 8080…": "Restoring single instance on 8080…",
    "等待操作…": "Waiting for action…",

    // ---------------- 对话测速 ----------------
    "对话测速": "Chat benchmark",
    "调完参数跑一次，验证稳定性与速度": "Run once after tuning to verify stability and speed",
    "运行": "Run",
    "生成 tok/s": "Gen tok/s",
    "生成 tokens": "Generated tokens",
    "总耗时 ms": "Total time ms",
    "结果会显示在这里": "Results will appear here",
    "用一句话介绍你自己。": "Introduce yourself in one sentence.",
    "生成中…": "Generating…",
    "等待模型响应…": "Waiting for the model response…",
    "（空响应）": "(empty response)",
    "生成完成：{tps} tok/s": "Done: {tps} tok/s",
    "失败：{msg}": "Failed: {msg}",

    // ---------------- 调参参考 / 日志 ----------------
    "调参参考": "Tuning reference",
    "运行日志": "Runtime logs",
    "自动刷新": "Auto refresh",
    "刷新": "Refresh",
    "（日志为空）": "(log is empty)",
    "（文件不存在）": "(file not found)",

    // ---------------- 动作 / 提示 ----------------
    "模型已切换/参数已生效": "Model switched / parameters applied",
    "服务已重启": "Service restarted",
    "服务已停止": "Service stopped",
    "常驻实例参数已生效": "Resident instance settings applied",
    "常驻实例已重启": "Resident instances restarted",
    "已恢复单实例 8080": "Restored single instance on 8080",
    "操作完成": "Done",
    "完成：{text}": "Done: {text}",
    "启动失败，请查看下方日志": "Start failed; check the logs below",
    "启动失败": "Start failed",
    "常驻实例 :{port}{state}": "Resident instance :{port}{state}",
    "（运行中，重启后生效）": " (running; takes effect after restart)",
    "（未运行，会启动它）": " (not running; it will be started)",
    "不在常驻集合（只写配置，不重启任何服务）": "Not in the residency set (config only, no service restart)",
    "将写入配置：\n模型 {model} · ngl {ngl} · ctx {ctx}\n\n常驻模式：{where}\n8080 单实例不受影响。继续？": "Will write config:\nmodel {model} · ngl {ngl} · ctx {ctx}\n\nResidency mode: {where}\nThe 8080 single instance is unaffected. Continue?",
    "将写入配置并重启服务：\n模型 {model} · ngl {ngl} · ctx {ctx}\n\n当前服务会短暂中断。继续？": "Will write config and restart the service:\nmodel {model} · ngl {ngl} · ctx {ctx}\n\nThe current service will briefly go down. Continue?",
    "正在写入配置…": "Writing config…",
    "启动 llama-server…": "Starting llama-server…",
    "重启全部常驻实例（{n} 个）？\n\n会逐个停掉再启动，可能要一两分钟；8080 单实例不参与。继续？": "Restart all {n} resident instances?\n\nEach one is stopped and started in turn; this can take a minute or two. The 8080 single instance is not involved. Continue?",
    "停止全部常驻实例（最多 {n} 个）？\n\n常驻集合保留，之后可以再启动；保活任务（每 3 分钟）会把它们重新拉起。": "Stop all resident instances (up to {n})?\n\nThe residency set is kept and they can be started again; the keep-alive task (every 3 minutes) will bring them back up.",
    "停止 llama-server？\n保活任务（每 3 分钟）会把它重新拉起。": "Stop llama-server?\nThe keep-alive task (every 3 minutes) will bring it back up.",
    "停止失败：{out}": "Stop failed: {out}",
    "正在加载 {role}…": "Loading {role}…",
    "正在停止 {role}…": "Stopping {role}…",
    "开启「多模型常驻」可能跑不动": "Enabling multi-model residency may not fit",
    "· 显存：需要约 {need} GB，可用约 {have} GB": "· VRAM: needs about {need} GB, about {have} GB available",
    "· 内存：需要约 {need} GB，本机共 {have} GB": "· RAM: needs about {need} GB, {have} GB total on this machine",
    "不够时后加载的模型会直接失败（不影响已经跑起来的），": "If it doesn't fit, models loaded later will fail outright (already-running ones are unaffected),",
    "也可能把系统拖慢。建议先取消用不到的勾选，或调低上下文 / GPU 层数。": "and the system may slow down. Uncheck what you don't need, or lower context / GPU layers.",
    "开启失败：{msg}": "Failed to enable: {msg}",
    "关闭失败：{msg}": "Failed to disable: {msg}",
    "已复制模型 ID：{id}": "Copied model ID: {id}",
    "切换失败": "Toggle failed",
    "切换失败：{msg}": "Toggle failed: {msg}",
    "保活已开启：服务挂掉会自动拉起": "Keep-alive enabled: the service restarts automatically if it dies",
    "保活已关闭：服务停止后不再自动拉起": "Keep-alive disabled: a stopped service won't be restarted automatically",
    "（隐私模式已隐藏）": "(hidden in privacy mode)",
    "无法连接面板后端：{msg}": "Cannot reach the panel backend: {msg}",
  });

  // ---- 语言初始化：本脚本在 body 末尾加载（DOM 已解析），先按 localStorage 定语言。
  //      共享 i18n 之后还会在 DOMContentLoaded 再 apply 一次，重复执行无害。
  I18N.init();

  // ---- 静态属性覆盖不到的默认文案（input 初值 / 空状态占位） ----
  var TEST_PROMPT_DEFAULTS = ["用一句话介绍你自己。", "Introduce yourself in one sentence."];

  function syncRuntimeDefaults() {
    var jobLog = document.getElementById("jobLog");
    if (jobLog && jobLog.classList.contains("empty")) jobLog.textContent = I18N.t("等待操作…");
    var testText = document.getElementById("testText");
    if (testText && testText.classList.contains("empty")) testText.textContent = I18N.t("结果会显示在这里");
    var testPrompt = document.getElementById("testPrompt");
    if (testPrompt) {
      // 只在还是默认提示语时跟着语言走，不覆盖用户自己改过的内容
      var cur = String(testPrompt.value || "").trim();
      if (!cur || TEST_PROMPT_DEFAULTS.indexOf(cur) >= 0) testPrompt.value = I18N.t("用一句话介绍你自己。");
    }
  }

  // ---- 语言切换后重渲染动态文案（共享 i18n 已经先 apply 了静态 DOM） ----
  function rerenderDynamic() {
    try {
      var box = document.getElementById("modelList");
      if (box) box.dataset.sig = "";        // 模型卡按文案缓存了签名，语言变了要强制重建
      var promptEl = document.getElementById("sModelPrompt");
      var nameEl = document.getElementById("sModelName");
      var savedPrompt = promptEl ? promptEl.value : null;
      var savedName = nameEl ? nameEl.value : null;
      if (typeof window.renderModels === "function") window.renderModels();
      if (typeof window.fillForm === "function") window.fillForm();
      // 别冲掉还没保存的输入（fillForm 会按模型状态回填）
      if (promptEl && savedPrompt !== null) promptEl.value = savedPrompt;
      if (nameEl && savedName !== null) nameEl.value = savedName;
      if (typeof window.renderStatus === "function") window.renderStatus();
      if (typeof window.renderTrust === "function") window.renderTrust();
      if (typeof window.refreshTips === "function") window.refreshTips();
      if (typeof window.rerenderScanIfOpen === "function") window.rerenderScanIfOpen();
      if (typeof window.rerenderRecommendIfOpen === "function") window.rerenderRecommendIfOpen();
      if (typeof window.renderLogs === "function") window.renderLogs();
      syncRuntimeDefaults();
    } catch (e) {
      if (window.console && window.console.warn) window.console.warn("i18n: 重渲染动态文案失败", e);
    }
  }

  document.addEventListener("llama-langchange", rerenderDynamic);
  syncRuntimeDefaults();
})();

I18N.register({
  "对话程序的默认上限": "Default cap for the chat app.",
  "已是全部 32 层上 GPU，再往上加没有收益；往下调显存省得很少、速度掉很多。":
    "already puts all 32 layers on the GPU; raising it gains nothing, while lowering it saves little VRAM and costs a lot of speed.",
  "显存吃紧时优先压": "When VRAM is tight, lower",
  "（q8_0 → q4_0），而不是降 ngl。": "(q8_0 → q4_0) instead of ngl.",
  "长上下文很吃显存：先看 KV 缓存涨了多少，再决定要不要降。":
    "Long contexts eat VRAM: check how much KV cache grew before lowering anything.",
  "MoE 模型可以用": "For MoE models, use",
  "让专家留在内存，显著降低显存占用。": "to keep experts in RAM and cut VRAM use significantly.",
  "改完点「应用并重启」，再用上面的对话测速对比速度。":
    "Click Apply & restart, then compare speed with the chat benchmark above.",
});

I18N.register({
  "未检测到": "Not detected",
  "读取本机参考失败：{msg}": "Failed to load local reference: {msg}",
  "未选择模型。": "No model selected.",
  "未检测到可用 NVIDIA 显卡；以下建议只适用于 CPU 推理。":
    "No NVIDIA GPU detected; the advice below applies only to CPU inference.",
  "-ngl 已是全部 {layers} 层上 GPU；再往上加没有收益，往下调通常省不了多少显存、却会明显掉速度。":
    "-ngl already puts all {layers} layers on the GPU; raising it gains nothing, while lowering it usually saves little VRAM and costs noticeable speed.",
  "-ngl 当前只 {ngl}/{layers} 层上 GPU；显存有余量时优先提高它，接近上限时再考虑降低（速度会掉）。":
    "-ngl currently has only {ngl}/{layers} layers on the GPU; raise it while VRAM is available, and only lower it near the limit (speed will drop).",
  "模型层数未知；先按当前值和实测显存调整。":
    "Model layer count is unknown; start from the current values and measured VRAM.",
  "显存已用 {used}/{total} MiB（{pct}%）；优先降 ctx 或 KV 量化，再考虑降 ngl / 换量化。":
    "VRAM is at {used}/{total} MiB ({pct}%); reduce ctx or KV precision first, then consider lowering ngl or using a smaller quant.",
  "显存还有余量（约 {free}/{total} MiB）；可以尝试提高 ngl 或上下文，再用测速验证。":
    "VRAM has headroom (about {free}/{total} MiB); try raising ngl or context, then verify with the benchmark.",
  "上下文 {ctx} 超过模型训练上下文 {train}；建议降到 {train} 以内。":
    "Context {ctx} exceeds the model training context {train}; reduce it to {train} or less.",
  "当前上下文 {ctx} tokens，KV 约占 {kv} MiB；长上下文先看 KV 占用。":
    "Context is {ctx} tokens and KV cache is about {kv} MiB; for long contexts, check KV usage first.",
  "当前 KV 缓存约 {kv} MiB（{ctk}/{ctv}）；显存紧张可试 q8_0→q4_0，质量略降。":
    "KV cache is about {kv} MiB ({ctk}/{ctv}); under VRAM pressure try q8_0→q4_0 with a small quality trade-off.",
  "KV 已经是 {ctk}/{ctv}，继续压缩空间有限；优先降 ctx。":
    "KV is already {ctk}/{ctv}; further compression is limited, so reduce ctx first.",
  "Flash Attn 关闭；llama.cpp 支持时开启通常更省显存、更快。":
    "Flash Attn is off; when supported by llama.cpp, enabling it usually saves VRAM and improves speed.",
  "检测到 MoE（{experts} experts）；可试 --n-cpu-moe 把专家放内存，显存降、速度也会降。":
    "MoE detected ({experts} experts); try --n-cpu-moe to keep experts in RAM — lower VRAM, lower speed.",
  "已使用 --n-cpu-moe：专家在 CPU，优先保证注意力层在 GPU。":
    "--n-cpu-moe is active: experts are on CPU; keep the attention layers on the GPU.",
  "并发 {parallel} × 每会话 ctx = 总上下文 {ctx}；并发越高总 KV 越大。":
    "Parallel {parallel} × per-session ctx = total context {ctx}; more slots means a larger total KV cache.",
  "最近一次测速：{tps} tok/s（记录于 ctx {ctx}）。":
    "Latest benchmark: {tps} tok/s (recorded at ctx {ctx}).",
  "需要按用途 / 质量 / 并发重算一套具体数值：点右上角「一键推荐」。":
    "To recalculate values for purpose / quality / concurrency, use “Recommend” at the top right.",
  "本机 {gpu} · 显存已用 {used}/{total} MiB · {model} · ngl {ngl}/{layers} · ctx {ctx}":
    "Local {gpu} · VRAM {used}/{total} MiB · {model} · ngl {ngl}/{layers} · ctx {ctx}",
  "暂无额外建议；先选一个模型。": "No extra advice yet; select a model first.",
});
