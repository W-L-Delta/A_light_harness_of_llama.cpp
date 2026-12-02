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


JOB_TIMEOUT = 300          # start-llama.ps1 自身最多等 240s 就绪
MAX_BODY = 1 << 20                 # 普通接口 1 MB
MAX_BODY_SESSIONS = 64 << 20       # 会话接口单独放宽（图片以 data URL 存在消息里）
BIND_HOST = "127.0.0.1"            # main() 里按 --host 覆盖

_TRUE_WORDS = {"true", "1", "yes", "on"}
_FALSE_WORDS = {"false", "0", "no", "off"}


def as_bool(value, default: bool = False) -> bool:
    """显式解析布尔参数：兼容真 bool、数字和 "true"/"false" 之类的字符串。

    以前直接 bool(payload.get(...)) 会把字符串 "false" 当成真值，
    导致 /api/pool、/api/keepalive 这类接口行为相反。
    """
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    if isinstance(value, (int, float)):
        return value != 0
    text = str(value).strip().lower()
    if text in _TRUE_WORDS:
        return True
    if text in _FALSE_WORDS:
        return False
    return default


def is_loopback_host(host: str) -> bool:
    """--host 是否只监听本机回环：localhost / 127.x / ::1。

    空串在 HTTPServer 里等于监听全部网卡，必须算「不是回环」。
    """
    text = str(host or "").strip().lower()
    if text in ("localhost",):
        return True
    if text.startswith("[") and text.endswith("]"):
        text = text[1:-1]
    try:
        return ipaddress.ip_address(text).is_loopback
    except ValueError:
        return False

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


def apply_tool_config(payload: dict) -> dict:
    level = str(payload.get("level") or "off").strip().lower()
    if level not in local_tools.LEVELS:
        raise ValueError("level 只能是 off / read / write / full")
    updates = {"tools": {"level": level}}
    ws = str(payload.get("workspace") or "").strip()
    if ws:
        try:
            target = Path(ws).expanduser()
        except RuntimeError:
            raise ValueError(f"无法展开用户目录：{ws}") from None
        if not target.is_absolute():
            raise ValueError(f"工作区必须是绝对路径：{ws}")
        if not target.is_dir():
            # 工作区本来就是「用来放文件的目录」，不存在就建出来，别为难用户；
            # 但和 fs_mkdir 用同一套安全边界，别让接口变成任意建目录。
            reason = _protected_path_reason(target)
            if reason:
                raise ValueError(reason)
            try:
                target.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise ValueError(f"无法创建工作区目录 {target}：{exc}") from exc
        updates["tools"]["workspace"] = str(target)
    update_conf(updates)
    return tools_state()


def exec_tool(payload: dict) -> dict:
    name = str(payload.get("name") or "")
    args = payload.get("args") or {}
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except Exception:
            raise ValueError("args 不是合法 JSON")
    st = tools_state()
    values = parse_conf()
    local_tools.set_web_config(web_cfg(values))
    level = str(payload.get("level") or st["level"]).strip().lower()
    if level not in local_tools.LEVELS:
        raise ValueError("level 非法")
    role = str(payload.get("role") or "").strip().lower()
    web_ok = None
    if role and role in all_roles(values):
        # 按卡上限：会话里选得再高，也不能越过这张卡自己的上限
        card = card_settings(values, role)
        card_ceiling = card.get("tools_level") or "off"
        web_ok = bool(card.get("web"))
        if local_tools.LEVELS[level] > local_tools.LEVELS.get(card_ceiling, 0):
            raise ValueError(f"「{role}」这张卡的工具上限是 {card_ceiling}，不能按 {level} 执行")
        if name in ("web_search", "web_fetch") and not card.get("web"):
            return {"ok": False, "tool": name, "error": f"「{role}」这张卡没有开联网",
                    "hint": "在这张卡的一键配置里打开联网，或换一张允许联网的卡"}
    if local_tools.LEVELS[level] > local_tools.LEVELS[st["ceiling"]]:
        raise ValueError(f"超出本机允许的上限（{st['ceiling']}）")
    # 会话按自己的工作区文件夹指定沙箱根；没传才用 [tools] workspace 的默认值。
    # 只接受绝对、存在、是目录的路径，避免相对路径在面板进程 cwd 下解析出歧义。
    workspace = st["workspace"]
    ws_param = str(payload.get("workspace") or "").strip()
    if ws_param:
        try:
            p = Path(ws_param).expanduser()
        except RuntimeError:
            return {"ok": False, "tool": name, "error": f"无法展开用户目录：{ws_param}",
                    "hint": "点聊天顶栏的文件夹重新选一个目录"}
        if not p.is_absolute():
            return {"ok": False, "tool": name, "error": "工作区必须是绝对路径",
                    "hint": "点聊天顶栏的文件夹重新选一个目录"}
        try:
            p = p.resolve()
        except OSError as exc:  # noqa: BLE001
            return {"ok": False, "tool": name, "error": f"工作区路径无法解析：{exc}",
                    "hint": "点聊天顶栏的文件夹重新选一个目录"}
        if not p.is_dir():
            return {"ok": False, "tool": name, "error": f"工作区目录不存在：{p}",
                    "hint": "点聊天顶栏的文件夹重新选一个存在的目录"}
        workspace = str(p)
    # shell 是唯一能在本机产生副作用的工具：没有显式 confirm 一律不执行。
    # 「完全权限 + 从不询问」这条最容易打穿的路，前端也会强制确认一次。
    shell_command = ""
    shell_risks: list[str] = []
    if name == "shell":
        shell_command = str(args.get("command") or "") if isinstance(args, dict) else ""
        shell_risks = shellguard.risk_reasons(shell_command)
        if not bool(payload.get("confirm")):
            shellguard.audit({"event": "shell-refused", "reason": "no-confirm",
                              "command": shell_command[:2000], "level": level, "role": role,
                              "workspace": workspace, "risks": shell_risks})
            return {"ok": False, "tool": name, "needs_confirm": True, "risks": shell_risks,
                    "error": "shell 需要用户显式确认后才执行",
                    "hint": "在聊天弹窗里点「允许」；「完全权限 + 从不询问」下也会强制确认一次"}
        # 可选白名单：留空不限制；配了就必须全部命中（逐段检查命令，见 shellguard）
        blocked = shellguard.check_policy(
            shell_command, workspace,
            shellguard.parse_allow(cfg_get(values, "shell", "allow_commands", "")),
            shellguard.parse_allow(cfg_get(values, "shell", "allow_dirs", "")),
        )
        if blocked:
            shellguard.audit({"event": "shell-refused", "reason": blocked["reason"],
                              "command": shell_command[:2000], "level": level, "role": role,
                              "workspace": workspace, "risks": shell_risks})
            return {"ok": False, "tool": name, "error": blocked["error"],
                    "hint": blocked["hint"], "risks": shell_risks}

    result = local_tools.run(name, args, level, workspace, web_ok=web_ok)
    result = local_i18n.localize_tool_result(
        name, result, local_i18n.normalize_lang(payload.get("lang")))
    if name == "shell":
        m = re.search(r"exit=(-?\d+)", str(result.get("output") or ""))
        shellguard.audit({"event": "shell-run", "command": shell_command[:2000],
                          "exit": int(m.group(1)) if m else None,
                          "ok": result.get("ok"), "elapsed": result.get("elapsed"),
                          "level": level, "role": role, "workspace": workspace,
                          "risks": shell_risks})
    log(f"tool {name} level={level} role={role or '-'} ceiling={st['ceiling']} ok={result.get('ok')}")
    return result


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
def trust_suggestion(values: dict, role: str) -> dict:
    info = build_models(values).get(role) or {}
    rel = info.get("file") or ""
    return trust_judge(gguf_meta(info.get("path") or ""), info.get("size") or 0,
                        quant_of(rel), info.get("family") or "", rel)


def trust_from_file(rel: str) -> dict:
    """建卡时还没写配置，直接按文件判。"""
    try:
        path = resolve_path(rel)
        size = path.stat().st_size
    except OSError:
        size = 0
    return trust_judge(gguf_meta(str(resolve_path(rel)) if rel else ""), size,
                        quant_of(rel), family_of(rel), rel)


def set_trust(payload: dict) -> dict:
    values = parse_conf()
    role = str(payload.get("model") or "").strip().lower()
    roles = all_roles(values)
    if role not in roles:
        raise ValueError(f"未知模型：{role}")
    level = str(payload.get("trust") or "").strip().lower()
    if level not in TRUST_LEVELS:
        raise ValueError("信任等级只能是 conservative / standard / lenient / custom")
    section = "gpu" if role == "base" else role
    update = {"trust": level}
    if level == "custom":
        ask = str(payload.get("ask") or "kind").strip().lower()
        if ask not in TRUST_ASK_MODES:
            raise ValueError("询问策略只能是 always / kind / risk / never")
        steps = max(1, min(50, as_int(payload.get("steps"), 8)))
        update["trust_ask"] = ask
        update["trust_steps"] = str(steps)
    backup_conf()
    update_conf({section: update})
    log(f"trust set: {role} -> {level}"
        + (f" ask={update.get('trust_ask')} steps={update.get('trust_steps')}" if level == "custom" else ""))
    return {"ok": True, "role": role, **trust_policy(parse_conf(), role)}


def load_conf_for_state() -> tuple[dict, str]:
    """读取配置，区分「不存在」与「存在但为空/损坏」。

    * 文件不存在：FileNotFoundError（前端显示明确的「找不到配置文件」）；
    * 文件存在但解析不出任何内容（空文件 / 损坏 / 读到一半被清空）：
      返回空配置 + 一句 warning，让 /api/state 照常出页面，而不是 500。
    """
    values = parse_conf()
    if values:
        return values, ""
    if not CONF.exists():
        raise FileNotFoundError(f"找不到配置文件: {CONF}")
    return {}, (f"配置文件为空或无法解析：{CONF}"
                "（当前按默认值显示；写配置前请先检查该文件是否损坏）")


def build_state() -> dict:
    values, warning = load_conf_for_state()
    if warning:
        log(f"WARN {warning}")

    port = server_port(values)
    alive = health(port)
    loaded = loaded_model(port) if alive else None

    pid = 0
    try:
        pid = int(PID_FILE.read_text(encoding="utf-8-sig").strip())
    except (OSError, ValueError):
        pid = 0

    uptime = 0
    try:
        uptime = int(time.time() - PID_FILE.stat().st_mtime)
    except OSError:
        pass

    models_all = build_models(values)
    # 所有槽位都给前端：没有模型文件的槽位由前端显示成「空卡槽」，
    # 这样新用户/没下载模型时页面不会空着，也看得出该往哪配。
    models = models_all
    active = cfg_get(values, "models", "active", "base").lower()
    if models and active not in models:
        active = next(iter(models))

    roles = {m["path"] for m in models_all.values() if m["path"]}
    others = []
    models_dir = ROOT / "models"
    if models_dir.is_dir():
        for item in sorted(models_dir.glob("*.gguf")):
            if str(item) in roles:
                continue
            others.append({"name": item.name, "size": image_size(item)})

    return {
        "root": str(ROOT),
        "conf": str(CONF),
        "warning": warning,
        "chat": chat_cfg(values),
        "web": {**web_cfg(values), "engines": local_tools.engine_status()},

        "server": {
            "host": cfg_get(values, "server", "host", "127.0.0.1"),
            "port": port,
            "base": f"http://127.0.0.1:{port}",
        },
        "running": alive,
        "pid": pid,
        "pid_alive": pid_alive(pid),
        "uptime": uptime,
        "loaded": loaded,
        "gpu": gpu_info(),
        "memory": memory_info(pid),
        "active": active,
        "models": models,
        "pool": {**pool_cfg(values), "instances": pool_instance_info(values)},
        "other_files": others,
        "platform": "win" if IS_WIN else "linux",
        "auth": authguard.state_info(values),
        "modelLook": modellook.state_look(),
        "settings": {
            "threads": as_int(cfg_get(values, "server", "threads", "8"), 8),
            "parallel": as_int(cfg_get(values, "server", "parallel", "1"), 1),
            "flash_attn": cfg_get(values, "gpu", "flash_attn", "on").lower() in ("on", "true", "1", "yes"),
            "vision": cfg_get(values, "vision", "enabled", "false").lower() == "true",
        },
        "job": JOB.snapshot(),
        "last_eval": last_eval(),
        "keepalive": keepalive_state(),
        "cache_types": sorted(CACHE_TYPES),
        "sampling": {k: cfg_get(values, "sampling", k, "") for k in SAMPLING_KEYS},
    }

# --------------------------------------------------------------------------
# 后台任务（启动/重启 llama-server）
# --------------------------------------------------------------------------
class JobRunner:
    def __init__(self):
        self._lock = threading.Lock()
        self._reset()

    def _reset(self):
        self.running = False
        self.kind = None
        self.started = 0.0
        self.finished = 0.0
        self.output: list[str] = []
        self.ok = None
        self.code = None
        self.steps: list[list[str]] = []

    def start(self, kind: str, args: list[str] | None = None,
              steps: list[list[str]] | None = None) -> bool:
        """起一个后台任务。

        ``steps`` 给了就按顺序跑（常驻模式要「停 A 起 A 停 B 起 B」），
        否则按 ``kind`` 走原来的单命令逻辑。
        """
        with self._lock:
            if self.running:
                return False
            self._reset()
            self.running = True
            self.kind = kind
            self.steps = [list(x) for x in (steps or [])]
            self.started = time.time()
        threading.Thread(target=self._run, args=(list(args or []),), daemon=True).start()
        return True

    def _append(self, line: str) -> None:
        with self._lock:
            self.output.append(line)
            if len(self.output) > 400:
                del self.output[:100]

    def _plan(self, args: list[str]) -> list[list[str]]:
        role = ""
        if args:
            # 切换时传进来的是「槽位名」（可能带 - 前缀），不再只认三个固定值
            cand = str(args[0]).strip().lstrip("-").lower()
            if cand in ROLE_ARG_MAP:
                cand = ROLE_ARG_MAP[cand]
            if cand == "base" or cand in ("qwen36", "deepseek") or ROLE_KEY_RE.match(cand):
                role = cand
        if self.kind == "apply":
            self._append(f"[panel] 切换模型 -> {role or '(未指定)'}")
            return [control_cmd("switch", role)]
        if self.kind == "restart":
            return [control_cmd("restart")]
        if self.kind == "stop":
            return [control_cmd("stop")]
        return [control_cmd("start")]

    def _run(self, args: list[str]) -> None:
        code = -1
        try:
            steps = self.steps or self._plan(args)
            code = 0
            for index, command in enumerate(steps):
                if len(steps) > 1:
                    self._append(f"[panel] ({index + 1}/{len(steps)}) 执行: " + " ".join(command))
                else:
                    self._append("[panel] 执行: " + " ".join(command))
                code = self._exec(command)
                if code != 0:
                    if len(steps) > 1:
                        self._append(f"[panel] 第 {index + 1} 步失败（退出码 {code}），后面的步骤跳过")
                    break
        except Exception as exc:  # noqa: BLE001
            self._append(f"[panel] 任务异常：{type(exc).__name__}: {exc}")
            code = -1
        finally:
            with self._lock:
                self.running = False
                self.code = code
                self.ok = code == 0
                self.finished = time.time()

    def _exec(self, command: list[str]) -> int:
        # 输出重定向到文件而不是管道：llama-server 是 Start-Process 拉起的
        # 孙进程，会继承 stdout 句柄，用 PIPE 时父进程退出后 read() 永远等不到
        # EOF（实测任务卡死 3 分钟以上）。文件轮询没有这个继承问题。
        out_file = PANEL_DIR / ".job-output.log"
        try:
            out_file.unlink(missing_ok=True)
        except OSError:
            pass

        try:
            with open(out_file, "wb") as handle:
                proc = subprocess.Popen(
                    command, cwd=str(SCRIPTS),
                    stdout=handle, stderr=subprocess.STDOUT,
                    creationflags=CREATE_NO_WINDOW,
                )
        except Exception as exc:  # noqa: BLE001
            self._append(f"[panel] 启动失败: {exc}")
            return -1

        pos = 0
        buffer = ""
        deadline = time.time() + JOB_TIMEOUT
        code = None

        def drain() -> None:
            nonlocal pos, buffer
            try:
                with open(out_file, "rb") as handle:
                    handle.seek(pos)
                    chunk = handle.read()
                    pos = handle.tell()
            except OSError:
                return
            if not chunk:
                return
            buffer += decode_bytes(chunk)
            parts = buffer.split("\n")
            buffer = parts.pop()
            for line in parts:
                self._append(line.rstrip("\r"))

        while True:
            time.sleep(0.4)
            drain()
            code = proc.poll()
            if code is not None:
                time.sleep(0.2)
                drain()
                if buffer.strip():
                    self._append(buffer.strip())
                    buffer = ""
                break
            if time.time() > deadline:
                proc.kill()
                code = -1
                self._append("[panel] 超时，已终止启动进程")
                break

        try:
            out_file.unlink(missing_ok=True)
        except OSError:
            pass
        return code

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "running": self.running,
                "kind": self.kind,
                "started": self.started,
                "finished": self.finished,
                "ok": self.ok,
                "code": self.code,
                "elapsed": round((time.time() if self.running else self.finished) - self.started, 1)
                if self.started else 0,
                "output": self.output[-40:],
            }

JOB = JobRunner()

# --------------------------------------------------------------------------
# HTTP 服务
# --------------------------------------------------------------------------
PANEL_PORT = 8090
SERVER: ThreadingHTTPServer | None = None

class Handler(BaseHTTPRequestHandler):
    server_version = "llama-panel/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # 安静一点
        return

    # ---- 输出 ----
    def _send(self, status: int, body: bytes, content_type: str,
              extra: list[tuple[str, str]] | None = None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for name, value in (extra or []):
            self.send_header(name, value)
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _lang(self) -> str:
        return local_i18n.normalize_lang(
            self.headers.get("X-Llama-Lang") or self.headers.get("Accept-Language"))

    def _localize_payload(self, value, depth: int = 0):
        """只翻译错误/提示类字段，避免碰用户内容和日志正文。"""
        if self._lang() != "en" or depth > 6:
            return value
        if isinstance(value, dict):
            out = {}
            for k, v in value.items():
                if k in ("error", "hint") and isinstance(v, str):
                    out[k] = local_i18n.translate(v, "en")
                else:
                    out[k] = self._localize_payload(v, depth + 1)
            return out
        if isinstance(value, list):
            return [self._localize_payload(v, depth + 1) for v in value]
        return value

    def _json(self, payload, status: int = 200):
        if hasattr(self, "_localize_payload"):
            payload = self._localize_payload(payload)
        try:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        except UnicodeEncodeError:
            # POSIX 非 UTF-8 文件名会以孤立代理项出现在字符串里；
            # 先替换成可编码文本，保证接口不 500/400（可逆性由反斜杠转义保留）。
            body = json.dumps(_sanitize_json(payload), ensure_ascii=False).encode("utf-8")
        self._send(status, body, "application/json; charset=utf-8")

    def _asset(self, path: str):
        """静态资源：/assets/* 来自 web/assets，/ui-assets/* 来自 panel/assets。"""
        if path.startswith("/assets/"):
            base = (ROOT / "web" / "assets").resolve()
            rel = path[len("/assets/"):]
        else:
            base = (PANEL_DIR / "assets").resolve()
            rel = path[len("/ui-assets/"):]
        target = (base / urllib.parse.unquote(rel)).resolve()
        try:
            target.relative_to(base)
        except ValueError:
            return self._error("forbidden", 403)
        if not target.is_file():
            return self._error("not found", 404)
        ctype = {
            ".css": "text/css; charset=utf-8",
            ".js": "application/javascript; charset=utf-8",
            ".png": "image/png",
            ".svg": "image/svg+xml",
            ".woff2": "font/woff2",
        }.get(target.suffix.lower(), "application/octet-stream")
        return self._send(200, target.read_bytes(), ctype)

    def _error(self, message: str, status: int = 400):
        self._json({"error": message}, status)

    # ---- 路由 ----
    def _guard(self) -> bool:
        """所有请求的统一入口校验：Host 必须是本机回环，Origin 必须同源。

        只接受回环 Host（127.0.0.1 / localhost / ::1，以及 --host 指定回环 IP 时
        的同一个 IP）。防 DNS 重绑定：恶意站点把自己的域名解析到 127.0.0.1 时，
        浏览器发出的 Host / Origin 仍是 evil.com:8090，这里直接拒绝。

        不支持 LAN 访问：--host 给非回环地址会在启动时被拒绝（见 main），
        否则浏览器 Host 白名单就得放开到网卡 IP，DNS rebinding 防护会失效。
        远程访问请用 SSH 端口转发：
            ssh -L 8090:127.0.0.1:8090 用户名@这台机器
        """
        port = PANEL_PORT
        bind = str(BIND_HOST or "").strip().lower()
        extra_hosts: list[str] = []
        if bind and bind not in ("127.0.0.1", "localhost", "::1") and is_loopback_host(bind):
            extra_hosts.append(f"[{bind}]" if ":" in bind else bind)
        allowed_hosts = {
            f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}",
            "127.0.0.1", "localhost", "[::1]",
        }
        for extra in extra_hosts:
            allowed_hosts.add(f"{extra}:{port}")
            allowed_hosts.add(extra)
        host = (self.headers.get("Host") or "").strip().lower()
        if host and host not in allowed_hosts:
            self._error("host not allowed", 403)
            return False
        origin = (self.headers.get("Origin") or "").strip().lower()
        allowed_origins = {f"http://127.0.0.1:{port}", f"http://localhost:{port}",
                           f"http://[::1]:{port}"}
        for extra in extra_hosts:
            allowed_origins.add(f"http://{extra}:{port}")
        if origin and origin not in allowed_origins:
            self._error("origin not allowed", 403)
            return False
        # 可选鉴权：没配 [panel] token 时下面这段等于不存在（默认行为不变）。
        # 防的是「同一台机器上的其它用户/进程」，不是公网访问。
        token = authguard.panel_token()
        if token:
            parsed = urllib.parse.urlparse(self.path)
            try:
                allowed = authguard.check(token, self.headers,
                                          urllib.parse.parse_qs(parsed.query))
            except Exception:  # noqa: BLE001  鉴权自身出错时：既不放行，也不能把连接掐断
                allowed = False
            if not allowed:
                if parsed.path.startswith("/api/"):
                    self._error("需要访问口令（[panel] token）", 401)
                else:
                    self._send(401, authguard.login_html().encode("utf-8"),
                               "text/html; charset=utf-8")
                return False
        return True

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

    # ---- 业务 ----
    def _apply(self, payload: dict):
        if JOB.snapshot()["running"]:
            return self._error("已有操作在进行中，请稍候", 409)

        values = parse_conf()
        role = str(payload.get("model") or cfg_get(values, "models", "active", "base")).lower()
        if role not in all_roles(values):
            return self._error(f"未知模型: {role}")

        section = "gpu" if role == "base" else role
        ngl = as_int(payload.get("ngl"), -1)
        ctx = as_int(payload.get("ctx"), -1)
        threads = as_int(payload.get("threads"), -1)
        parallel = as_int(payload.get("parallel"), -1)
        ctk = str(payload.get("ctk") or "").lower()
        ctv = str(payload.get("ctv") or "").lower()
        fa = as_bool(payload.get("flash_attn"))
        vision = as_bool(payload.get("vision"))   # 家族过滤在下面统一处理

        if not 0 <= ngl <= 256:
            return self._error("-ngl 需在 0..256 之间")
        if not 512 <= ctx <= 1048576:
            return self._error("上下文需在 512..1048576 之间")
        if not 1 <= threads <= 64:
            return self._error("线程数需在 1..64 之间")
        if not 1 <= parallel <= 16:
            return self._error("并发槽需在 1..16 之间")
        if ctk not in CACHE_TYPES or ctv not in CACHE_TYPES:
            return self._error("KV cache 类型不支持")

        updates = {
            section: {
                "n_gpu_layers": str(ngl),
                "ctx_size": str(ctx),
                "cache_type_k": ctk,
                "cache_type_v": ctv,
                "flash_attn": "on" if fa else "off",
                # 并发槽和视觉改成按卡写（启动器按卡读、回落全局）
                "parallel": str(parallel),
                "vision": "true" if vision else "false",
            },
            "server": {"threads": str(threads)},
        }
        # 记住这个模型对视觉投影的意愿（换模型再切回来时恢复）
        try:
            save_vision(role, vision)
        except ValueError:
            pass
        _ri = all_roles(values).get(role) or {}
        _info = build_models(values).get(role) or {}
        if not _info.get("vision_ok"):
            # 投影缺失或与模型名不匹配时不能开视觉，否则 llama-server 起不来
            updates[section]["vision"] = "false"
            log(f"vision disabled for {role}: {_info.get('vision_reason') or '不可用'}")

        sampling = {}
        for key in SAMPLING_KEYS:
            raw = payload.get(key)
            if raw in (None, ""):
                continue
            text = str(raw).strip()
            try:
                float(text)
            except ValueError:
                return self._error(f"采样参数 {key} 不是数字：{text}")
            sampling[key] = text
        if "temp" in sampling and not 0.0 <= float(sampling["temp"]) <= 2.0:
            return self._error("temperature 需在 0..2 之间")
        if "top_p" in sampling and not 0.0 <= float(sampling["top_p"]) <= 1.0:
            return self._error("top_p 需在 0..1 之间")
        if "top_k" in sampling and not 0 <= int(float(sampling["top_k"])) <= 256:
            return self._error("top_k 需在 0..256 之间")
        if "repeat_last_n" in sampling and not 0 <= int(float(sampling["repeat_last_n"])) <= 8192:
            return self._error("repeat_last_n 需在 0..8192 之间")
        if sampling:
            # 写进该模型自己的段，互不影响
            updates.setdefault(section, {}).update(sampling)

        max_tokens = as_int(payload.get("max_tokens"), -1)
        if max_tokens >= 0:
            if not 16 <= max_tokens <= 32768:
                return self._error("max_tokens 需在 16..32768 之间")
            updates.setdefault(section, {})["max_tokens"] = str(max_tokens)

        # threads 是 [server] 里的全局项；并发/视觉已经按卡写，不再算全局变更
        old_threads = as_int(cfg_get(values, "server", "threads", "0"), 0)
        global_changed = (old_threads != threads)

        backup_conf()
        try:
            update_conf(updates)
        except ValueError as exc:
            return self._error(str(exc), 400)

        pool = pool_cfg(parse_conf())
        if pool["enabled"]:
            return self._apply_pool(role, updates, pool, global_changed)

        if not JOB.start("apply", [_ri.get("switch") or role]):
            return self._error("启动任务失败", 409)
        return self._json({"ok": True, "written": updates, "job": JOB.snapshot()}, 202)

    def _apply_pool(self, role: str, updates: dict, pool: dict, global_changed: bool):
        """常驻模式下的「应用并重启」：只动实例，绝不碰 8080。

        8080 在常驻模式下本来就是停的，以前这里会拉起单实例去抢显存；
        而且对运行中的实例写配置也不生效（实例只在启动时读配置）。
        """
        values = parse_conf()
        ports = pool_port_map(values)
        models = build_models(values)
        labels = {r: (models.get(r) or {}).get("label") or r for r in pool["models"]}
        running = [r for r in pool["models"] if ports.get(r) and health(ports[r])]
        steps: list[list[str]] = []
        targets: list[str] = []
        if global_changed and running:
            # 全局项变了：所有运行中的实例都得重启，只重启一个会留下参数不一致
            for r in running:
                steps.append(pool_instance_cmd(r, "stop"))
                steps.append(pool_instance_cmd(r, "start"))
                targets.append(f"{labels.get(r, r)}:{ports[r]}")
            message = ("配置已写入。threads 是全局项，正在重启全部 "
                       + str(len(targets)) + " 个运行中的实例：" + "、".join(targets))
        elif role in ports and role in running:
            steps = [pool_instance_cmd(role, "stop"), pool_instance_cmd(role, "start")]
            targets = [f"{labels.get(role, role)}:{ports[role]}"]
            message = ("配置已写入，正在重启 " + targets[0] + "；8080 单实例不受影响。")
        elif role in ports:
            steps = [pool_instance_cmd(role, "start")]
            targets = [f"{labels.get(role, role)}:{ports[role]}"]
            message = ("配置已写入，正在启动 " + targets[0] + "；8080 单实例不受影响。")
        else:
            message = ("配置已写入（" + labels.get(role, role) + "）。该模型不在常驻集合里，"
                       "启动实例后生效；8080 单实例不受影响。")
        if not steps:
            return self._json({"ok": True, "written": updates, "pool": True,
                               "restarted": [], "message": message})
        if not JOB.start("pool-apply", steps=steps):
            return self._error("启动任务失败（已有操作在进行中）", 409)
        return self._json({"ok": True, "written": updates, "pool": True,
                           "restarted": targets, "message": message,
                           "job": JOB.snapshot()}, 202)

    def _keepalive(self, payload: dict):
        if "enabled" not in payload:
            return self._error("缺少 enabled 参数")
        result = set_keepalive(as_bool(payload.get("enabled")))
        return self._json(result)

    def _test(self, payload: dict):
        values = parse_conf()
        port = server_port(values)
        if not health(port):
            return self._error("llama-server 未运行", 409)
        loaded = loaded_model(port)
        if not loaded or not loaded.get("id"):
            return self._error("拿不到已加载模型", 409)

        prompt = str(payload.get("prompt") or "用一句话介绍你自己。")[:2000]
        max_tokens = max(8, min(512, as_int(payload.get("max_tokens"), 64)))
        started = time.time()
        try:
            result = http_json(
                f"http://127.0.0.1:{port}/v1/chat/completions",
                timeout=300,
                payload={
                    "model": loaded["id"],
                    "messages": [{"role": "user", "content": prompt}],
                    "max_tokens": max_tokens,
                    "temperature": 0.2,
                    "stream": False,
                },
            )
        except Exception as exc:  # noqa: BLE001
            return self._error(f"请求失败: {exc}", 502)

        elapsed = time.time() - started
        usage = result.get("usage") or {}
        timings = result.get("timings") or {}
        completion = usage.get("completion_tokens") or 0
        content = ""
        try:
            message = result["choices"][0]["message"]
            content = message.get("content") or ""
            if not content.strip():
                # R1 这类推理模型在 max_tokens 较小时，正文可能为空，
                # 内容全在 reasoning_content（思考过程）里。
                reasoning = message.get("reasoning_content") or message.get("reasoning") or ""
                if reasoning.strip():
                    content = "（思考过程）" + reasoning.strip()
        except (KeyError, IndexError, TypeError):
            pass
        tps_val = round(timings.get("predicted_per_second")
                        or (completion / elapsed if elapsed else 0), 1)
        # 记下这张卡的实测速度，一键推荐里优先用它（比按带宽估的准）
        bench_role = str(payload.get("role") or "").strip().lower()
        if not bench_role:
            for r, m in (build_models(values) or {}).items():
                if m.get("alias") == loaded.get("id"):
                    bench_role = r
                    break
        if not bench_role:
            bench_role = cfg_get(values, "models", "active", "base")
        try:
            save_bench(bench_role, {"tps": tps_val,
                                    "ctx": int(loaded.get("n_ctx") or 0),
                                    "ts": int(time.time())})
        except Exception:  # noqa: BLE001
            pass
        return self._json({
            "ok": True,
            "model": loaded["id"],
            "elapsed_ms": round(elapsed * 1000),
            "completion_tokens": completion,
            "prompt_tokens": usage.get("prompt_tokens"),
            "tps": tps_val,
            "prompt_tps": round(timings.get("prompt_per_second") or 0, 1) or None,
            "text": content[:400],
        })

EXIT_FLAG = DATA_DIR / "exit-keepalive.json"


def mark_exit_keepalive(was_on: bool) -> None:
    """窗口关闭时若把保活关掉了，记一条标记，下次启动按原状恢复。"""
    try:
        EXIT_FLAG.write_text(json.dumps({"keepalive_was_on": bool(was_on)}), encoding="utf-8")
    except OSError:
        pass


def take_exit_keepalive() -> bool:
    """取走标记（只生效一次）。"""
    try:
        data = json.loads(EXIT_FLAG.read_text(encoding="utf-8"))
        EXIT_FLAG.unlink()
        return bool(data.get("keepalive_was_on"))
    except (OSError, ValueError):
        return False


def _restore_keepalive_async() -> None:
    """上次是「关闭窗口时连服务一起停」的，启动后把保活恢复回去。"""

    def work() -> None:
        try:
            if take_exit_keepalive():
                set_keepalive(True)
                log("保活任务已按上次退出前的状态恢复")
        except Exception:  # noqa: BLE001
            pass

    threading.Thread(target=work, daemon=True).start()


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
    _restore_keepalive_async()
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
