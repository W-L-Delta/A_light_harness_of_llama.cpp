#!/usr/bin/env bash
# [历史/开发者脚本] 按作者环境（共享盘挂载点、固定包名）编写；
# 普通用户请用 scripts/setup-linux.sh 安装，不要直接跑这个。
# ============================================================
#  04-install-llama.sh —— 从共享盘安装 llama.cpp（Linux, CUDA）
#
#  默认从 <仓库上一级目录>/llama.cpp/dist/linux 读取两个预先下好的包：
#      llama-<构建号>-bin-ubuntu-cuda-<版本>-x64.tar.gz
#      cudart-llama-<构建号>-bin-ubuntu-cuda-<版本>-x64.tar.gz
#
#  本脚本把它们解压到 ~/llama.cpp（DEST 可覆盖），并把 CUDA 运行时库放到
#  程序旁边，最后跑一次 --list-devices 验证显卡能被 llama.cpp 认到。
#
#  可覆盖的变量：
#      PKG=...              包所在目录（默认 <仓库上一级目录>/llama.cpp/dist/linux）
#      DEST=...             安装目录（默认 ~/llama.cpp）
#      BUILD=b12681         构建号，同时决定默认包名
#      MAIN=... CUDART=...  直接指定两个包的文件名
#      BIN=...              程序目录（默认自动找 $DEST/llama-b* 里最新的一个）
# ============================================================
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"
SHARE="$(cd "$HERE/../../.." && pwd)"
PKG="${PKG:-$SHARE/llama.cpp/dist/linux}"
DEST="${DEST:-$HOME/llama.cpp}"
BUILD="${BUILD:-b12681}"
MAIN="${MAIN:-llama-${BUILD}-bin-ubuntu-cuda-13.5-x64.tar.gz}"
CUDART="${CUDART:-cudart-llama-${BUILD}-bin-ubuntu-cuda-13.5-x64.tar.gz}"

say() { printf "\n\033[36m== %s ==\033[0m\n" "$*"; }

say "检查安装包"
for f in "$MAIN" "$CUDART"; do
  if [ -f "$PKG/$f" ]; then
    printf "  [OK]   %s  (%s MB)\n" "$f" "$(awk -v b="$(stat -c %s "$PKG/$f")" 'BEGIN{printf "%.1f", b/1048576}')"
  else
    printf "  [缺失] %s\n" "$f"
    echo "  期望位置: $PKG"
    echo "  可用 PKG=/path/to/dist/linux、BUILD=构建号、MAIN=.../CUDART=... 覆盖"
    exit 1
  fi
done

say "解压到 $DEST"
# 只清理我们自己的解压产物，保留用户在 ~/llama.cpp 下的其它内容
if [ -d "$DEST" ]; then
  BAK="$DEST.bak.$(date +%Y%m%d-%H%M%S)"
  mkdir -p "$BAK"
  for item in "$DEST"/*; do
    [ -e "$item" ] || continue
    case "$(basename "$item")" in
      llama-*|cudart-*) mv "$item" "$BAK/" ;;
    esac
  done
  echo "  旧版本已移到 $BAK"
fi
mkdir -p "$DEST"
tar -xzf "$PKG/$MAIN"   -C "$DEST" || { echo "主包解压失败"; exit 1; }
tar -xzf "$PKG/$CUDART" -C "$DEST" || { echo "CUDA 运行时解压失败"; exit 1; }

# 构建号来自包名，解压目录名不一定和 BUILD 完全一致（例如解压成 llama-b<构建号>/），
# 所以按目录自动找最新的 llama-b*；BIN=... 可直接覆盖。
BIN="${BIN:-$(ls -d "$DEST"/llama-b* 2>/dev/null | sort -V | tail -1)}"
if [ -z "$BIN" ] || [ ! -x "$BIN/llama-server" ]; then
  echo "  解压后没找到 llama-server（BIN=${BIN:-<空>}）" >&2
  echo "  检查 $DEST 的内容，或用 BIN=$DEST/llama-bXXXX 指定" >&2
  exit 1
fi
# 把 CUDA 运行时库复制到程序目录旁边，避免依赖系统 CUDA
if ls "$DEST"/cudart-*/*.so* >/dev/null 2>&1; then
  cp -f "$DEST"/cudart-*/*.so* "$BIN"/ || { echo "  CUDA 运行时库复制失败"; exit 1; }
fi
echo "  完成"

say "版本"
( cd "$BIN" && LD_LIBRARY_PATH="$BIN" ./llama-server --version 2>&1 | head -3 )

say "是否识别到 CUDA 显卡"
( cd "$BIN" && LD_LIBRARY_PATH="$BIN" ./llama-server --list-devices 2>&1 | head -20 )

say "完成"
cat <<EOT
  程序目录: $BIN
  用法示例（先别急着跑，下一步会给完整启动命令）：
      cd "$BIN"
      LD_LIBRARY_PATH="$BIN" ./llama-server -m <你的模型.gguf> -ngl 35 -c 8192 --port 8080
  提示：普通用户请用 scripts/setup-linux.sh（自动下载、校验并生成配置），
        不需要准备这里的共享盘安装包。
EOT
