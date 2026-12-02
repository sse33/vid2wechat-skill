#!/usr/bin/env bash
# Vid2WeChat 便携 Skill 内置一键安装与自动初始化脚本（可随压缩包独立运行，无需原代码仓库）
#
# 用法：
#   bash scripts/install.sh                      # 自动探测本机已装 AI 工具（Claude/Codex/Antigravity/Cursor）并全部安装 + 自动建配置
#   bash scripts/install.sh --target claude      # 仅安装到 Claude Code (~/.claude/skills/vid2wechat)
#   bash scripts/install.sh --target codex       # 仅安装到 Codex / 通用标准目录 (~/.agents/skills/vid2wechat)
#   bash scripts/install.sh --target antigravity # 仅安装到 Antigravity (~/.gemini/antigravity/skills/vid2wechat)
#   bash scripts/install.sh --target cursor      # 仅安装到 Cursor (~/.cursor/skills/vid2wechat)
#   bash scripts/install.sh --target all         # 强制安装到全部 4 个工具目录
#   bash scripts/install.sh --target /any/path   # 安装到自定义目标目录
#   可选：--mode copy|symlink（默认 copy）  --skip-doctor（安装后跳过环境自检）

set -euo pipefail

# 解析当前 Skill 包根目录（兼容软链接调用）
SOURCE="${BASH_SOURCE[0]}"
while [ -L "$SOURCE" ]; do
  DIR="$(cd -P "$(dirname "$SOURCE")" >/dev/null 2>&1 && pwd)"
  SOURCE="$(readlink "$SOURCE")"
  [[ "$SOURCE" != /* ]] && SOURCE="$DIR/$SOURCE"
done
SCRIPT_DIR="$(cd -P "$(dirname "$SOURCE")" >/dev/null 2>&1 && pwd)"
SKILL_SRC="$(cd -P "$SCRIPT_DIR/.." >/dev/null 2>&1 && pwd)"

TARGET="auto"
MODE="copy"
SKIP_DOCTOR="0"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --target|-t)
      TARGET="${2:-auto}"
      shift 2
      ;;
    --mode|-m)
      MODE="${2:-copy}"
      shift 2
      ;;
    --skip-doctor)
      SKIP_DOCTOR="1"
      shift 1
      ;;
    -h|--help)
      sed -n '2,13p' "$0"
      exit 0
      ;;
    *)
      echo "未知参数: $1" >&2
      exit 1
      ;;
  esac
done

FIRST_INSTALLED=""

install_one() {
  local dest="$1"
  local dest_parent
  dest_parent="$(dirname "$dest")"
  mkdir -p "$dest_parent"

  # 防止源目录与目标目录相同导致误删
  local src_real dest_real
  src_real="$(cd -P "$SKILL_SRC" && pwd)"
  if [ -d "$dest" ] && [ ! -L "$dest" ]; then
    dest_real="$(cd -P "$dest" && pwd)"
    if [ "$src_real" = "$dest_real" ]; then
      echo "[OK] Skill 已位于目标目录，无需重复拷贝: $dest"
      if [ -z "$FIRST_INSTALLED" ]; then
        FIRST_INSTALLED="$dest"
      fi
      return 0
    fi
  fi

  if [ -L "$dest" ] || [ -e "$dest" ]; then
    rm -rf "$dest"
  fi

  if [ "$MODE" = "symlink" ]; then
    ln -s "$SKILL_SRC" "$dest"
    echo "[OK] 已软链接安装 Skill -> $dest"
  else
    cp -R "$SKILL_SRC" "$dest"
    chmod +x "$dest/scripts/run.sh" "$dest/scripts/install.sh"
    echo "[OK] 已独立安装 Skill -> $dest"
  fi
  if [ -z "$FIRST_INSTALLED" ]; then
    FIRST_INSTALLED="$dest"
  fi
}

auto_install_detected() {
  local matched=0
  if [ -d "$HOME/.claude" ]; then
    install_one "$HOME/.claude/skills/vid2wechat"
    matched=1
  fi
  if [ -d "$HOME/.agents" ] || [ -d "$HOME/.codex" ]; then
    install_one "$HOME/.agents/skills/vid2wechat"
    matched=1
  fi
  if [ -d "$HOME/.gemini/antigravity" ]; then
    install_one "$HOME/.gemini/antigravity/skills/vid2wechat"
    matched=1
  fi
  if [ -d "$HOME/.cursor" ]; then
    install_one "$HOME/.cursor/skills/vid2wechat"
    matched=1
  fi
  if [ "$matched" -eq 0 ]; then
    install_one "$HOME/.agents/skills/vid2wechat"
    install_one "$HOME/.claude/skills/vid2wechat"
  fi
}

case "$TARGET" in
  auto)
    auto_install_detected
    ;;
  claude)
    install_one "$HOME/.claude/skills/vid2wechat"
    ;;
  codex)
    install_one "$HOME/.agents/skills/vid2wechat"
    ;;
  antigravity)
    install_one "$HOME/.gemini/antigravity/skills/vid2wechat"
    ;;
  cursor)
    install_one "$HOME/.cursor/skills/vid2wechat"
    ;;
  all)
    install_one "$HOME/.claude/skills/vid2wechat"
    install_one "$HOME/.agents/skills/vid2wechat"
    install_one "$HOME/.gemini/antigravity/skills/vid2wechat"
    install_one "$HOME/.cursor/skills/vid2wechat"
    ;;
  *)
    install_one "$TARGET"
    ;;
esac

# 自动初始化全局配置目录与模板（已有配置绝不覆盖）
CONFIG_DIR="$HOME/.config/vid2wechat"
CONFIG_FILE="$CONFIG_DIR/.env"
if [ ! -f "$CONFIG_FILE" ] && [ -f "$SKILL_SRC/.env.example" ]; then
  mkdir -p "$CONFIG_DIR"
  cp "$SKILL_SRC/.env.example" "$CONFIG_FILE"
  chmod 600 "$CONFIG_FILE" || true
  echo "[OK] 已自动创建全局配置文件（chmod 600）-> $CONFIG_FILE"
elif [ -f "$CONFIG_FILE" ]; then
  echo "[OK] 已保留现有全局配置文件 -> $CONFIG_FILE"
fi

if [ "$SKIP_DOCTOR" = "0" ] && [ -n "$FIRST_INSTALLED" ]; then
  echo ""
  echo "正在运行环境自检 (doctor)..."
  bash "$FIRST_INSTALLED/scripts/run.sh" doctor || true
fi
