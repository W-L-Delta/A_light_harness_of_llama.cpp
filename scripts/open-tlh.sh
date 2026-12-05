#!/usr/bin/env bash
# ============================================================
#  桌面入口：能开原生壳就开原生壳，开不了退回浏览器
#
#  由 scripts/tlh.desktop 调用。判断顺序：
#    1. 已经有外壳在跑 → 直接返回（外壳本身是单实例）；
#    2. python3 shell/tlh_shell.py --check 通过（GTK3 + WebKit2 可用）
#       → 起外壳，等 4 秒确认没立刻崩；
#    3. 否则（或外壳起不来）→ open-panel.sh（面板 + 默认浏览器）。
#
#  这样「更新后图标打不开」不会再变成死路：最差也能打开浏览器。
# ============================================================
set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="${LLAMA_CPP_ROOT:-$(cd "$SCRIPT_DIR/.." && pwd)}"
SHELL_PY="$ROOT/shell/tlh_shell.py"
mkdir -p "$ROOT/logs"

# 1) 已在跑：再点一次图标不该开第二个窗口
if pgrep -f "$SHELL_PY" >/dev/null 2>&1; then
  exit 0
fi

# 2) 环境支持原生壳吗（--check 失败 = 缺 GTK/WebKit2 或没有显示会话）
if [ -f "$SHELL_PY" ] && command -v python3 >/dev/null 2>&1 \
   && python3 "$SHELL_PY" --check >/dev/null 2>&1; then
  nohup python3 "$SHELL_PY" >>"$ROOT/logs/shell.log" 2>&1 &
  pid=$!
  sleep 4
  if kill -0 "$pid" 2>/dev/null; then
    exit 0
  fi
  echo "$(date '+%F %T') 原生壳启动失败，改用浏览器" >>"$ROOT/logs/shell.log"
fi

# 3) 兜底：浏览器入口（同时确保面板在跑）
exec "$ROOT/scripts/open-panel.sh"
