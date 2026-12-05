# -*- coding: utf-8 -*-
"""聊天 P2（审计 2026-12-06 第 9～19 条）修复守卫。

分两层：
1. 静态层：把「修法」钉成可回归的代码形状（隐私埋点、节流/批量滚动、键盘可访问性、
   旧 WebKit 语法、i18n、队列恢复、附件清理、accent 服务端迁移标记、tooltip 换行）。
2. 行为层：用 node + vm 直接跑 tests/js/chat_p2.test.cjs（请求失败落库、摘要 abort、
   队列早退恢复/正确会话、accent 迁移标记 flush 回服务端）。

没装 node 时行为层跳过 —— 不能因为缺工具让整套测试红掉。
"""
import re
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CHAT = ROOT / "web" / "assets" / "chat"
PAGE = ROOT / "web" / "chat.html"
CSS = ROOT / "web" / "assets" / "chat.css"
I18N = CHAT / "i18n.js"
SCRIPT = ROOT / "tests" / "js" / "chat_p2.test.cjs"


def read(path):
    return path.read_text(encoding="utf-8")


def js(name):
    return read(CHAT / name)


class P2BehaviorTest(unittest.TestCase):
    def test_behavior_script_exists(self):
        self.assertTrue(SCRIPT.exists(), "tests/js/chat_p2.test.cjs 不见了")
        self.assertTrue((CHAT / "queue.js").exists())
        self.assertTrue((CHAT / "state.js").exists())

    def test_behavior(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("没有 node，跳过聊天 P2 行为测试")
        proc = subprocess.run(
            [node, str(SCRIPT)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180,
        )
        self.assertEqual(proc.returncode, 0,
                         f"聊天 P2 行为测试失败：\n{proc.stdout}\n{proc.stderr}")
        self.assertIn("全部通过", proc.stdout)


class P2_9FailurePersistTest(unittest.TestCase):
    """失败不落库：非 Abort 失败要写带 failure 的 assistant 占位，队列不自动发下一条。"""

    def test_tools_saves_failure_placeholder(self):
        tools = js("tools.js")
        self.assertIn("failed: true", tools)
        self.assertIn("failure: em.slice(0, 600)", tools)
        self.assertIn("userMsgRef.interrupted = true", tools)
        self.assertIn("queueAfterTurn(aborted, convRef.id, failed)", tools)

    def test_render_msg_shows_failure_after_refresh(self):
        msg = js("render-msg.js")
        self.assertIn("function appendFailureMark(", msg)
        self.assertIn("appendFailureMark(bub, m)", msg)          # renderChat 刷新后重画
        self.assertIn("m.failed", msg)                            # toApiMessage/renderChat 识别
        css = read(CSS)
        self.assertIn(".failure-mark{", css)
        self.assertIn(".failure-hint{", css)


class P2_10SummarizeAbortTest(unittest.TestCase):
    """摘要阶段停止：signal 进 fetch、每个 await 后检查；没真正发请求就不写空占位。"""

    def test_summarize_accepts_signal(self):
        text = js("summarize.js")
        self.assertIn("async function summarizeHistory(convRef, from, upto, signal)", text)
        self.assertIn("signal: signal || undefined", text)
        self.assertIn("async function maybeSummarize(convRef, signal)", text)
        self.assertIn("isAbortError(e)) throw e", text)
        self.assertIn("checkAbort()", text)

    def test_send_passes_signal_and_guards_placeholder(self):
        tools = js("tools.js")
        self.assertIn("maybeSummarize(convRef, myCtrl.signal)", tools)
        self.assertIn("chatStarted = true", tools)
        # 中止分支：没真正开始请求时撤销提问，只有 chatStarted 才走中断占位
        self.assertIn("} else if (!interruptedSaved && finalizer) {", tools)
        self.assertIn("if (!chatStarted) {", tools)
        self.assertIn("rollbackBeforeStart", tools)


class P2_11PasteLogPrivacyTest(unittest.TestCase):
    """粘贴/拖放调试日志不再上报剪贴板正文/URI。"""

    def test_ui_log_lines_do_not_include_content(self):
        text = js("events-input.js")
        log_lines = [ln for ln in text.splitlines() if "uiLog(" in ln]
        self.assertTrue(any("paste types=" in ln for ln in log_lines))
        self.assertTrue(any("drop types=" in ln for ln in log_lines))
        for ln in log_lines:
            self.assertNotIn("getData", ln, f"调试日志还在读剪贴板内容：{ln.strip()}")
            self.assertNotIn("slice(0, 120)", ln)
            self.assertNotIn('" uri="', ln)
            self.assertNotIn('" text="', ln)


class P2_12StreamRenderPerfTest(unittest.TestCase):
    """流式渲染节流 + 批量插入后只滚一次。"""

    def test_stream_paint_is_throttled(self):
        tools = js("tools.js")
        self.assertIn("STREAM_PAINT_MS", tools)
        self.assertIn("schedulePaint();", tools)
        self.assertIn("paintStream", tools)
        # 每个 delta 直接全量 md() 的旧写法不能回来
        self.assertNotIn('bub.innerHTML = (think ? think.outerHTML : "") + md(answer, { noMath: true });',
                         tools)

    def test_render_chat_batches_rows_and_scroll(self):
        msg = js("render-msg.js")
        self.assertIn("document.createDocumentFragment()", msg)
        self.assertIn("box.appendChild(frag);", msg)
        # addRow 内部不能再逐行强制滚动
        add_row = msg[msg.index("function addRow("):msg.index("// 注意：reasoning")]
        self.assertNotIn("scrollBottom", add_row)
        # renderTrace 同样接受容器、批量重绘时不自己滚
        ui = js("tools-ui.js")
        trace = ui[ui.index("function renderTrace("):ui.index("// ---- 显式导出")]
        self.assertIn('container || $("thread")', trace)
        self.assertNotIn("scrollBottom", trace)


class P2_13KeyboardA11yTest(unittest.TestCase):
    """会话/工作区/设置入口/摘要/权限菜单项可 Tab 聚焦，Enter/Space 触发。"""

    def test_bind_activate_helper(self):
        core = js("core.js")
        self.assertIn("function bindActivate(", core)
        self.assertIn("window.bindActivate = bindActivate;", core)

    def test_sidebar_rows_are_buttons(self):
        sidebar = js("render-sidebar.js")
        self.assertIn('setAttribute("tabindex", "0")', sidebar)
        self.assertIn('setAttribute("role", "button")', sidebar)
        self.assertGreaterEqual(sidebar.count("bindActivate("), 6)
        self.assertIn('role="button" tabindex="0"', sidebar)

    def test_settings_and_summary_and_perm_menu(self):
        html = read(PAGE)
        self.assertRegex(html, r'id="openSettings"[^>]*role="button"[^>]*tabindex="0"')
        self.assertRegex(html, r'id="btnSum"[^>]*role="button"[^>]*tabindex="0"')
        settings = js("events-settings.js")
        self.assertIn('bindActivate($("openSettings")', settings)
        events = js("events.js")
        self.assertIn('bindActivate($("btnSum")', events)
        policy = js("tools-policy.js")
        self.assertIn("itemActivate", policy)
        self.assertIn('setAttribute("tabindex", "0")', policy)

    def test_focus_visible_styles(self):
        css = read(CSS)
        self.assertIn("button:focus-visible", css)
        self.assertIn(":focus-within", css)


class P2_14OldWebKitTest(unittest.TestCase):
    """旧 WebKit：去 lookbehind、CSS inset 展开；?. 保留（现代 WebKit 支持）。"""

    def test_no_lookbehind_in_chat_js(self):
        offenders = []
        for path in sorted(CHAT.glob("*.js")):
            text = read(path)
            for m in re.finditer(r"\(\?<[=!]", text):
                offenders.append(f"{path.name}:{text[:m.start()].count(chr(10)) + 1}")
        self.assertEqual(offenders, [], "聊天页还有正则后顾断言（旧 WebKit 解析期失败）：" + str(offenders))

    def test_no_css_inset_shorthand(self):
        self.assertNotIn("inset:", read(CSS), "CSS inset 简写在旧 WebKit 不生效，要展开成 top/right/bottom/left")

    def test_nullish_operator_removed(self):
        offenders = [p.name for p in sorted(CHAT.glob("*.js")) if "??" in read(p)]
        self.assertEqual(offenders, [], "还有空值合并运算符，旧 WebKit 解析失败：" + str(offenders))

    def test_optional_chaining_allowed(self):
        # ?. 保留（Safari 13.1+/WebKitGTK 已支持）；只要页面有语法基线注释即可
        self.assertIn("可选链", read(PAGE))


class P2_15AnswerBarI18nTest(unittest.TestCase):
    """回答底栏/代码复制按钮走 I18N.t，中英切换生效。"""

    def test_meta_bar_uses_i18n(self):
        msg = js("render-msg.js")
        meta = msg[msg.index("function appendMsgMeta("):msg.index("// 给渲染出来的代码块")]
        self.assertIn('I18N.t("复制")', meta)
        self.assertIn('I18N.t("重新生成")', meta)
        self.assertIn('I18N.t("删除本轮")', meta)
        self.assertIn('I18N.t("复制失败")', meta)
        self.assertNotIn(">⧉ 复制<", meta)
        self.assertNotIn("↻ 重新生成</button>", meta)

    def test_code_copy_uses_i18n(self):
        msg = js("render-msg.js")
        code = msg[msg.index("function enhanceCode("):msg.index("// 单轮工具输出总预算")]
        self.assertIn('I18N.t("已复制")', code)
        self.assertIn('I18N.t("复制失败")', code)

    def test_dictionary_entries_exist(self):
        table = read(I18N)
        for key in ("复制这条回答的原文", "重新生成这条回答", "删除这一轮（提问+回答）",
                    "completion ÷ 解码耗时（不含 prompt 预填充与工具往返）",
                    "回答完成时间", "已删除这一轮", "复制失败"):
            self.assertIn(f'"{key}"', table, f"i18n.js 缺词条：{key}")


class P2_16QueueTest(unittest.TestCase):
    """队列：早退恢复条目、正确会话、防重入。"""

    def test_queue_restores_and_scopes_conversation(self):
        queue = js("queue.js")
        self.assertIn("function queueRestoreFront(", queue)
        self.assertIn("function convById(", queue)
        self.assertIn("let queueSending = false;", queue)
        self.assertIn("async function queueStartNext(opts)", queue)
        self.assertIn("function queueAfterTurn(aborted, convId, failed)", queue)
        self.assertIn("queueRestoreFront(convId, item)", queue)

    def test_send_exposes_early_return_status(self):
        tools = js("tools.js")
        self.assertIn("const wantConv =", tools)
        self.assertIn("if (busy) return false;", tools)
        self.assertIn("return chatStarted;", tools)


class P2_17AttachmentScopeTest(unittest.TestCase):
    """pendingAtts 全局：切会话/工作区必须清空，不能把 A 的图附到 B。"""

    def test_clear_attachments_helper(self):
        send = js("send.js")
        self.assertIn("function clearAttachments()", send)
        self.assertIn("window.clearAttachments = clearAttachments;", send)

    def test_switch_points_clear_attachments(self):
        sidebar = js("render-sidebar.js")
        self.assertGreaterEqual(sidebar.count("clearAttachments()"), 4)
        self.assertGreaterEqual(js("workspaces.js").count("clearAttachments()"), 2)
        self.assertIn("clearAttachments()", js("events.js"))
        self.assertIn("clearAttachments()", js("events-settings.js"))


class P2_18AccentMigrateServerTest(unittest.TestCase):
    """accent 迁移标记存服务端 settings.accentMigrated。"""

    def test_marker_is_in_settings(self):
        state = js("state.js")
        self.assertIn("accentMigrated", state)
        self.assertIn("accentMigrationPending", state)
        self.assertIn("function finishLoad(", state)
        # 旧的「只看 localStorage」写法不能再回来
        self.assertNotIn('if (!localStorage.getItem("llama-theme-v2"))', state)

    def test_reset_keeps_marker(self):
        settings = js("events-settings.js")
        self.assertIn("accentMigrated: true", settings)


class P2_19TooltipWrapTest(unittest.TestCase):
    """长 tooltip / 队列全文要能看到，不能 nowrap+ellipsis。"""

    def test_tip_allows_multiline(self):
        css = read(CSS)
        tip = css[css.index(".tip{"):css.index(".tip[hidden]")]
        self.assertIn("white-space:normal", tip)
        self.assertNotIn("text-overflow:ellipsis", tip)
        self.assertNotIn("white-space:nowrap", tip)

    def test_queue_text_wraps(self):
        css = read(CSS)
        qtext = css[css.index(".queue-dock .qtext{"):]
        qtext = qtext[:qtext.index("}") + 1]
        self.assertIn("white-space:normal", qtext)
        self.assertNotIn("text-overflow:ellipsis", qtext)


if __name__ == "__main__":
    unittest.main()
