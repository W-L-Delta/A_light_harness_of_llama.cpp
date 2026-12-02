#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""llama.cpp 控制台 —— 本地 Web 面板（仅用 Python 标准库）。

功能:
  * 查看 llama-server 运行状态 / 已加载模型 / 显存占用
  * 在 4 个本地模型之间切换（写入 [models] active 后重启）
  * 调节 -ngl / -c / 线程 / 并发 / KV cache 类型 / flash-attn / mmproj
  * 一键重启、停止、跑一次对话测速（tok/s），日志实时查看

用法:
    python app.py                # http://127.0.0.1:8090
    python app.py --port 8095

环境变量:
    LLAMA_CPP_ROOT    默认取 panel/app.py 的上两级目录（安装根目录）
    LLAMA_PANEL_CONF  覆盖 ini 路径（测试用）
"""

from __future__ import annotations

import argparse
import ctypes
import base64
import ipaddress
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import tools as local_tools
import i18n as local_i18n
from config import (ROOT, CONF, PANEL_DIR, BACKUP_DIR, parse_conf, cfg_get,
                    backup_conf, update_conf, resolve_path)
from core.gguf import gguf_meta
from core import authguard, modellook, shellguard
from core.paths import inside
from core.panelpaths import (SCRIPTS, LOGS, PID_FILE, IS_WIN, LAUNCHER, UI_FILE,
                             CREATE_NO_WINDOW, DATA_DIR, SESS_FILE, BENCH_FILE, FS_LIMIT,
                             APP_EXE, SKIN_DIR, VENDOR_DIR, VENDOR_MIME, SKIN_MIME,
                             LOG_FILE, log, fatal)
from core.tuning import (hardware_snapshot, PURPOSE_PROFILES, PURPOSE_ORDER,
                          load_bench, save_bench, _extra_without_nmoe, tuning_reference,
                          recommend_card, apply_recommend)
from core.panelhwinfo import (decode_bytes, VRAM_CACHE, estimate_vram_mb, estimate_ram_mb,
                              load_vram_cache, vram_cache_measured, save_vram_cache,
                              gpu_process_mem, memory_info, gpu_info, GPU_TTL)
from core.panelproc import (CACHE_TYPES, panel_running, open_browser, http_json, pid_alive,
                            ROLE_ARG_MAP, conf_set_active, systemd_scope,
                            POOL_PORT_BASE, POOL_PORT_MAX, pool_cfg, pool_port_map,
                            plan_pool_ports, pool_ports_text, port_in_use, port_owner_hint,
                            pool_instance_info, stop_instance_cmd, stop_pool_instance,
                            pool_running, pool_instance_cmd, control_cmd,
                            ensure_ps1_bom, launcher_cmd, tail_text,
                            server_port, health, loaded_model,
                            keepalive_state, keepalive_state_linux, set_keepalive,
                            last_eval, _keepalive_refresh_async)
from core.panelsess import (SESS_BACKUP_DIR, BACKUP_KEEP, load_sessions, backup_sessions,
                            save_sessions, web_cfg, chat_cfg, tools_state)
from core.panelfs import (ATTACH_MAX, CAPTURE_MIME, _json_safe_text, _sanitize_json,
                          fs_attach, fs_list, fs_mkdir, fs_move, move_roots,
                          _protected_path_reason, _is_dir_link, _WIN_ABS_PATH_RE,
                          _WIN_SYSTEM_ENV_NAMES, _WIN_SYSTEM_DIR_NAMES, _POSIX_SYSTEM_DIRS)
from core.recommend import (
    compute_buffer_mb, estimate_tps, gpu_share, kv_cache_mb, need_mb as gpu_need_mb,
    params_b as estimate_params_b, pick_offload, quality_tier, quant_bpp,
)
from core.workspace import normalize_workspace
from trust import (TRUST_LEVELS, TRUST_ASK_MODES, TRUST_PRESETS, TRUST_LABELS,
                   TRUST_ASK_LABELS, trust_policy, trust_judge)
from models import (SAMPLING_KEYS, TOOL_LEVELS, ROLES, ROLE_FILE_KEY, ROLE_ALIAS_KEY,
                    ROLE_KEY_RE, RESERVED_SECTIONS, QUANT_RE, _norm_name, family_of,
                    base_family_of, strip_quant, model_base_name, mmproj_matches, conf_delete,
                    all_roles, as_int, image_size, quant_of, scan_models, build_models,
                    load_prompts, load_names, load_vision, save_vision, save_name, save_prompt, save_avatar,
                    drop_role_data, card_settings, PROMPTS_FILE, NAMES_FILE, VISION_FILE)

from core.helpers import as_bool, is_loopback_host
from core.jobrunner import JOB
from core.keepalive import (EXIT_FLAG, mark_exit_keepalive,
                            restore_keepalive_async, take_exit_keepalive)
from ctl import (apply_tool_config, build_state, exec_tool,
                  load_conf_for_state, set_trust, trust_from_file, trust_suggestion)
from httpbase import PanelHTTPBase
from ops import OpsMixin

MAX_BODY = 1 << 20
MAX_BODY_SESSIONS = 64 << 20       # 会话接口单独放宽（图片以 data URL 存在消息里）
PANEL_PORT = 8090
SERVER: ThreadingHTTPServer | None = None


def vendor_file(rel: str) -> Path:
    """静态第三方资源（KaTeX 等）只允许落在 web/vendor 下。"""
    base = VENDOR_DIR.resolve()
    target = (base / rel.replace("/", os.sep)).resolve()
    try:
        target.relative_to(base)
    except ValueError:
        raise PermissionError("静态资源路径越界") from None
    return target


def skin_file(rel: str) -> Path:
    """皮肤资源只允许落在 web/skins 下。"""
    base = SKIN_DIR.resolve()
    target = (base / rel.replace("/", os.sep)).resolve()
    try:
        target.relative_to(base)
    except ValueError:
        raise PermissionError("皮肤路径越界") from None
    return target


# 模型外观（主题色 / 聊天背景）—— 路由通过 A.xxx 调用，所以在这里挂成模块级别名
shellguard_tail = shellguard.tail
model_look = modellook.state_look
model_background = modellook.background_bytes
model_public_entry = modellook.public_entry
save_model_theme = modellook.save_color
save_model_background = modellook.save_background
clear_model_background = modellook.clear_background


# --------------------------------------------------------------------------
# 一键推荐：按卡设置 + 硬件预算（GGUF 解析见 core/gguf.py）
# --------------------------------------------------------------------------


# --------------------------------------------------------------------------
# 模型信任等级：问不问 / 问多细 / 能连用几步（和工具权限是两回事）
# --------------------------------------------------------------------------
# --------------------------------------------------------------------------
# HTTP 服务
# --------------------------------------------------------------------------
class Handler(OpsMixin, PanelHTTPBase):
    def do_GET(self):
        if not self._guard():
            return
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        query = urllib.parse.parse_qs(parsed.query)

        # 浏览器一次性引导：/?token=xxx 校验通过后种 cookie，之后口令不再出现在 URL 里
        extra: list[tuple[str, str]] = []
        token = authguard.panel_token()
        if token and query.get("token") and authguard.check(token, {}, query):
            extra.append(("Set-Cookie", authguard.cookie_header(token)))

        if path in ("/", "/index.html"):
            try:
                body = UI_FILE.read_bytes()
            except OSError:
                return self._error("ui.html 缺失", 500)
            return self._send(200, body, "text/html; charset=utf-8", extra)
        if path in ("/chat", "/chat.html"):
            try:
                body = (ROOT / "web" / "chat.html").read_bytes()
            except OSError:
                return self._error("web\\chat.html 缺失", 500)
            return self._send(200, body, "text/html; charset=utf-8")
        if path == "/favicon.ico":
            return self._send(204, b"", "image/x-icon")
        if path.startswith("/assets/") or path.startswith("/ui-assets/"):
            return self._asset(path)

        try:
            import api
            fn = api.GET_ROUTES.get(path)
            if fn:
                return fn(self, path, query, sys.modules[__name__])
            for prefix, fn in api.GET_PREFIXES:
                if path.startswith(prefix):
                    return fn(self, path, query, sys.modules[__name__])
            return self._error("not found", 404)
        except FileNotFoundError as exc:
            return self._error(str(exc), 500)
        except Exception as exc:  # noqa: BLE001
            return self._error(f"{type(exc).__name__}: {exc}", 500)

    def do_POST(self):
        if not self._guard():
            return
        path = urllib.parse.urlparse(self.path).path

        try:
            raw_len = (self.headers.get("Content-Length") or "0").strip()
            length = int(raw_len)
        except (TypeError, ValueError):
            # 非法长度：body 边界不可信，直接 400 并关连接（不能留着让下个请求错位）
            self.close_connection = True
            return self._error("invalid Content-Length", 400)
        if length < 0:
            # 负数会让 rfile.read(-1) 一直等 EOF，把 handler 线程挂住
            self.close_connection = True
            return self._error("invalid Content-Length", 400)
        try:
            limit = MAX_BODY_SESSIONS if path == "/api/sessions" else MAX_BODY
            if length > limit:
                # 必须把 body 读完，否则同一条 keep-alive 连接上的后续请求会错位
                remaining = length
                while remaining > 0:
                    chunk = self.rfile.read(min(65536, remaining))
                    if not chunk:
                        break
                    remaining -= len(chunk)
                self.close_connection = True
                return self._error(f"body too large（上限 {limit // 1024} KB）", 413)
            payload = json.loads(self.rfile.read(length) or b"{}") if length else {}
        except Exception:  # noqa: BLE001
            return self._error("invalid json", 400)
        # 所有路由都按 dict 取字段（payload.get），统一在这里挡住 []/字符串/null，
        # 否则各路由会 AttributeError 500。
        if not isinstance(payload, dict):
            return self._error("JSON body must be object", 400)

        try:
            import api
            fn = api.POST_ROUTES.get(path)
            if fn:
                return fn(self, path, payload, sys.modules[__name__])
            return self._error("not found", 404)
        except Exception as exc:  # noqa: BLE001
            return self._error(f"{type(exc).__name__}: {exc}", 500)


def shutdown():
    global SERVER
    if SERVER:
        SERVER.shutdown()

def main():
    global PANEL_PORT, SERVER
    parser = argparse.ArgumentParser(description="llama.cpp 控制台")
    parser.add_argument("--port", type=int, default=int(os.environ.get("LLAMA_PANEL_PORT", "8090")))
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--open", action="store_true", help="启动后自动打开浏览器；已在运行则只打开浏览器")
    args = parser.parse_args()

    # 安全：只监听本机回环。面板没有鉴权，暴露到 LAN 等于把 shell/文件工具送人，
    # 而且 _guard 的 Host 白名单要靠「浏览器只能从回环地址访问」才成立
    # （否则把网卡 IP 加进白名单，DNS rebinding 防护就失效了）。
    host_arg = str(args.host or "").strip()
    if not is_loopback_host(host_arg):
        message = (
            "安全限制：面板只允许监听本机回环地址（127.0.0.1 / ::1 / localhost），"
            f"拒绝 --host {host_arg or '(空)'}。\n"
            "原因：面板只靠回环 + Host/Origin 校验；把网卡 IP 放开会引入 DNS rebinding 风险。\n"
            "需要从别的机器访问请用 SSH 端口转发（也可以用 [panel] token 加一道口令，\n"
            "但那只是防同机/同网的随手调用，不是公网认证方案）：\n"
            f"  ssh -L {args.port}:127.0.0.1:{args.port} 用户名@这台机器"
        )
        log("错误: " + message.replace("\n", " | "))
        try:
            print(message, file=sys.stderr, flush=True)
        except Exception:  # noqa: BLE001
            pass
        return 2

    global BIND_HOST, PANEL_PORT
    PANEL_PORT = args.port
    BIND_HOST = args.host
    Handler.panel_port = args.port
    Handler.bind_host = args.host
    url = f"http://{args.host}:{PANEL_PORT}"

    if not CONF.exists():
        return fatal(f"找不到配置文件：\n{CONF}")
    if not LAUNCHER.exists():
        log(f"警告: 找不到 {LAUNCHER}，启动/重启会失败")

    # 单实例：已经有一个面板在跑，就只把浏览器叫出来。
    if panel_running(args.host, PANEL_PORT):
        log(f"面板已在运行: {url}")
        if args.open:
            open_browser(url)
        return 0

    try:
        httpd = ThreadingHTTPServer((args.host, PANEL_PORT), Handler)
    except OSError as exc:
        return fatal(
            f"端口 {PANEL_PORT} 无法监听：{exc}\n"
            f"可能被其他程序占用；可用 --port 换一个端口。"
        )

    httpd.daemon_threads = True
    SERVER = httpd
    # 后台先查一次保活状态：PowerShell 要 2s，别让第一个 /api/state 干等
    _keepalive_refresh_async()
    restore_keepalive_async()
    log(f"配置: {CONF}")
    log(f"服务: {url}")
    if authguard.panel_token():
        log("鉴权: 已启用 [panel] token（浏览器首次用 /?token=... 进入）")
    else:
        _auth_warn = authguard.warning()
        if _auth_warn:
            log("提示: " + _auth_warn)
    log("Ctrl+C 停止")
    if args.open:
        threading.Timer(0.6, lambda: open_browser(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0

if __name__ == "__main__":
    sys.exit(main())
