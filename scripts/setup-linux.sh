#!/usr/bin/env bash
# ============================================================
#  TL Harness · Linux 安装（在已 clone 的仓库里运行）
#
#  做四件事：
#    1. 检查依赖（python3 / curl）
#    2. 按显卡下载 llama.cpp 预编译包到 bin/<backend>/
#    3. 生成 scripts/llama.conf.ini（路径改成 Linux 风格）
#    4. 安装 systemd 用户服务 + 桌面入口
#
#  用法：
#     ./scripts/setup-linux.sh               自动判断显卡
#     ./scripts/setup-linux.sh --backend cuda
#     ./scripts/setup-linux.sh --backend vulkan|cpu|rocm
#     ./scripts/setup-linux.sh --no-service  不动 systemd
#     ./scripts/setup-linux.sh --skip-download  已有二进制：跳过下载，只装配置/服务/入口
#     ./scripts/setup-linux.sh --dry-run     只打印计划
#     ./scripts/setup-linux.sh --mirror-first  GitHub 连不上时镜像优先（API 也走镜像）
#     也可用环境变量 LLAMA_MIRROR_FIRST=1 + LLAMA_MIRROR=https://gh-proxy.com/
# ============================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="${LLAMA_CPP_ROOT:-$(cd "$SCRIPT_DIR/.." && pwd)}"
BACKEND="auto"
INSTALL_SERVICE=1
DRY=0
SKIP_DOWNLOAD="${LLAMA_SKIP_DOWNLOAD:-0}"
MIRROR="${LLAMA_MIRROR:-https://gh-proxy.com/}"
# 国内直连 GitHub 不通时用：镜像优先（release 元数据 API 也走镜像）
MIRROR_FIRST="${LLAMA_MIRROR_FIRST:-0}"

while [ $# -gt 0 ]; do
  case "$1" in
    --backend) BACKEND="${2:-auto}"; shift 2 ;;
    --no-service) INSTALL_SERVICE=0; shift ;;
    --skip-download) SKIP_DOWNLOAD=1; shift ;;
    --dry-run) DRY=1; shift ;;
    --mirror) MIRROR="${2:-}"; shift 2 ;;
    --mirror-first) MIRROR_FIRST=1; shift ;;
    -h|--help) sed -n '2,22p' "$0"; exit 0 ;;
    *) echo "未知参数：$1" >&2; exit 2 ;;
  esac
done

say()  { printf '%s\n' "$*"; }
step() { printf '\n[%s] %s\n' "$1" "$2"; }
ok()   { printf '    OK  %s\n' "$*"; }
warn() { printf '    !!  %s\n' "$*"; }
die()  { printf '    XX  %s\n' "$*" >&2; exit 1; }

# ------------------------------------------------------------ 1. 依赖
step 1 "检查环境"
command -v python3 >/dev/null || die "需要 python3（面板是纯标准库的，装上就行）"
ok "python3 $(python3 -c 'import sys;print(".".join(map(str,sys.version_info[:3])))')"
command -v curl >/dev/null || die "需要 curl"
ok "curl"
command -v tar >/dev/null || die "需要 tar"
ok "tar"

HAS_NV=0; command -v nvidia-smi >/dev/null 2>&1 && HAS_NV=1
HAS_AMD=0; command -v lspci >/dev/null 2>&1 && lspci 2>/dev/null | grep -qiE 'vga.*(amd|ati)' && HAS_AMD=1
HAS_VK=0
[ -n "$(ls /usr/lib/x86_64-linux-gnu/libvulkan.so* 2>/dev/null)" ] && HAS_VK=1
command -v vulkaninfo >/dev/null 2>&1 && HAS_VK=1

if [ "$BACKEND" = "auto" ]; then
  if [ "$HAS_NV" = "1" ]; then BACKEND="cuda"
  elif [ "$HAS_AMD" = "1" ] && [ -d /opt/rocm ]; then BACKEND="rocm"
  elif [ "$HAS_VK" = "1" ]; then BACKEND="vulkan"
  else BACKEND="cpu"; fi
fi
ok "计算后端：$BACKEND"
[ "$BACKEND" = "cuda" ] && [ "$HAS_NV" = "0" ] && warn "选了 cuda 但没找到 nvidia-smi"
[ "$BACKEND" = "vulkan" ] && [ "$HAS_VK" = "0" ] && warn "没检测到 Vulkan 运行时（可能要装 mesa-vulkan-drivers）"

# ------------------------------------------------------------ 2. 下载 llama.cpp
step 2 "准备 llama.cpp"
BIN_DIR="$ROOT/bin/$BACKEND"
SERVER_BIN="$BIN_DIR/llama-server"

BIN_READY=1
if [ -x "$SERVER_BIN" ]; then
  ok "已存在：$SERVER_BIN"
elif [ "$SKIP_DOWNLOAD" = "1" ]; then
  warn "按 --skip-download 跳过下载：$SERVER_BIN 不存在（稍后可重跑或手动放二进制）"
  BIN_READY=0
else
  # 下载这一段放进子 shell：里面的 die 只会结束子 shell，后面的「配置 / 单元 / 桌面入口」
  # 照常执行。旧版直接 die，网络不通时用户装完连桌面图标都没有（2026-12 实测）。
  (
  command -v jq >/dev/null && HAVE_JQ=1 || HAVE_JQ=0
  say "    查询最新版本…"
  # 资产规则两端共用：scripts/llama-assets.json
  ASSETS="$ROOT/scripts/llama-assets.json"
  [ -f "$ASSETS" ] || die "缺少 scripts/llama-assets.json（两个安装器共用的资产规则）"
  # 注意 heredoc 的结束符必须顶格（bash 规则），下面几行故意不缩进
  read -r API PAT AUX AUX_PAT < <(python3 - "$ASSETS" "$BACKEND" <<'PY'
import json, sys
data = json.load(open(sys.argv[1], encoding="utf-8"))
backend = sys.argv[2]
spec = (data.get("backends", {}).get("linux", {}) or {}).get(backend)
if not spec or not spec.get("pattern"):
    raise SystemExit(f"资产清单里没有 linux/{backend} 的规则")
aux = spec.get("aux") or "-"
aux_pat = (data.get("aux", {}).get(aux) or {}).get("pattern", "-") if aux != "-" else "-"
print(data["api"], spec["pattern"], aux, aux_pat)
PY
  ) || die "读取 scripts/llama-assets.json 失败"
  # release 元数据也走镜像：只镜像资产 URL 的话，被墙时脚本会在查版本这一步静默中止
  API_URL="${LLAMA_API:-$API}"
  if [ -z "${LLAMA_API:-}" ] && [ "$MIRROR_FIRST" = "1" ] && [ -n "$MIRROR" ]; then
    API_URL="${MIRROR%/}/$API"
  fi
  JSON="$( [ "$DRY" = "1" ] && echo '' || curl -fsSL --max-time 40 -H 'User-Agent: llama-local-setup' "$API_URL" )" \
    || die "查询版本失败：$API_URL（可用 LLAMA_API=... 指定镜像）"

  if [ "$DRY" = "1" ]; then
    say "    （dry-run：跳过下载）"
  else
    # PAT 已由上面的 llama-assets.json 读出（不再在这里硬编码）

    read -r TAG URL DIGEST < <(python3 - "$JSON" "$PAT" <<'PY'
import json, re, sys
data = json.loads(sys.argv[1]); pat = sys.argv[2]
for rel in data:
    for a in rel.get("assets", []):
        if re.search(pat, a["name"]):
            digest = (a.get("digest") or "").split(":", 1)[-1]
            print(rel["tag_name"], a["browser_download_url"], digest or "-")
            raise SystemExit
raise SystemExit(0)
PY
) || true
    [ -n "${TAG:-}" ] || die "近 15 个版本里没有 Linux $BACKEND 包，试试 --backend vulkan 或 cpu"
    say "    版本 $TAG"

    mkdir -p "$BIN_DIR"
    TMP="$(mktemp -d)"
# 任何退出路径（校验失败、下载失败、解压失败）都要清掉那几百 MB 的临时目录
trap 'rm -rf "$TMP"' EXIT INT TERM
    fetch() {
      local url="$1" out="$2" p
      local order=("$MIRROR" "")
      [ "$MIRROR_FIRST" = "1" ] || order=("" "$MIRROR")
      for p in "${order[@]}"; do
        local u="$url"; [ -n "$p" ] && u="${p%/}/$url"
        say "    下载 $(basename "$out")（${p:-直连}）…"
        if curl -fL --max-time 1800 -o "$out" "$u"; then return 0; fi
      done
      return 1
    }
    # 校验下载到的包：优先用 GitHub API 的 digest，其次用仓库里的 pin 表
    HASH_PIN="$SCRIPT_DIR/llama-bin-hashes.txt"
    verify() {
      local file="$1" name="$2" digest="${3:--}" expected actual pin
      actual="$(sha256sum "$file" | awk '{print $1}')"
      expected=""
      [ "$digest" != "-" ] && expected="$digest"
      # pin 表里同名的行（作为交叉校验/离线兜底）
      if [ -f "$HASH_PIN" ]; then
        pin="$(awk -v n="$name" '$1 == n { print $2; exit }' "$HASH_PIN")"
        [ -n "$pin" ] || pin=""
      else
        pin=""
      fi
      if [ -n "$expected" ] && [ "$actual" != "$expected" ]; then
        die "SHA-256 不匹配（API 声明 $expected，实际 $actual）：$name —— 下载可能被篡改，已中止"
      fi
      if [ -n "$pin" ] && [ "$actual" != "$pin" ]; then
        die "SHA-256 与仓库白名单不一致（白名单 $pin，实际 $actual）：$name"
      fi
      if [ -n "$expected" ] || [ -n "$pin" ]; then
        ok "SHA-256 校验通过（$name）"
      else
        warn "白名单里没有 $name，无法校验完整性"
        warn "  实际 sha256: $actual"
        warn "  确认可信后把这一行加进 scripts/llama-bin-hashes.txt："
        warn "  $name   $actual"
      fi
    }

    fetch "$URL" "$TMP/llama.tar.gz" || die "下载失败"
    verify "$TMP/llama.tar.gz" "$(basename "$URL")" "${DIGEST:--}"
    say "    解压…"
    tar -xzf "$TMP/llama.tar.gz" -C "$BIN_DIR" --strip-components=1 2>/dev/null \
      || tar -xzf "$TMP/llama.tar.gz" -C "$BIN_DIR"

    # 需要额外运行库的后端（目前是 linux/cuda 的 cudart）：正则来自 llama-assets.json
    if [ "$AUX" != "-" ] && [ "$AUX_PAT" != "-" ]; then
      CU_URL="$(python3 - "$JSON" "$AUX_PAT" <<'PY'
import json, re, sys
pat = sys.argv[2]
for rel in json.loads(sys.argv[1]):
    for a in rel.get("assets", []):
        if re.search(pat, a["name"]):
            print(a["browser_download_url"]); raise SystemExit
PY
)"
      if [ -n "$CU_URL" ]; then
        fetch "$CU_URL" "$TMP/cudart.tar.gz" || die "cudart 下载失败"
        verify "$TMP/cudart.tar.gz" "$(basename "$CU_URL")" "-"
        mkdir -p "$TMP/cudart"
        tar -xzf "$TMP/cudart.tar.gz" -C "$TMP/cudart"
        find "$TMP/cudart" -maxdepth 3 -name '*.so*' -exec cp -a {} "$BIN_DIR"/ \;
      else
        warn "没找到 $AUX 包，$BACKEND 后端可能缺少运行库"
      fi
    fi

    chmod +x "$BIN_DIR"/llama-* 2>/dev/null || true
    [ -x "$SERVER_BIN" ] || die "解压后没找到 llama-server，检查 bin/$BACKEND 内容"
    ok "$("$SERVER_BIN" --version 2>&1 | head -n1)"
  fi
  ) || {
    warn "llama.cpp 没准备好（原因见上面的报错）"
    warn "  配置、systemd 单元与桌面入口仍然会装好；恢复网络后重跑本脚本即可补齐二进制"
    BIN_READY=0
  }
fi

# ------------------------------------------------------------ 3. 配置
step 3 "生成配置"
CONF="$ROOT/scripts/llama.conf.ini"
if [ -f "$CONF" ]; then
  ok "已存在，保留不动：scripts/llama.conf.ini"
else
  SRC="$ROOT/scripts/llama.conf.example.ini"
  [ -f "$SRC" ] || die "缺少 scripts/llama.conf.example.ini"
  if [ "$DRY" = "1" ]; then
    say "    （dry-run：将生成 scripts/llama.conf.ini）"
  else
    sed -e 's#models\\#models/#g' \
        -e "s#^workspace .*#workspace  = $HOME/llama-workspace#" \
        -e "s#^backend .*#backend      = $BACKEND#" \
        "$SRC" > "$CONF"
    mkdir -p "$HOME/llama-workspace"
    ok "已生成 scripts/llama.conf.ini（workspace = ~/llama-workspace）"
  fi
fi
mkdir -p "$ROOT/models"
GGUF_COUNT=$(find "$ROOT/models" -maxdepth 1 -name '*.gguf' 2>/dev/null | wc -l | tr -d ' ')
if [ "$GGUF_COUNT" = "0" ]; then
  warn "models/ 里还没有 .gguf，放一个模型进去（配置里 [model] 指向它）"
else
  ok "已发现 $GGUF_COUNT 个 gguf"
fi

# ------------------------------------------------------------ 4. 服务与入口
if [ "$INSTALL_SERVICE" = "1" ] && [ "$DRY" = "0" ]; then
  step 4 "安装 systemd 用户服务与桌面入口"

  UNIT_DIR="$HOME/.config/systemd/user"
  mkdir -p "$UNIT_DIR"
  # 旧名字迁移（2026-12 改名）：单元 llama-server → tlh-server。
  # 不迁移的话，旧单元会一直 enabled 并指向旧路径，和新单元抢 8080。
  if [ -f "$UNIT_DIR/llama-server.service" ]; then
    say "    迁移旧单元：llama-server → tlh-server"
    if command -v systemctl >/dev/null 2>&1; then
      systemctl --user stop llama-server 2>/dev/null || true
      systemctl --user disable llama-server 2>/dev/null || true
    fi
    rm -f "$UNIT_DIR/llama-server.service"
  fi
  sed -e "s#%h/llama-local#$ROOT#g" -e "s#%BACKEND%#$BACKEND#g" \
      "$ROOT/scripts/tlh-server.service" > "$UNIT_DIR/tlh-server.service"
  ok "已写入 $UNIT_DIR/tlh-server.service"

  if command -v systemctl >/dev/null 2>&1; then
    systemctl --user daemon-reload 2>/dev/null || warn "daemon-reload 失败（可能不是 systemd 会话）"
    say "    启用服务（开机自启）…"
    systemctl --user enable tlh-server 2>/dev/null && ok "已 enable" || warn "enable 失败"
    say "    提示：若想不登录也运行，执行  sudo loginctl enable-linger $USER"
  else
    warn "没有 systemctl，跳过服务安装"
  fi

  DESK_DIR="$HOME/.local/share/applications"
  mkdir -p "$DESK_DIR"
  rm -f "$DESK_DIR/llama-local.desktop"   # 旧入口，留着菜单里会出现两条
  chmod +x "$ROOT/scripts/open-tlh.sh" 2>/dev/null || true
  sed -e "s#@ROOT@#$ROOT#g" -e "s#%#\\\\%#g" \
      "$ROOT/scripts/tlh.desktop" > "$DESK_DIR/tlh.desktop"
  chmod +x "$DESK_DIR/tlh.desktop" 2>/dev/null || true
  ok "已写入 $DESK_DIR/tlh.desktop"

  # 桌面图标：GNOME 不把 applications 目录里的条目放到桌面，得单独拷一份。
  # 入口脚本自己判断原生壳能不能跑，跑不了会退回浏览器（见 scripts/open-tlh.sh）。
  DESKTOP_DIR="$(xdg-user-dir DESKTOP 2>/dev/null || true)"
  [ -n "$DESKTOP_DIR" ] || DESKTOP_DIR="$HOME/Desktop"
  # 有些桌面默认没有 ~/Desktop；不创建的话图标会被静默跳过（用户反馈“没有图标”）
  if [ -n "$DESKTOP_DIR" ]; then
    mkdir -p "$DESKTOP_DIR"
    rm -f "$DESKTOP_DIR/llama-local.desktop"
    cp -f "$DESK_DIR/tlh.desktop" "$DESKTOP_DIR/tlh.desktop"
    chmod +x "$DESKTOP_DIR/tlh.desktop"
    # GNOME 需要 trusted 标记才能双击运行；失败不影响菜单入口
    gio set "$DESKTOP_DIR/tlh.desktop" metadata::trusted true 2>/dev/null || true
    ok "已放到桌面：$DESKTOP_DIR/tlh.desktop（首次双击若提示，选「允许启动」）"
  fi
  command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database "$DESK_DIR" 2>/dev/null || true
fi

cat <<EOF

安装完成。

  放模型：    把 .gguf 放进 $ROOT/models，改 $CONF 的 [model]
  起服务：    $ROOT/scripts/start-llama.sh
              （或用 systemd：systemctl --user start tlh-server）
  开界面：    $ROOT/scripts/open-panel.sh
              （或从桌面 / 应用菜单点「TL Harness」：有原生壳就开壳，没有就用浏览器）
  看状态：    $ROOT/scripts/start-llama.sh --status
EOF

# 二进制没装好时仍然把服务与入口装完，最后用非零退出码提示「还差一步」
if [ "$BIN_READY" = "0" ]; then
  echo
  warn "还没装 llama.cpp 二进制：$SERVER_BIN 不存在"
  warn "  放好二进制后重跑本脚本（或 $0 --skip-download 只补服务与入口）"
  exit 2
fi
