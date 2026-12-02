#!/usr/bin/env bash
# ============================================================
#  05-smoke-server.sh —— 起一次服务并自测
#
#  默认从 ~/llama.cpp 找 llama-b* 目录和 models/*.gguf；
#  可用 BIN=/path/to/llama-bXXXX MODEL=/path/to/model.gguf 覆盖。
# ============================================================
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"
LLAMA_ROOT="${LLAMA_CPP_ROOT:-$HOME/llama.cpp}"
BIN="${BIN:-$(ls -d "$LLAMA_ROOT"/llama-b* 2>/dev/null | sort -V | tail -1)}"
MODEL="${MODEL:-$(find "$LLAMA_ROOT/models" -maxdepth 2 -name "*.gguf" ! -name "*mmproj*" 2>/dev/null | head -1)}"
LOG="${LOG:-$HOME/llama-server.log}"
PIDF="${PIDF:-$HOME/llama-server.pid}"
PORT="${PORT:-8080}"
say() { printf "\n\033[36m== %s ==\033[0m\n" "$*"; }

say "检查"
[ -x "$BIN/llama-server" ] || { echo "找不到 $BIN/llama-server，先跑 04"; exit 1; }
if [ -f "$MODEL" ]; then
  printf "  模型: %s (%.1f GB)\n" "$MODEL" "$(awk -v b="$(stat -c %s "$MODEL")" 'BEGIN{printf "%.2f", b/1073741824}')"
else
  echo "  找不到模型: $MODEL"
  echo "  检查: ls \"$LLAMA_ROOT/models\" 或用 MODEL=... 指定"
  exit 1
fi

say "清理旧进程"
if [ -f "$PIDF" ]; then kill "$(cat "$PIDF")" 2>/dev/null && echo "  已停止旧进程"; fi
# 只按本次实际使用的 BIN 匹配，避免误杀其它目录（例如 setup-linux.sh 装的）实例
pkill -f "$BIN/llama-server" 2>/dev/null
sleep 1

say "启动 llama-server（约 10-20 秒加载）"
cd "$BIN" || exit 1
nohup env LD_LIBRARY_PATH="$BIN" "$BIN/llama-server" \
  -m "$MODEL" \
  --host 127.0.0.1 --port "$PORT" \
  -ngl 35 -c 32768 -ctk q4_0 -ctv q4_0 -fa on -t 8 \
  > "$LOG" 2>&1 &
echo $! > "$PIDF"
echo "  PID: $(cat "$PIDF")   日志: $LOG"

say "等待 /health 就绪（最多 120 秒）"
ready=""
for i in $(seq 1 120); do
  if curl -fsS --max-time 2 "http://127.0.0.1:$PORT/health" >/dev/null 2>&1; then ready=1; break; fi
  if ! kill -0 "$(cat "$PIDF")" 2>/dev/null; then break; fi
  sleep 1
done

if [ -z "$ready" ]; then
  echo "  启动失败或超时。日志最后 30 行："
  tail -30 "$LOG"
  exit 1
fi
echo "  就绪（用了约 ${i} 秒）"

say "显示的模型"
curl -s "http://127.0.0.1:$PORT/v1/models" | head -c 400
echo

say "实际对话测试"
curl -s -X POST "http://127.0.0.1:$PORT/v1/chat/completions" \
  -H 'Content-Type: application/json' \
  -d '{"messages":[{"role":"user","content":"用一句话介绍你自己"}],"max_tokens":60,"stream":false}' \
  | head -c 600
echo

say "显存占用"
nvidia-smi --query-gpu=memory.used,memory.total --format=csv,noheader 2>/dev/null

say "完成"
cat <<EOT
  服务地址: http://127.0.0.1:$PORT
  停止服务: kill \$(cat "$PIDF")
  看日志  : tail -f "$LOG"
EOT
