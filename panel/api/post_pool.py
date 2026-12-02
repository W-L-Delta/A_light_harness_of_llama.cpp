"""常驻池类接口：开关、模型集合、实例启动/停止。"""
from __future__ import annotations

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


ROUTES = {
    "/api/pool": post_5_pool,
    "/api/pool/instance": post_6_pool_instance,
}
