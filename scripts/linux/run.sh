#!/usr/bin/env bash
# ============================================================
#  run.sh —— 固定入口：在 Linux 里跑一个步骤脚本，并把输出写回共享盘
#
#      bash /home/w-l-delta/WinD/llama.cpp/scripts/linux/run.sh 26-update-ui.sh
#
#  受支持的日常步骤：
#      06-check-server.sh   服务自检（只读）
#      26-update-ui.sh      同步仓库里的 panel/web 到 ~/llama-ui 并重启
#
#  legacy/ 里是开发/排障时按作者环境写的历史脚本，不受支持；
#  用 run.sh 仍然可以调用它们，但会提示一句。
# ============================================================
set -uo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
SHARE="$(cd "$HERE/../../.." && pwd)"
OUT="$SHARE/step-report.txt"
LEGACY_DIR="$HERE/legacy"

# ---- 自愈：这些脚本在 Windows 上生成，可能带 CRLF，bash 会直接报语法错 ----
fix_crlf() {
  local f="$1"
  [ -f "$f" ] || return 0
  if grep -q $'\r' "$f" 2>/dev/null; then
    local tmp="$f.crlf.$$"
    if sed 's/\r$//' "$f" > "$tmp" 2>/dev/null && mv -f "$tmp" "$f"; then
      echo "  （已修正 CRLF 换行：$(basename "$f")）"
    else
      rm -f "$tmp"
      echo "  （警告：$(basename "$f") 含 CRLF 但修正失败）"
    fi
  fi
}
for f in "$HERE"/*.sh "$LEGACY_DIR"/*.sh; do fix_crlf "$f"; done

echo "工作目录: $HERE"
echo "共享盘  : $SHARE"
echo "报告文件: $OUT"
echo

STEP="${1:-}"
if [ -z "$STEP" ]; then
  printf "用法: bash run.sh <步骤脚本名>\n"
  printf "\n受支持的步骤：\n"
  ls "$HERE"/*.sh 2>/dev/null | sed "s#.*/##" | grep -v "^run.sh$" | sed "s/^/  /"
  if [ -d "$LEGACY_DIR" ]; then
    printf "\n历史/排障脚本（不受支持，见 legacy/README.md）：\n"
    ls "$LEGACY_DIR"/*.sh 2>/dev/null | sed "s#.*/##" | sed "s/^/  /"
  fi
  exit 2
fi

SCRIPT="$HERE/$STEP"
if [ ! -f "$SCRIPT" ] && [ -f "$LEGACY_DIR/$STEP" ]; then
  SCRIPT="$LEGACY_DIR/$STEP"
  echo ">>> 注意：$STEP 属于历史/排障脚本，不受支持（见 legacy/README.md）"
fi
if [ ! -f "$SCRIPT" ]; then
  echo "找不到步骤脚本：$STEP" >&2
  echo "不带参数运行 run.sh 可以列出可用步骤" >&2
  exit 2
fi

echo ">>> 执行: $SCRIPT"
bash "$SCRIPT" 2>&1 | tee "$OUT"
rc=${PIPESTATUS[0]}

# 再按步骤名存一份：以后跑别的步骤不会把这次的结果覆盖掉
cp -f "$OUT" "$SHARE/step-report-${STEP%.sh}.txt" 2>/dev/null \
  && echo "  另存: $SHARE/step-report-${STEP%.sh}.txt"

echo
echo "报告已写入: $OUT   （Windows 里就是 D:\\step-report.txt）"
exit "$rc"
