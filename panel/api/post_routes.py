"""HTTP 路由（由 app.py 的 do_GET/do_POST 自动切分）。"""
from __future__ import annotations

def post_0_open_app(h, path, payload, A):
    if not A.IS_WIN:
        url = f"http://127.0.0.1:{A.PANEL_PORT}/chat"
        try:
            A.subprocess.Popen(["xdg-open", url], close_fds=True)
        except Exception as exc:  # noqa: BLE001
            return h._error(f"打开浏览器失败：{exc}", 500)
        return h._json({"ok": True, "started": True, "file": url})
    exe = str(A.APP_EXE)
    if not A.APP_EXE.exists():
        return h._error("找不到 chat-app\\llama-chat.exe", 500)
    try:
        out = A.subprocess.run(["tasklist", "/FI", "IMAGENAME eq llama-chat.exe", "/NH"],
                             capture_output=True, timeout=8, creationflags=A.CREATE_NO_WINDOW)
        running = b"llama-chat.exe" in (out.stdout or b"")
    except Exception:
        running = False
    if not running:
        A.subprocess.Popen([exe], cwd=str(A.APP_EXE.parent), close_fds=True)
    return h._json({"ok": True, "started": not running, "file": exe})

def post_1_sessions(h, path, payload, A):
    if not isinstance(payload, dict) or not isinstance(payload.get("workspaces"), list):
        return h._error("会话数据格式不对：需要 {workspaces: [...]}", 400)
    size = A.save_sessions(payload)
    return h._json({"ok": True, "bytes": size, "file": str(A.SESS_FILE)})

def post_2_reveal(h, path, payload, A):
    raw = str(payload.get("path") or "").strip()
    if not raw:
        return h._error("缺少 path", 400)
    target = A.Path(raw)
    if not target.is_file():
        return h._error("文件不存在：" + raw, 404)
    st = A.tools_state()
    try:
        target.resolve().relative_to(A.Path(st["workspace"]).resolve())
    except Exception:  # noqa: BLE001
        return h._error("只允许打开工作区内的文件", 403)
    try:
        if A.IS_WIN:
            A.subprocess.Popen(["explorer.exe", "/select," + str(target)], close_fds=True)
        else:
            A.subprocess.Popen(["xdg-open", str(target.parent)], close_fds=True)
    except Exception as exc:  # noqa: BLE001
        return h._error(f"打开文件管理器失败：{exc}", 500)
    A.log(f"reveal {target}")
    return h._json({"ok": True, "path": str(target)})

def post_3_models_scan(h, path, payload, A):
    return h._json(A.scan_models(A.parse_conf()))

def post_4_models_remove(h, path, payload, A):
    key = str(payload.get("key") or "").strip().lower()
    values = A.parse_conf()
    roles = A.all_roles(values)
    if key not in roles:
        return h._error(f"没有这个槽位：{key}", 400)
    if roles[key].get("builtin"):
        return h._error("内置槽位不能删除（可以把模型文件换掉）", 400)
    if key in A.RESERVED_SECTIONS:
        return h._error("保留段名不能删除", 400)
    # 先算 [pool] 里对这个槽位的引用，删卡时一起清掉，避免留下指向不存在模型的脏项
    pool = A.pool_cfg(values)
    pool_updates = {}
    if key in pool["models"]:
        remaining = [r for r in pool["models"] if r != key]
        pool_updates["models"] = ",".join(remaining)
    if key in pool["ports"]:
        ports = {r: p for r, p in pool["ports"].items() if r != key}
        pool_updates["ports"] = A.pool_ports_text(ports)
    try:
        A.conf_delete({"model": [key], "server": ["alias_" + key]}, [key])
    except Exception as exc:  # noqa: BLE001
        return h._error(f"删除失败：{exc}", 500)
    if pool_updates:
        try:
            A.update_conf({"pool": pool_updates})
        except ValueError as exc:
            A.log(f"model card removed but pool cleanup failed: {exc}")
    # 名字/提示词/视觉开关/头像四类 sidecar 一起清；内置卡已在上面拦住
    try:
        cleaned = A.drop_role_data(key)
    except Exception as exc:  # noqa: BLE001
        A.log(f"model card removed but sidecar cleanup failed: {exc}")
        cleaned = {}
    if A.cfg_get(A.parse_conf(), "models", "active", "base").lower() == key:
        A.conf_set_active("base")
    A.log(f"model card removed: {key}")
    return h._json({"ok": True, "removed": key, "cleaned": cleaned,
                       "roles": list(A.all_roles(A.parse_conf()).keys())})

def post_5_pool(h, path, payload, A):
    values = A.parse_conf()
    old = A.pool_cfg(values)
    old_map = A.pool_port_map(values)      # 旧集合的端口：删角色时要按它停实例
    models = list(old["models"])
    port_base = old["port_base"]
    reassign = False
    updates = {"pool": {}}
    changed = False
    if "enabled" in payload:
        updates["pool"]["enabled"] = "true" if A.as_bool(payload.get("enabled")) else "false"
        changed = True
    if "models" in payload and isinstance(payload.get("models"), list):
        known = A.all_roles(values)
        clean = []
        for item in payload["models"]:
            role = str(item).strip().lower()
            if role in known and role not in clean:
                clean.append(role)
        models = clean
        changed = True
    if "port_base" in payload:
        port_base = max(1024, min(A.as_int(payload.get("port_base"), A.POOL_PORT_BASE), 65000))
        reassign = port_base != old["port_base"]
        changed = True
    if not changed:
        return h._error("缺少参数", 400)
    running = [role for role in old["models"]
               if old_map.get(role) and A.health(old_map[role])]
    if reassign and running:
        return h._error(
            "还有 " + str(len(running)) + " 个常驻实例在跑（" + "、".join(running) +
            "），改端口起点前先「停止全部实例」，否则旧端口上的实例会变成孤儿。", 409)
    new_map = A.plan_pool_ports(values, models, port_base, reassign=reassign)
    # 从集合里删掉的角色：先按旧端口停掉实例，再删端口映射
    for role in [r for r in old["models"] if r not in models]:
        port = old_map.get(role)
        if port and A.health(port):
            A.stop_pool_instance(port)
            A.log(f"pool role removed: {role} stopped on :{port}")
    if models != old["models"]:
        updates["pool"]["models"] = ",".join(models)
    if reassign:
        updates["pool"]["port_base"] = str(port_base)
    # 端口映射固定落盘：增删集合都不再让老角色换端口
    updates["pool"]["ports"] = A.pool_ports_text(new_map)
    was_enabled = old["enabled"]
    A.backup_conf()
    try:
        A.update_conf(updates)
    except ValueError as exc:
        return h._error(str(exc), 400)
    now = A.pool_cfg(A.parse_conf())
    notice = ""
    # 开关切换时腾显存：开 → 停单实例；关 → 停所有实例，再把单实例拉回来
    if now["enabled"] and not was_enabled:
        try:
            A.subprocess.run(A.control_cmd("stop"), cwd=str(A.SCRIPTS),
                           capture_output=True, timeout=120,
                           creationflags=A.CREATE_NO_WINDOW)
            A.log("pool enabled: single instance stopped")
        except Exception as exc:  # noqa: BLE001
            A.log(f"pool enable: stop main failed: {exc}")
        notice = "已开启多模型常驻，8080 单实例已停止；勾选要常驻的模型逐个启动。"
    if was_enabled and not now["enabled"]:
        for port in A.pool_port_map(A.parse_conf()).values():
            A.stop_pool_instance(port)
        A.log("pool disabled: instances stopped")
        # 回到单实例模式：把 8080 拉起来，否则「关掉常驻」等于什么都不跑
        if A.JOB.start("pool-off", steps=[A.control_cmd("start")]):
            notice = "已关闭多模型常驻，实例已停止，正在恢复单实例 8080（约 20~40 秒）。"
        else:
            notice = "已关闭多模型常驻，实例已停止；单实例启动任务被占用，请手动点「重启」。"
            A.log("pool disabled: single-instance start skipped (job busy)")
    elif now["enabled"] and was_enabled and models != old["models"]:
        removed = [r for r in old["models"] if r not in models]
        if removed:
            notice = "已从常驻集合移除：" + "、".join(removed) + "（实例已停止）"
    A.log(f"pool config updated: {updates['pool']}")
    data = A.pool_cfg(A.parse_conf())
    data["instances"] = A.pool_instance_info(A.parse_conf())
    if notice:
        data["message"] = notice
    return h._json(data)

def post_6_pool_instance(h, path, payload, A):
    role = str(payload.get("role") or "").strip().lower()
    action = str(payload.get("action") or "start").strip().lower()
    if action not in ("start", "stop"):
        return h._error("action 只能是 start / stop", 400)
    try:
        command = A.pool_instance_cmd(role, action)
    except ValueError as exc:
        return h._error(str(exc), 400)
    if action == "start":
        values_now = A.parse_conf()
        port = A.pool_port_map(values_now).get(role) or 0
        info_now = A.pool_instance_info(values_now).get(role) or {}
        if info_now.get("running"):
            return h._json({"ok": True, "role": role, "action": action,
                               "output": "该实例已在运行，无需重复启动",
                               "instances": A.pool_instance_info(values_now)})
        if port and A.port_in_use(port):
            owner = A.port_owner_hint(port) or "未知程序"
            return h._error(
                f"端口 {port} 已被占用：{owner}。请先停掉它，或在配置里给 [pool] 换一个 port_base。", 409)
    before_gpu = (A.gpu_info(force=True) or {}).get("used_mb") or 0
    before_ram = (A.memory_info(0) or {}).get("used_gb") or 0
    A.log(f"pool instance {action}: {role} -> {' '.join(command[-3:])}")
    # 输出重定向到文件而不是管道：llama-server 是被 Start-Process 拉起的孙进程，
    # 会继承 stdout 句柄，用 PIPE 时父进程退出后 read() 等不到 EOF（实测卡 170s 且实例被拖死）
    # 每个 role 一个日志文件：llama-server 会继承这个句柄，
    # 共用同一个文件时下一次 open 会 WinError 32
    out_file = A.PANEL_DIR / f".pool-instance-{role}.log"
    try:
        if out_file.exists():
            out_file.unlink()
        # DETACHED_PROCESS | CREATE_BREAKAWAY_FROM_JOB：
        # 面板被重启/杀掉时，实例不能跟着一起被带走
        def _launch(extra_flags: int):
            with open(out_file, "wb") as handle:
                return A.subprocess.run(command, cwd=str(A.SCRIPTS), stdout=handle,
                                      stderr=A.subprocess.STDOUT, timeout=280,
                                      creationflags=A.CREATE_NO_WINDOW | extra_flags)

        try:
            # 尽量脱离面板所在的 job，否则面板重启会把实例一起带走
            done = _launch(0x00000008 | 0x01000000) if A.IS_WIN else _launch(0)
        except OSError:
            done = _launch(0)
    except A.subprocess.TimeoutExpired:
        return h._error("启动超时（280 秒），去看 logs 里对应实例的日志", 504)
    try:
        text = out_file.read_text(encoding="utf-8", errors="replace")
    except OSError:
        text = ""
    # 先算成功与否，后面的实测回填要用它（此前误写成先判后赋值，
    # 触发 UnboundLocalError，接口一律 500，实测数据也写不进缓存）
    ok = done.returncode == 0
    if ok and action == "start":
        # 用「启动前后总量差值」作为实测占用（WDDM 下拿不到每进程显存）
        after_v = (A.gpu_info(force=True) or {}).get("used_mb") or 0
        after_r = (A.memory_info(0) or {}).get("used_gb") or 0
        dv = after_v - before_gpu
        dr = int(round((after_r - before_ram) * 1024))
        cache = A.load_vram_cache()
        entry = cache.get(str(port))
        if not isinstance(entry, dict):
            entry = {"vram": int(entry or 0)}
        if dv > 0:
            entry["vram"] = int(dv)
        if dr > 0:
            entry["ram"] = int(dr)
        cache[str(port)] = entry
        A.save_vram_cache(cache)
        A.log(f"pool usage measured: {role} vram+{dv} MiB ram+{dr} MiB")
    return h._json({"ok": ok, "role": role, "action": action,
                       "output": text[-2000:],
                       "instances": A.pool_instance_info(A.parse_conf())})

def post_7_models_new(h, path, payload, A):
    key = str(payload.get("key") or "").strip().lower()
    rel = str(payload.get("file") or "").strip()
    label = str(payload.get("label") or "").strip()[:40]
    ctx = A.as_int(payload.get("ctx"), 32768)
    ngl = A.as_int(payload.get("ngl"), 99)
    if not A.ROLE_KEY_RE.match(key):
        suggestion = A.re.sub(r"[^a-z0-9_]+", "_", key.lower()).strip("_")[:32] or "my_model"
        return h._error(
            f"槽位名不合法：\"{key}\"。只能用 a-z、0-9、下划线，2-32 字符"
            f"（不要大写、空格、点、横线）。建议改用：{suggestion}", 400)
    values = A.parse_conf()
    if key in A.RESERVED_SECTIONS:
        return h._error(f"「{key}」是保留段名，不能当槽位名", 400)
    if key in A.all_roles(values):
        return h._error(f"槽位已存在：{key}", 400)
    mm_rel_in = str(payload.get("mmproj") or "").strip()
    if not rel:
        return h._error("请选择模型文件", 400)
    target = A.resolve_path(rel)
    if not target.is_file() or target.suffix.lower() != ".gguf":
        return h._error("模型文件不存在或不是 .gguf：" + rel, 400)
    low = target.name.lower()
    if "mmproj" in low or "projector" in low:
        return h._error("这是视觉投影文件，不能当主模型", 400)
    norm = str(rel).replace("/", A.os.sep).replace("\\", A.os.sep)
    # 信任等级：没传就按模型能力自动判定（建卡时前端也会显示这个值）
    suggestion = A.trust_from_file(rel)
    trust_level = str(payload.get("trust") or "").strip().lower()
    if trust_level not in A.TRUST_LEVELS:
        trust_level = suggestion["level"]
    updates = {
        "model": {key: norm},
        "server": {"alias_" + key: label or key},
        key: {
            "ctx_size": str(max(1024, min(ctx, 1048576))),
            "n_gpu_layers": str(max(0, min(ngl, 256))),
            "cache_type_k": "q4_0",
            "cache_type_v": "q4_0",
            "flash_attn": "on",
            "trust": trust_level,
        },
    }
    if trust_level == "custom":
        ask = str(payload.get("trust_ask") or "kind").strip().lower()
        if ask not in A.TRUST_ASK_MODES:
            ask = "kind"
        updates[key]["trust_ask"] = ask
        updates[key]["trust_steps"] = str(max(1, min(50, A.as_int(payload.get("trust_steps"), 8))))
    if mm_rel_in:
        mm_target = A.resolve_path(mm_rel_in)
        if not mm_target.is_file():
            return h._error("投影文件不存在：" + mm_rel_in, 400)
        mm_norm = str(mm_rel_in).replace("/", A.os.sep).replace("\\", A.os.sep)
        updates[key]["mmproj"] = mm_norm
        if not A.mmproj_matches(str(rel), mm_rel_in):
            A.log(f"WARN mmproj mismatch for {key}: {mm_rel_in}")
    A.backup_conf()
    try:
        A.update_conf(updates)
    except ValueError as exc:
        return h._error(str(exc), 400)
    A.log(f"model card created: {key} <- {norm}")
    return h._json({"ok": True, "key": key, "trust": trust_level,
                       "suggestion": suggestion,
                       "roles": list(A.all_roles(A.parse_conf()).keys())})

def post_8_models_assign(h, path, payload, A):
    role = str(payload.get("role") or "").strip().lower()
    rel = str(payload.get("rel") or "").strip()
    mm_rel = str(payload.get("mmproj") or "").strip()
    if role not in A.all_roles(A.parse_conf()):
        return h._error(f"未知模型槽位：{role}", 400)
    if not rel and not mm_rel:
        return h._error("缺少文件", 400)
    updates = {}
    _ri = A.all_roles(A.parse_conf()).get(role) or {}
    if rel:
        target = A.resolve_path(rel)
        if not target.exists() or target.suffix.lower() != ".gguf":
            return h._error("文件不存在或不是 .gguf：" + rel, 400)
        if "mmproj" in target.name.lower() or "projector" in target.name.lower():
            return h._error("这是视觉投影文件，不能当主模型", 400)
        updates["model"] = {_ri.get("file_key", role):
                            rel.replace("/", A.os.sep).replace("\\", A.os.sep)}
    if mm_rel:
        mm_target = A.resolve_path(mm_rel)
        if not mm_target.exists():
            return h._error("投影文件不存在：" + mm_rel, 400)
        section = "gpu" if role == "base" else role
        updates[section] = dict(updates.get(section) or {})
        updates[section]["mmproj"] = mm_rel.replace("/", A.os.sep).replace("\\", A.os.sep)
    A.backup_conf()
    try:
        A.update_conf(updates)
    except ValueError as exc:
        return h._error(str(exc), 400)
    A.log(f"model assigned: {role} <- {rel}")
    return h._json({"ok": True, "scan": A.scan_models(A.parse_conf())})

def post_9_chat_config(h, path, payload, A):
    updates = {"chat": {}}
    if "summarize" in payload:
        updates["chat"]["summarize"] = "true" if A.as_bool(payload.get("summarize")) else "false"
    if "sum_threshold" in payload:
        try:
            th = float(payload.get("sum_threshold"))
        except (TypeError, ValueError):
            return h._error("sum_threshold 必须是数字", 400)
        updates["chat"]["sum_threshold"] = f"{min(0.95, max(0.1, th)):.2f}"
    if "sum_keep" in payload:
        updates["chat"]["sum_keep"] = str(max(1, min(50, A.as_int(payload.get("sum_keep"), 4))))
    if updates["chat"]:
        try:
            A.update_conf(updates)
        except ValueError as exc:
            return h._error(str(exc), 400)
    return h._json(A.chat_cfg(A.parse_conf()))

def post_10_web_config(h, path, payload, A):
    updates = {"web": {}}
    if "enabled" in payload:
        updates["web"]["enabled"] = "true" if A.as_bool(payload.get("enabled")) else "false"
    bool_keys = {"block_private", "site_api", "search_fallback", "jina",
                 "use_system_proxy"}
    for key in ("engine", "max_results", "max_chars", "timeout", "block_private",
                "render", "render_timeout", "render_max_kb", "site_api",
                "search_fallback", "jina", "jina_base", "use_system_proxy",
                "engine_fail_limit", "engine_cooldown", "fallback",
                "fetch_pages", "scan_pages", "searxng", "custom_api",
                "custom_api_headers"):
        if key in payload:
            val = payload[key]
            if key in bool_keys:
                val = "true" if A.as_bool(val) else "false"
            updates["web"][key] = str(val)
    if updates["web"]:
        try:
            A.update_conf(updates)
        except ValueError as exc:
            # 例如 engine 里带换行：update_conf 会拒绝，返回 400 而不是 500
            return h._error(str(exc), 400)
    A.local_tools.set_web_config(A.web_cfg(A.parse_conf()))
    A.local_tools.clear_search_cache()
    return h._json(A.web_cfg(A.parse_conf()))

DEBUG_LOG_MAX = 2 << 20          # 2MB 轮转（和 panel.log 一致）
_debug_last = {"at": 0.0}


def post_11_debug_log(h, path, payload, A):
    msg = str(payload.get("msg") or "")[:2000]
    try:
        dbg = A.DATA_DIR / "ui-debug.log"
        A.DATA_DIR.mkdir(parents=True, exist_ok=True)
        # 前端报错循环/重试会疯狂刷这个接口：同一秒只记一条，且超过 2MB 就轮转
        now = A.time.time()
        if now - _debug_last["at"] < 1.0:
            return h._json({"ok": True, "throttled": True})
        _debug_last["at"] = now
        try:
            if dbg.exists() and dbg.stat().st_size > DEBUG_LOG_MAX:
                backup = dbg.with_suffix(".log.1")
                if backup.exists():
                    backup.unlink()
                dbg.rename(backup)
        except OSError:
            pass
        with dbg.open("a", encoding="utf-8") as fh:
            fh.write(A.time.strftime("%H:%M:%S ") + msg + "\n")
    except OSError:
        pass
    return h._json({"ok": True})

def post_12_model_name(h, path, payload, A):
    role = str(payload.get("role") or "").strip().lower()
    try:
        data = A.save_name(role, str(payload.get("name") or ""))
    except ValueError as exc:
        return h._error(str(exc), 400)
    A.log(f"model display name saved for {role}")
    return h._json({"ok": True, "names": data})

def post_13_model_prompt(h, path, payload, A):
    role = str(payload.get("role") or "").strip().lower()
    try:
        data = A.save_prompt(role, str(payload.get("text") or ""))
    except ValueError as exc:
        return h._error(str(exc), 400)
    A.log(f"model prompt saved for {role}")
    return h._json({"ok": True, "prompts": data})

def post_14_tools_config(h, path, payload, A):
    try:
        return h._json(A.apply_tool_config(payload))
    except ValueError as exc:
        return h._error(str(exc), 400)

def post_15_tools_exec(h, path, payload, A):
    try:
        return h._json(A.exec_tool(payload))
    except ValueError as exc:
        return h._error(str(exc), 400)

def post_16_recommend(h, path, payload, A):
    try:
        return h._json(A.recommend_card(payload))
    except ValueError as exc:
        return h._error(str(exc), 400)

def post_17_trust(h, path, payload, A):
    try:
        return h._json(A.set_trust(payload))
    except ValueError as exc:
        return h._error(str(exc), 400)

def post_18_recommend_apply(h, path, payload, A):
    try:
        return h._json(A.apply_recommend(payload))
    except ValueError as exc:
        return h._error(str(exc), 400)

def post_19_apply(h, path, payload, A):
    return h._apply(payload)

def post_20_restart(h, path, payload, A):
    if A.JOB.snapshot()["running"]:
        return h._error("已有操作在进行中", 409)
    values = A.parse_conf()
    pool = A.pool_cfg(values)
    if pool["enabled"]:
        # 常驻模式：重启全部实例，8080 不参与
        steps: list[list[str]] = []
        for role in pool["models"]:
            try:
                steps.append(A.pool_instance_cmd(role, "stop"))
                steps.append(A.pool_instance_cmd(role, "start"))
            except ValueError:
                continue
        if not steps:
            return h._error("常驻集合是空的，先在控制台勾选要常驻的模型", 400)
        if not A.JOB.start("pool-restart", steps=steps):
            return h._error("启动任务失败", 409)
        message = ("正在重启全部常驻实例（" + str(len(pool["models"])) +
                   " 个，逐个停再起）；8080 单实例不受影响。")
        return h._json({"ok": True, "pool": True,
                           "message": message, "job": A.JOB.snapshot()}, 202)
    if not A.JOB.start("restart", []):
        return h._error("已有操作在进行中，重启任务未启动", 409)
    return h._json({"ok": True, "job": A.JOB.snapshot()}, 202)

def post_21_stop(h, path, payload, A):
    values = A.parse_conf()
    pool = A.pool_cfg(values)
    if pool["enabled"]:
        # 常驻模式：停掉全部在跑的实例，集合本身保持不变
        ports = A.pool_port_map(values)
        stopped, failed = [], []
        for role in pool["models"]:
            port = ports.get(role)
            if not port or not A.health(port):
                continue
            if A.stop_pool_instance(port):
                stopped.append(f"{role}:{port}")
            else:
                failed.append(f"{role}:{port}")
        text = ("已停止 " + str(len(stopped)) + " 个实例：" + "、".join(stopped)) \
            if stopped else "没有在运行的常驻实例"
        if failed:
            text += "；失败：" + "、".join(failed)
        return h._json({"ok": not failed, "output": text,
                           "stopped": stopped, "failed": failed,
                           "message": text})
    command = A.control_cmd("stop")
    try:
        done = A.subprocess.run(command, capture_output=True, timeout=90,
                              creationflags=A.CREATE_NO_WINDOW)
        text = (A.decode_bytes(done.stdout) + A.decode_bytes(done.stderr)).strip()
        return h._json({"ok": done.returncode == 0, "output": text,
                           "code": done.returncode})
    except Exception as exc:  # noqa: BLE001
        return h._json({"ok": False, "output": str(exc), "code": 1})

def post_22_test(h, path, payload, A):
    return h._test(payload)

def post_23_keepalive(h, path, payload, A):
    return h._keepalive(payload)

def _stop_all_servers(A) -> dict:
    """停掉常驻集合或单实例；返回 stopped/failed（不发响应，供收尾流程复用）。"""
    values = A.parse_conf()
    pool = A.pool_cfg(values)
    if pool["enabled"]:
        ports = A.pool_port_map(values)
        stopped, failed = [], []
        for role in pool["models"]:
            port = ports.get(role)
            if not port or not A.health(port):
                continue
            if A.stop_pool_instance(port):
                stopped.append(f"{role}:{port}")
            else:
                failed.append(f"{role}:{port}")
        return {"stopped": stopped, "failed": failed}
    try:
        done = A.subprocess.run(A.control_cmd("stop"), capture_output=True, timeout=90,
                                creationflags=A.CREATE_NO_WINDOW)
        return {"stopped": [], "failed": [] if done.returncode == 0 else ["single"]}
    except Exception:  # noqa: BLE001
        return {"stopped": [], "failed": ["single"]}


def post_25_exit(h, path, payload, A):
    """外壳关窗时用：停模型 → 关保活（记下原状态）→ 退出面板。

    先把响应发回去，收尾放到后台线程：停常驻实例可能要几十秒，
    不能让 WinForms 在 FormClosing 里干等。
    """
    restore = bool(payload.get("restore_keepalive", True))
    try:
        was_on = bool(A.keepalive_state(force=True).get("enabled"))
    except Exception:  # noqa: BLE001
        was_on = False

    def work() -> None:
        try:
            A.mark_exit_keepalive(was_on and restore)
        except Exception:  # noqa: BLE001
            pass
        try:
            if was_on and restore:
                A.set_keepalive(False)
        except Exception:  # noqa: BLE001
            pass
        try:
            _stop_all_servers(A)
        except Exception:  # noqa: BLE001
            pass
        A.shutdown()

    A.threading.Thread(target=work, daemon=True).start()
    return h._json({"ok": True, "keepaliveWasOn": was_on, "restore": restore})


def post_24_quit(h, path, payload, A):
    h._json({"ok": True})
    A.threading.Timer(0.3, A.shutdown).start()
    return

def post_model_theme(h, path, payload, A):
    """设置某个模型卡的主题色（accent 为空 = 用默认主题色）。"""
    role = str(payload.get("role") or "").strip().lower()
    # theme（全局主色）与 accent（强调色）是两件事，只更新传了的那个
    kw = {}
    if "theme" in payload:
        kw["theme"] = payload.get("theme")
    if "accent" in payload:
        kw["accent"] = payload.get("accent")
    try:
        data = A.save_model_theme(role, **kw)
    except ValueError as exc:
        return h._error(str(exc), 400)
    A.log(f"model theme saved for {role}")
    return h._json({"ok": True, "look": A.model_public_entry(role)})


def post_model_background(h, path, payload, A):
    """上传 / 清除某个模型卡的聊天背景（data URL，和头像一个路子）。"""
    role = str(payload.get("role") or "").strip().lower()
    try:
        if payload.get("clear"):
            data = A.clear_model_background(role)
        else:
            data = A.save_model_background(role, str(payload.get("background") or ""))
    except ValueError as exc:
        return h._error(str(exc), 400)
    A.log(f"model background updated for {role}")
    return h._json({"ok": True, "look": A.model_public_entry(role)})


def post_model_avatar(h, path, payload, A):
    role = str(payload.get("role") or "").strip().lower()
    try:
        data = A.save_avatar(role, str(payload.get("avatar") or ""))
    except ValueError as exc:
        return h._error(str(exc), 400)
    A.log(f"model avatar saved for {role}")
    return h._json({"ok": True, "avatar": data.get(role, "")})

def post_fs_mkdir(h, path, payload, A):
    try:
        return h._json(A.fs_mkdir(str(payload.get("path") or "")))
    except (ValueError, OSError) as exc:
        return h._error(str(exc), 400)


def post_fs_move(h, path, payload, A):
    try:
        return h._json(A.fs_move(str(payload.get("src") or ""), str(payload.get("dst") or "")))
    except (ValueError, OSError) as exc:
        return h._error(str(exc), 400)


ROUTES = {
    "/api/fs/mkdir": post_fs_mkdir,
    "/api/fs/move": post_fs_move,
    "/api/open-app": post_0_open_app,
    "/api/sessions": post_1_sessions,
    "/api/reveal": post_2_reveal,
    "/api/models/scan": post_3_models_scan,
    "/api/models/remove": post_4_models_remove,
    "/api/pool": post_5_pool,
    "/api/pool/instance": post_6_pool_instance,
    "/api/models/new": post_7_models_new,
    "/api/models/assign": post_8_models_assign,
    "/api/chat/config": post_9_chat_config,
    "/api/web/config": post_10_web_config,
    "/api/debug/log": post_11_debug_log,
    "/api/model-name": post_12_model_name,
    "/api/model-avatar": post_model_avatar,
    "/api/model-theme": post_model_theme,
    "/api/model-background": post_model_background,
    "/api/model-prompt": post_13_model_prompt,
    "/api/tools/config": post_14_tools_config,
    "/api/tools/exec": post_15_tools_exec,
    "/api/recommend": post_16_recommend,
    "/api/trust": post_17_trust,
    "/api/recommend/apply": post_18_recommend_apply,
    "/api/apply": post_19_apply,
    "/api/restart": post_20_restart,
    "/api/stop": post_21_stop,
    "/api/test": post_22_test,
    "/api/keepalive": post_23_keepalive,
    "/api/quit": post_24_quit,
    "/api/exit": post_25_exit,
}

PREFIXES = [
]
