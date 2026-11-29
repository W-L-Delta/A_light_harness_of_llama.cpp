#!/usr/bin/env bash
# ============================================================
#  26-update-ui.sh —— 把 Windows 仓库里的最新代码同步到 Linux 安装目录
#
#  做什么：
#    1. 备份 ~/llama-ui 里将被覆盖的文件
#    2. 从 <Windows 仓库>/llama-local 复制 panel/ web/ shell/ scripts/
#    3. 给 llama.conf.ini 补 [server] jinja = true（若缺）
#    4. 重启面板，并让 llama-server 重启一次以加载 --jinja
#    5. 自检：面板 200 / 服务 200 / argv 里有 --jinja / 引擎池状态
#
#  不做什么：不动 panel/data（会话）、不动 llama.conf.ini 的其它值
#
#  用法：
#    bash /home/w-l-delta/WinD/llama.cpp/scripts/linux/run.sh 26-update-ui.sh
# ============================================================
set -uo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
SHARE="$(cd "$HERE/../../.." && pwd)"
SRC_REPO="$SHARE/llama-local"        # Windows 上的 git 仓库（D:\llama-local）
DEST="$HOME/llama-ui"
TS="$(date +%Y%m%d-%H%M%S)"
BAK="$DEST/.backup-$TS"

say()  { printf "\n\033[36m== %s ==\033[0m\n" "$*"; }
ok()   { printf '   OK  %s\n' "$*"; }
warn() { printf '   !!  %s\n' "$*"; }
die()  { printf '   XX  %s\n' "$*" >&2; exit 1; }

say "0. 检查源目录"
[ -d "$SRC_REPO/panel" ] || die "找不到 $SRC_REPO/panel
   这条脚本假设 Windows 仓库在 D:\\llama-local 且已挂载到 $SHARE/llama-local
   如果你把仓库放别处，改脚本里的 SRC_REPO"
ok "源：$SRC_REPO"
[ -d "$DEST" ] || die "找不到安装目录 $DEST（先跑过 setup / 08-install-ui.sh）"
ok "目标：$DEST"

say "1. 备份将被覆盖的文件"
mkdir -p "$BAK"
for rel in panel/app.py panel/tools.py panel/ui.html web/chat.html shell/llama_chat.py \
           scripts/start-llama.sh scripts/llama.conf.example.ini scripts/llama-bin-hashes.txt; do
  if [ -f "$DEST/$rel" ]; then
    mkdir -p "$BAK/$(dirname "$rel")"
    cp -a "$DEST/$rel" "$BAK/$rel"
  fi
done
ok "备份到 $BAK"

say "2. 复制最新文件"
copy_one() {
  local rel="$1"
  if [ ! -f "$SRC_REPO/$rel" ]; then warn "源里没有 $rel（跳过）"; return 0; fi
  mkdir -p "$DEST/$(dirname "$rel")"
  cp -f "$SRC_REPO/$rel" "$DEST/$rel" || die "复制失败：$rel"
  ok "$rel"
}
for rel in panel/app.py panel/tools.py panel/ui.html web/chat.html shell/llama_chat.py \
           scripts/start-llama.sh scripts/llama.conf.example.ini scripts/llama-bin-hashes.txt; do
  copy_one "$rel"
done
chmod +x "$DEST/shell/llama_chat.py" "$DEST/scripts/start-llama.sh" 2>/dev/null || true

say "3. 给配置补 [server] jinja = true"
CONF="$DEST/scripts/llama.conf.ini"
if [ -f "$CONF" ]; then
  python3 - "$CONF" <<'PY'
import pathlib, re, sys
p = pathlib.Path(sys.argv[1])
s = p.read_text(encoding="utf-8-sig")
if re.search(r"(?m)^\s*jinja\s*=", s):
    print("   已有 jinja 配置，保持不动")
else:
    if re.search(r"(?m)^\s*parallel\s*=", s):
        s = re.sub(r"(?m)^(\s*parallel\s*=.*)$", r"\1\njinja      = true", s, count=1)
        p.write_text(s, encoding="utf-8")
        print("   已插入 jinja = true")
    else:
        print("   没有 [server] parallel 行，跳过（可手动加 jinja = true）")
PY
else
  warn "没有 $CONF（还没生成配置？）"
fi

say "4. 重启外壳与面板"
pkill -f 'llama-ui/shell/llama_chat.py' 2>/dev/null && ok "已关闭旧的 GTK 窗口" || true
rm -f "$DEST/shell/shell.lock" 2>/dev/null || true
if systemctl --user restart llama-panel 2>/dev/null; then
  ok "已重启用户级 llama-panel"
else
  sudo -n systemctl restart llama-panel 2>/dev/null && ok "已重启系统级 llama-panel" \
    || warn "两种方式都没能重启面板，请手动：systemctl --user restart llama-panel"
fi
for i in $(seq 1 20); do
  sleep 1
  if curl -sf --max-time 2 "http://127.0.0.1:8090/api/state" >/dev/null 2>&1; then ok "面板已就绪（${i}s）"; break; fi
  [ "$i" = 20 ] && warn "面板 20 秒还没起来，看 journalctl -u llama-panel -n 30"
done

say "5. 重启 llama-server（让 --jinja 生效）"
if curl -sf --max-time 3 -X POST -H 'Content-Type: application/json' -d '{}' \
     http://127.0.0.1:8090/api/restart >/dev/null 2>&1; then
  ok "已请求重启"
  for i in $(seq 1 40); do
    sleep 3
    if curl -sf --max-time 3 http://127.0.0.1:8080/health >/dev/null 2>&1; then
      ok "服务已就绪（$((i*3))s）"; break
    fi
    [ "$i" = 40 ] && warn "120 秒未就绪，看 ~/llama-ui/logs/llama-server.err.log"
  done
else
  warn "调不动 /api/restart（可能面板还没起来），稍后手动重启服务"
fi

say "6. 自检"
python3 - <<'PY'
import json, urllib.request
def get(url, timeout=10):
    return json.loads(urllib.request.urlopen(url, timeout=timeout).read().decode())
try:
    st = get("http://127.0.0.1:8090/api/state")
    print(f"   面板  : ok  槽位={list((st.get('models') or {}).keys())}")
    print(f"   active: {st.get('active')}  running={st.get('running')}")
    w = st.get("web") or {}
    print(f"   联网  : enabled={w.get('enabled')} jina={w.get('jina')} proxy={w.get('use_system_proxy')}")
    print(f"   引擎  : {json.dumps(w.get('engines'), ensure_ascii=False)}")
except Exception as e:
    print("   面板 API 读取失败:", e)
PY

echo
echo "   llama-server 命令行里的关键参数："
ps -o args= -C llama-server 2>/dev/null | head -1 | tr ' ' '\n' \
  | grep -E -- '--jinja|--mmproj|--reasoning-format|--ctx-size|--n-gpu-layers' \
  | sed 's/^/     /' || echo "     （没抓到进程）"

say "完成"
cat <<EOT
   下一步：
     · 重新打开 GTK 窗口（桌面图标或 ~/llama-ui/scripts/launch.sh）
     · 控制台里应该能看到模型卡、联网开关、引擎状态
     · 这次更新的重点：--jinja（工具调用）、SSRF 加固、公式渲染、空卡槽、可删模型卡
   回滚：把 $BAK 里的文件拷回去，再重启面板即可
EOT
