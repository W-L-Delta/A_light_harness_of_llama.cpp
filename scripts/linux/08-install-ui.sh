#!/usr/bin/env bash
# [历史/开发者脚本] 按作者环境（共享盘 UI 包、~/WinD 挂载点）编写；
# 普通用户请用 scripts/setup-linux.sh + scripts/open-panel.sh。
# ============================================================
#  08-install-ui.sh —— 装控制台面板 + 网页聊天（Linux 版）
#
#  做的事：
#    1. 停掉 07 里手动起的 llama-server（避免端口冲突）
#    2. 把共享盘上的 UI 包复制到 ~/llama-ui（DEST 可覆盖）
#    3. 生成 Linux 用的配置（把 models\xxx / D:\ 盘路径改成 Linux 路径）
#    4. 放一个 bin/cuda/llama-server 包装脚本，让启动器找得到
#    5. 用 scripts/start-llama.sh 启动服务（它自己会等就绪）
#    6. 后台起面板（默认 8090）并验证
#
#  可覆盖的变量：
#    PKG=/path/to/dist/ui     UI 包目录
#    DEST=/path/to/llama-ui   安装目录
#    LLAMA_BIN=/path/to/llama-bXXXX  llama.cpp 程序目录（默认自动找）
#    WIN_ROOT=/path/to/WinD   Windows D: 盘的挂载点
#    PANEL_PORT=8090          面板端口
#    LLAMA_PORT=8080          llama-server 端口（仅用于提示/健康检查展示）
# ============================================================
# 历史脚本保持 set -u（不加 set -e：pkill/grep 在“没匹配”时返回 1 属正常），
# 关键步骤用显式检查；python 失败时会明确报错退出。
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"
SHARE="$(cd "$HERE/../../.." && pwd)"
PKG="${PKG:-$SHARE/llama.cpp/dist/ui}"
DEST="${DEST:-$HOME/llama-ui}"
LLAMA_ROOT="${LLAMA_CPP_ROOT:-$HOME/llama.cpp}"
LLAMA_BIN="${LLAMA_BIN:-$(ls -d "$LLAMA_ROOT"/llama-b* 2>/dev/null | sort -V | tail -1)}"
WIN_ROOT="${WIN_ROOT:-$HOME/WinD}"
PANEL_PORT="${PANEL_PORT:-8090}"
LLAMA_PORT="${LLAMA_PORT:-8080}"
say() { printf "\n\033[36m== %s ==\033[0m\n" "$*"; }
die() { printf '  XX  %s\n' "$*" >&2; exit 1; }

# LLAMA_BIN 为空时：pkill -f "$LLAMA_BIN/llama-server" 会退化成 "/llama-server"
#（可能误杀 setup 装的实例），包装脚本也会 exec 根目录的 /llama-server。
if [ -z "$LLAMA_BIN" ] || [ ! -x "$LLAMA_BIN/llama-server" ]; then
  die "找不到 llama-server：${LLAMA_BIN:-<空>}/llama-server
     先跑 04-install-llama.sh，或 LLAMA_BIN=/path/to/llama-bXXXX bash $0"
fi

say "1. 检查 UI 包"
[ -d "$PKG" ] || die "找不到 UI 包目录 $PKG
     可用 PKG=/path/to/dist/ui 指定（历史脚本需要共享盘里预先放好的 UI 包）"
echo "  来源: $PKG"

say "2. 停掉手动启动的服务"
if [ -f "$HOME/llama-server.pid" ]; then
  kill "$(cat "$HOME/llama-server.pid")" 2>/dev/null && echo "  已停手动实例"
fi
# 只按本次实际使用的 LLAMA_BIN 匹配，避免误杀其它目录的实例
pkill -f "$LLAMA_BIN/llama-server" 2>/dev/null
sleep 2
pgrep -af "$LLAMA_BIN/llama-server" || echo "  当前无实例"

say "3. 复制到 $DEST"
if [ -d "$DEST" ]; then
  BAK="$DEST.bak.$(date +%Y%m%d-%H%M%S)"
  mv "$DEST" "$BAK" && echo "  已备份旧目录到 $BAK"
fi
mkdir -p "$DEST"
cp -a "$PKG/." "$DEST/" || die "从 $PKG 复制到 $DEST 失败"
chmod +x "$DEST"/scripts/*.sh 2>/dev/null
echo "  完成: $(find "$DEST" -type f | wc -l) 个文件"

say "4. 生成 Linux 配置"
WIN_MODELS="${WIN_MODELS:-$WIN_ROOT/llama.cpp/models}"
[ -d "$WIN_MODELS" ] || die "找不到模型目录 $WIN_MODELS
     可用 WIN_MODELS=/path/to/models 或 WIN_ROOT=/path/to/WinD 指定"
CONF_SRC="$DEST/scripts/llama.conf.windows.ini"
# 这个模板只在共享盘的 dist UI 包里，普通仓库 checkout 没有
[ -f "$CONF_SRC" ] || die "缺少 $CONF_SRC
     历史 UI 包（dist）里才带 llama.conf.windows.ini；当前 $DEST 不完整。
     普通用户请用 scripts/setup-linux.sh 生成配置。"
python3 - "$DEST" "$WIN_MODELS" "$WIN_ROOT" <<'PY' || die "生成 Linux 配置失败"
import pathlib, re, sys
dest = pathlib.Path(sys.argv[1]); win_models = sys.argv[2]; win_root = pathlib.Path(sys.argv[3])
src = dest / "scripts" / "llama.conf.windows.ini"
out = dest / "scripts" / "llama.conf.ini"
if not src.exists():
    print("  缺少 llama.conf.windows.ini"); raise SystemExit(1)
lines = []
changed = 0
for line in src.read_text(encoding="utf-8-sig").splitlines():
    m = re.match(r"^(\s*)([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.+?)\s*$", line)
    if m and not line.lstrip().startswith(("#", ";")):
        key, val = m.group(2), m.group(3)
        if "\\" in val or val.startswith("models/"):
            norm_abs = val.replace("\\", "/")
            if len(norm_abs) > 2 and norm_abs[1] == ":":
                # 绝对 Windows 路径：盘符映射到挂载点（默认 ~/WinD 是 D: 的挂载点）
                m_drive = re.match(r"^[A-Za-z]:/llama\.cpp(?:/(.*))?$", norm_abs, re.I)
                if m_drive:
                    rel = m_drive.group(1) or ""
                    new = str(win_root / "llama.cpp" / rel) if rel else str(win_root / "llama.cpp")
                elif "工作区" in norm_abs:
                    new = str(pathlib.Path.home() / "llama-work")
                elif "/models/" in norm_abs.lower():
                    new = win_models + "/" + norm_abs.split("/models/", 1)[1]
                else:
                    new = str(pathlib.Path.home() / "llama-work")
                line = f"{m.group(1)}{key} = {new}"
                changed += 1
                lines.append(line)
                continue
            if val.replace("\\", "/").startswith("models/"):
                new = win_models + "/" + val.replace("\\", "/")[len("models/"):]
            elif val.replace("\\", "/").startswith("scripts/"):
                new = str(dest / val.replace("\\", "/"))
            else:
                new = win_models + "/" + val.replace("\\", "/")
            line = f"{m.group(1)}{key} = {new}"
            changed += 1
    lines.append(line)
out.write_text("\n".join(lines) + "\n", encoding="utf-8")
print(f"  改写 {changed} 处路径")
PY

# 关掉多模型模式（Linux 上先按单模型跑通）
python3 - "$DEST/scripts/llama.conf.ini" <<'PY' || die "关闭 [router] 多模型模式失败"
import re, sys, pathlib
p = pathlib.Path(sys.argv[1]); s = p.read_text(encoding="utf-8")
s = re.sub(r"(?m)^(\s*enabled\s*=\s*)true(\s*)$", r"\1false\2", s, count=1)
p.write_text(s, encoding="utf-8")
print("  已确保 [router] enabled = false")
PY

echo "  模型路径检查："
grep -E '^\s*(model|mmproj|preset)\s*=' "$DEST/scripts/llama.conf.ini" | head -6 | sed 's/^/    /'
while IFS= read -r f; do
  f="$(printf '%s' "$f" | sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//')"
  [ -n "$f" ] || continue
  [ -f "$f" ] && echo "    [OK] $f" || echo "    [缺失] $f"
done < <(grep -E '^\s*model\s*=' "$DEST/scripts/llama.conf.ini" | cut -d= -f2-)

say "5. 放 llama-server 包装（启动器按 bin/cuda 找）"
mkdir -p "$DEST/bin/cuda"
# LLAMA_BIN 已在开头校验非空且可执行，这里把安装时的真实路径写进包装脚本
cat > "$DEST/bin/cuda/llama-server" <<EOS
#!/bin/sh
export LD_LIBRARY_PATH="$LLAMA_BIN\${LD_LIBRARY_PATH:+:\$LD_LIBRARY_PATH}"
exec "$LLAMA_BIN/llama-server" "\$@"
EOS
chmod +x "$DEST/bin/cuda/llama-server"
"$DEST/bin/cuda/llama-server" --version 2>&1 | head -2 | sed 's/^/    /'

say "6. 启动 llama-server（走项目自带启动脚本）"
cd "$DEST" || die "进入 $DEST 失败"
start_out="$(bash scripts/start-llama.sh 2>&1)"; start_rc=$?
printf '%s\n' "$start_out" | tail -15
[ "$start_rc" -eq 0 ] || die "llama-server 启动失败（exit $start_rc），看 $DEST/logs/llama-server.err.log"

say "7. 启动控制台面板（$PANEL_PORT）"
pkill -f "$DEST/panel/app.py" 2>/dev/null
sleep 1
setsid --fork env bash -lc "cd '$DEST' && exec python3 panel/app.py --port $PANEL_PORT" >> "$DEST/panel/panel.out" 2>&1
sleep 3
PANEL_PORT="$PANEL_PORT" DEST_DIR="$DEST" python3 - <<'PY'
import os, time, urllib.request, json
port = os.environ.get("PANEL_PORT") or "8090"
dest = os.environ.get("DEST_DIR") or "~/llama-ui"
ok = False
for i in range(40):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/state", timeout=2) as r:
            if r.status == 200:
                d = json.loads(r.read().decode())
                ok = True
                print(f"  面板就绪（{i} 秒）")
                print(f"  服务运行: {d.get('running')}   已加载: {(d.get('loaded') or {}).get('id')}")
                m = d.get("models") or {}
                print(f"  识别到模型: {list(m.keys())}")
                break
    except Exception:
        pass
    time.sleep(1)
if not ok:
    print(f"  面板启动失败，看 {dest}/panel/panel.out")
PY

say "完成"
cat <<EOT
  控制台:  http://127.0.0.1:$PANEL_PORT      （参数调整 / 模型切换 / 皮肤）
  聊天:    http://127.0.0.1:$PANEL_PORT/chat （你 Windows 上用的那套界面）
  自带 UI: http://127.0.0.1:$LLAMA_PORT      （llama.cpp 原生页面）

  停止面板: pkill -f "$DEST/panel/app.py"
  停止服务: bash "$DEST/scripts/start-llama.sh" --stop
EOT
