#!/usr/bin/env bash
# ============================================================
#  llama-local-chat · Linux 一键安装（clone + setup）
#
#  一条命令：
#     curl -fsSL --proto '=https' --tlsv1.2 https://raw.githubusercontent.com/W-L-Delta/A_light_harness_of_llama.cpp/linux/scripts/install-linux.sh | bash
#
#  参数会透传给 setup-linux.sh，例如：
#     ... | bash -s -- --backend vulkan
#
#  环境变量：
#     LLAMA_DIR    装到哪（默认 ~/llama-local）
#     LLAMA_REPO   仓库地址
#     LLAMA_BRANCH 分支（默认 linux）
#     LLAMA_REF    固定到某个 tag/commit（例如 b12681），默认等于 LLAMA_BRANCH
#
#  安全提示：这条命令会执行远端脚本。想更稳就先下载、看一眼，再 bash 它：
#     curl -fsSL --proto '=https' -o install.sh <上面的 URL> && less install.sh && bash install.sh
# ============================================================
set -euo pipefail

REPO="${LLAMA_REPO:-https://github.com/W-L-Delta/A_light_harness_of_llama.cpp.git}"
BRANCH="${LLAMA_BRANCH:-linux}"
DIR="${LLAMA_DIR:-$HOME/llama-local}"

say()  { printf '%s\n' "$*"; }
die()  { printf '  XX  %s\n' "$*" >&2; exit 1; }

command -v git   >/dev/null || die "需要 git（apt install git）"
command -v curl  >/dev/null || die "需要 curl"

REF="${LLAMA_REF:-$BRANCH}"     # 可用 LLAMA_REF 固定到某个 tag/commit
if [ -d "$DIR/.git" ]; then
  say "  已有仓库，更新到 $REF：$DIR"
  git -C "$DIR" fetch origin "$REF" --depth 1 || die "拉取失败：$REF（网络或 ref 不存在）"
  git -C "$DIR" checkout -q FETCH_HEAD || die "切换到 $REF 失败"
else
  say "  克隆到 $DIR（ref $REF）"
  git clone --depth 1 --branch "$REF" "$REPO" "$DIR" || die "克隆失败：$REPO ($REF)"
fi

exec bash "$DIR/scripts/setup-linux.sh" "$@"
