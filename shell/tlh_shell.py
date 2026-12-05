#!/usr/bin/env python3
# ============================================================
#  tlh_shell.py —— 独立窗口外壳 v2（GTK3 + WebKit2）
#
#  相比 v1 的改动：
#    · 单实例：重复点击图标不会开第二个窗口（用文件锁）
#    · 统一图标：设置 WM class = tlh，Dock 里就是这个图标
#    · 两个标签页：聊天 / 控制台 各自独立，互不顶掉
#    · 控制台页首次切换时才加载，省内存
#  自检： python3 tlh_shell.py --check
# ============================================================
import fcntl
import json
import os
import sys
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
LOG = os.path.join(HERE, "shell.log")
LOCK = os.path.join(HERE, "shell.lock")
CHAT_URL = "http://127.0.0.1:8090/chat"
CONSOLE_URL = "http://127.0.0.1:8090/"
TITLE = "TL Harness"
WMCLASS = "tlh"
_WINDOWS = []   # create 信号打开的额外窗口，保持引用防止被回收

os.environ.setdefault("WEBKIT_DISABLE_COMPOSITING_MODE", "1")
os.environ.setdefault("WEBKIT_DISABLE_DMABUF_RENDERER", "1")

# L-07：GNOME 里设了 manual 代理时，WebKit 连 127.0.0.1 也会走代理，而浏览器会绕过
# localhost —— 外壳就白屏 / 报 Could not connect to proxy server。先把本机地址塞进
# NO_PROXY（给 libsoup 等下游看），WebKit 自身再用 NO_PROXY 模式覆盖（见 main）。
_NO_PROXY = "127.0.0.1,localhost,::1"


def _apply_no_proxy_env():
    for name in ("NO_PROXY", "no_proxy"):
        parts = [p for p in os.environ.get(name, "").split(",") if p]
        for host in _NO_PROXY.split(","):
            if host not in parts:
                parts.append(host)
        os.environ[name] = ",".join(parts)


_apply_no_proxy_env()


def log(msg):
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(msg.rstrip() + "\n")
    except OSError:
        pass


def already_running():
    """返回 True 表示已有实例在跑（这次直接退出，避免开第二个窗口）"""
    fh = open(LOCK, "w")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return True
    globals()["_LOCK_HANDLE"] = fh  # 保持引用，进程存活期间锁才有效
    return False


def _proxy_probe():
    """Gio 解析本机地址时会不会走代理？浏览器绕过 localhost，外壳以前不绕（L-07）。"""
    try:
        from gi.repository import Gio
        proxies = Gio.ProxyResolver.get_default().lookup(CHAT_URL, None)
        if proxies:
            print("本机代理        =", " / ".join(proxies))
        else:
            print("本机代理        = 直连（无代理）")
    except Exception as e:
        print("本机代理        = 查询失败:", e)


def check():
    print("DISPLAY         =", os.environ.get("DISPLAY"))
    print("WAYLAND_DISPLAY =", os.environ.get("WAYLAND_DISPLAY"))
    print("XDG_SESSION_TYPE=", os.environ.get("XDG_SESSION_TYPE"))
    print("NO_PROXY        =", os.environ.get("NO_PROXY") or "（未设置）")
    print("外壳策略        = 启动时强制本机直连（NO_PROXY / WebKit NO_PROXY）")
    _proxy_probe()
    try:
        import gi
        gi.require_version("Gtk", "3.0")
        from gi.repository import Gtk
        print("GTK             =", Gtk.get_major_version(), Gtk.get_minor_version(), Gtk.get_micro_version())
    except Exception as e:
        print("GTK             = 失败:", e)
        return 2
    for ver in ("4.1", "4.0"):
        try:
            gi.require_version("WebKit2", ver)
            from gi.repository import WebKit2  # noqa: F401
            print("WebKit2         =", ver)
            return 0
        except Exception:
            continue
    print("WebKit2         = 不可用")
    return 2


def main():
    if already_running():
        log("已有实例在运行，本次启动直接退出")
        return 0
    try:
        import gi
        gi.require_version("Gtk", "3.0")
        from gi.repository import Gtk, GLib, Gdk

        WebKit = None
        for ver in ("4.1", "4.0"):
            try:
                gi.require_version("WebKit2", ver)
                from gi.repository import WebKit2 as WebKit  # noqa: F401
                break
            except Exception:
                continue
        if WebKit is None:
            log("错误：找不到 WebKit2")
            return 2

        # 关掉 WebKit 的页面缓存，避免面板更新了页面却仍显示旧版
        try:
            ctx = WebKit.WebContext.get_default()
            ctx.set_cache_model(WebKit.CacheModel.DOCUMENT_VIEWER)
            settings = WebKit.Settings.get_default()
            settings.set_enable_page_cache(False)
        except Exception as e:
            log("关闭页面缓存失败（忽略）: %r" % (e,))

        # 本机直连：GNOME manual 代理会拦 127.0.0.1，浏览器绕过 localhost 而 WebKit 不绕（L-07）。
        # 不同 WebKit2 版本 API 不同，逐个探测；都失败时还有模块级 NO_PROXY 兜底。
        proxy_mode = "env"
        try:
            ctx = WebKit.WebContext.get_default()
            mode = None
            for enum_name in ("NetworkProxyMode", "NetworkProxySettingsMode"):
                mode = getattr(getattr(WebKit, enum_name, None), "NO_PROXY", None)
                if mode is not None:
                    break
            applied = False
            if mode is not None:
                setter = getattr(ctx, "set_network_proxy_mode", None)
                if setter is not None:
                    try:
                        setter(mode)
                        applied, proxy_mode = True, "webcontext-mode"
                    except Exception:
                        pass
                if not applied:
                    setter = getattr(ctx, "set_network_proxy_settings", None)
                    if setter is not None:
                        try:
                            setter(mode, None)
                            applied, proxy_mode = True, "webcontext-settings"
                        except Exception:
                            pass
            if not applied and mode is not None:
                ns_cls = getattr(WebKit, "NetworkSession", None)
                ns_get = getattr(ns_cls, "get_default", None) if ns_cls is not None else None
                session = ns_get() if ns_get is not None else None
                setter = getattr(session, "set_proxy_settings", None) if session is not None else None
                if setter is not None:
                    try:
                        setter(mode, None)
                        applied, proxy_mode = True, "network-session"
                    except Exception:
                        pass
        except Exception as e:
            log("设置 WebKit 本机直连失败（忽略）: %r" % (e,))
        log("代理：本机直连（%s; NO_PROXY=%s）" % (proxy_mode, os.environ.get("NO_PROXY", "")))

        GLib.set_prgname(WMCLASS)
        GLib.set_application_name(TITLE)

        log("启动 DISPLAY=%s WAYLAND_DISPLAY=%s" % (os.environ.get("DISPLAY"), os.environ.get("WAYLAND_DISPLAY")))

        win = Gtk.Window(title=TITLE)
        win.set_default_size(1280, 860)
        win.set_wmclass(WMCLASS, WMCLASS)   # 让 Dock/任务栏认出这是同一个应用
        # 图标：优先外壳目录的 icon.png；没有就用仓库里的 app.png（和桌面入口同一张）
        icon = next((p for p in (os.path.join(HERE, "icon.png"),
                                 os.path.join(HERE, "..", "web", "assets", "app.png"))
                     if os.path.isfile(p)), "")
        if icon:
            try:
                win.set_icon_from_file(icon)
            except Exception as e:
                log("设置图标失败（忽略）: %r" % (e,))

        # 页面 → 外壳 的桥：window.__llamaShell({type:"open-console"|"open-chat"})
        # 两个页面（聊天 / 控制台）都会注入，切面板不用靠浏览器跳转
        shell_actions = {}

        def on_shell_message(_ucm, value):
            try:
                raw = value.get_js_value().to_string() if hasattr(value, "get_js_value") else value.to_string()
            except Exception:
                raw = ""
            log("页面消息: " + str(raw)[:200])
            try:
                kind = json.loads(raw).get("type", "")
            except Exception:
                kind = ""
            fn = shell_actions.get(kind)
            if fn is not None:
                GLib.idle_add(lambda: (fn(), False)[1])
            return False

        def make_view():
            v = WebKit.WebView()
            fail_tries = {"n": 0}

            try:
                ucm = v.get_user_content_manager()
                ucm.register_script_message_handler("llama")
                ucm.connect("script-message-received::llama", on_shell_message)
            except Exception as e:
                log("注册脚本消息失败（忽略）: %r" % (e,))

            def on_load_changed(_v, ev):
                if ev != WebKit.LoadEvent.FINISHED:
                    return
                fail_tries["n"] = 0   # 成功加载后重置自动重试计数
                js = ("window.__llamaShell=function(m){try{"
                      "window.webkit.messageHandlers.llama.postMessage(JSON.stringify(m));"
                      "}catch(e){}};")
                try:
                    _v.run_javascript(js, None, None, None)
                except Exception as e:
                    log("注入 shell 桥失败（忽略）: %r" % (e,))

            def on_create(_view, action):
                """页面里 window.open / target=_blank：开一个独立窗口，不要顶掉聊天页。"""
                try:
                    req = action.get_request()
                    uri = req.get_uri() if req else ""
                except Exception:
                    uri = ""
                if not uri:
                    return None
                log("新窗口打开: " + uri)
                try:
                    new_view = WebKit.WebView()
                    new_view.load_uri(uri)
                    win = Gtk.Window(title=TITLE)
                    win.set_default_size(1000, 800)
                    win.add(new_view)
                    win.show_all()
                    _WINDOWS.append(win)

                    def on_destroy(w):
                        try:
                            _WINDOWS.remove(w)
                        except ValueError:
                            pass

                    win.connect("destroy", on_destroy)
                except Exception as exc:
                    log("新窗口失败，改为原地加载: %r" % (exc,))
                    _view.load_uri(uri)
                return None

            def on_fail(_view, _evt, uri, error):
                log("加载失败 %s: %s" % (uri, getattr(error, "message", error)))
                # 面板可能比外壳晚几秒才起来：自动重试，别留一个死掉的错误页。
                # 桌面入口现在会先起面板，但手动启动/重启面板时也会走到这里。
                fail_tries["n"] += 1
                if fail_tries["n"] <= 20:
                    GLib.timeout_add_seconds(
                        2, lambda: (_view.load_uri(uri), False)[1])

            def on_decide(view, decision, decision_type):
                """主框架导航只允许本地面板与 data:/about:，其余交给新窗口。

                聊天页是单页应用：任何外部导航都会把界面顶掉且无法返回。
                """
                try:
                    if decision_type != WebKit.PolicyDecisionType.NAVIGATION_ACTION:
                        return False
                    action = decision.get_navigation_action()
                    req = action.get_request() if action else None
                    uri = (req.get_uri() if req else "") or ""
                    if not uri:
                        return False
                    low = uri.lower()
                    if low.startswith(("file:", "data:", "about:", "blob:")):
                        if low.startswith("file:"):
                            log("拦截 file:// 导航: " + uri)
                            decision.ignore()
                            return True
                        return False
                    if low.startswith(("http://127.0.0.1", "http://localhost", "http://[::1]")):
                        return False
                    log("拦截外部导航（请用新窗口）: " + uri)
                    decision.ignore()
                    try:
                        Gtk.show_uri(None, uri, Gdk.CURRENT_TIME)
                    except Exception:
                        pass
                    return True
                except Exception as exc:
                    log("decide-policy 异常: %r" % (exc,))
                return False

            try:
                v.connect("create", on_create)
                v.connect("load-failed", on_fail)
                v.connect("decide-policy", on_decide)
                v.connect("load-changed", on_load_changed)
            except Exception as e:
                log("挂载信号失败: %r" % (e,))
            return v

        chat = make_view()
        chat.load_uri(CHAT_URL + "?t=" + str(int(time.time())))
        console = make_view()
        console_state = {"loaded": False}

        nb = Gtk.Notebook()
        nb.set_tab_pos(Gtk.PositionType.TOP)
        nb.set_show_tabs(False)   # 用顶部的「聊天 / 控制台」按钮切换，标签栏省掉
        nb.append_page(chat, Gtk.Label(label="聊天"))
        nb.append_page(console, Gtk.Label(label="控制台"))

        def ensure_console_loaded():
            """控制台页首次真正需要时才 load_uri（省内存）。

            以前只在 switch-page 里加载：启动后不点「控制台」直接点「浮出」，
            浮出去的 WebView 是空白页；浮出状态下点「刷新」也只会刷聊天页（F-06 / GTK-01）。
            切页 / 浮出 / 浮出状态刷新都先走这里；已加载过就什么都不做，避免重复 load
            把控制台的页面状态刷掉。
            """
            if console_state["loaded"]:
                return
            console_state["loaded"] = True
            console.load_uri(CONSOLE_URL)
            log("加载控制台")

        def on_switch(_nb, _page, idx):
            if idx == 1:
                ensure_console_loaded()

        nb.connect("switch-page", on_switch)

        # ---- 浮出 / 收回控制台（浮出后同一时刻只有一个窗口）----
        float_win = {"win": None}

        def reattach_console(select=True):
            parent = console.get_parent()
            if parent is not None:
                parent.remove(console)
            if nb.get_n_pages() == 1:
                nb.append_page(console, Gtk.Label(label="控制台"))
            if select:
                nb.set_current_page(1)

        def update_float_btn():
            try:
                float_btn.set_label("收回" if float_win["win"] is not None else "浮出")
            except Exception:
                pass

        def do_float():
            if float_win["win"] is not None:
                float_win["win"].present()
                return
            ensure_console_loaded()   # 没点过「控制台」也要先加载，否则浮出去是空白 WebKit
            w = Gtk.Window(title="TL Harness 控制台")
            w.set_default_size(1280, 860)
            try:
                w.set_wmclass(WMCLASS, WMCLASS)
            except Exception:
                pass
            if console.get_parent() is not None:
                console.get_parent().remove(console)     # 从 notebook 摘下来
            hb = Gtk.HeaderBar()
            hb.set_show_close_button(True)
            hb.props.title = "TL Harness 控制台"
            dock_btn = Gtk.Button(label="收回")
            dock_btn.connect("clicked", lambda *_: do_dock())
            hb.pack_start(dock_btn)
            w.set_titlebar(hb)
            w.add(console)
            # 点窗口 X 等于「收回」，不能直接把 WebView 一起销毁
            w.connect("delete-event", lambda *_: (do_dock(), True)[1])
            w.connect("destroy", lambda *_: (float_win.update({"win": None}), update_float_btn()))
            w.show_all()
            float_win["win"] = w
            update_float_btn()
            log("控制台已浮出")

        def do_dock():
            w = float_win["win"]
            if w is None:
                return
            float_win["win"] = None
            try:
                w.remove(console)      # 先把 view 摘出来，别被窗口 destroy 一起带走
            except Exception:
                pass
            try:
                w.destroy()
            except Exception:
                pass
            reattach_console(select=True)
            update_float_btn()
            log("控制台已收回")

        def switch_console():
            w = float_win["win"]
            if w is not None:          # 已浮出：聚焦那个窗口，不再切/不用再开
                w.present()
                return
            ensure_console_loaded()
            nb.set_current_page(1)

        def reload_current():
            # 浮出时窗口里只有控制台：刷新必须刷它，不能按 notebook 的当前页（聊天）来
            if float_win["win"] is not None:
                ensure_console_loaded()
                console.reload()
                return
            idx = nb.get_current_page()
            (console if idx == 1 else chat).reload()

        header = Gtk.HeaderBar()
        header.set_show_close_button(True)
        header.props.title = TITLE

        def btn(label, fn):
            b = Gtk.Button(label=label)
            b.connect("clicked", lambda *_: fn())
            header.pack_start(b)
            return b

        btn("刷新", reload_current)
        btn("聊天", lambda: nb.set_current_page(0))
        btn("控制台", switch_console)
        float_btn = btn("浮出", do_float)

        # 页面里的「控制台 / 对话」按钮也走这里
        shell_actions["open-console"] = switch_console
        shell_actions["open-chat"] = lambda: nb.set_current_page(0)

        win.set_titlebar(header)
        win.add(nb)
        win.connect("destroy", Gtk.main_quit)
        win.show_all()
        log("窗口已显示")
        Gtk.main()
        log("窗口关闭")
        return 0
    except Exception:
        log("崩溃:\n" + traceback.format_exc())
        return 1


if __name__ == "__main__":
    if "--check" in sys.argv:
        raise SystemExit(check())
    raise SystemExit(main())
