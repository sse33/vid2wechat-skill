#!/usr/bin/env bash
# Vid2WeChat 跨工具便携 Skill 自举启动脚本
# 作用：自动管理隔离 Python .venv（零宿主机污染），确保在 Codex / Claude Code / Antigravity / Cursor 中即插即用。

set -euo pipefail

# 解析真实脚本目录（兼容软链接安装）
SOURCE="${BASH_SOURCE[0]}"
while [ -L "$SOURCE" ]; do
  DIR="$(cd -P "$(dirname "$SOURCE")" >/dev/null 2>&1 && pwd)"
  SOURCE="$(readlink "$SOURCE")"
  [[ "$SOURCE" != /* ]] && SOURCE="$DIR/$SOURCE"
done
SCRIPT_DIR="$(cd -P "$(dirname "$SOURCE")" >/dev/null 2>&1 && pwd)"
REQ_FILE="$SCRIPT_DIR/requirements.txt"

# 默认将隔离 venv 放在用户缓存目录，保证 Skill 目录自身保持干净且升级覆盖无需重装依赖
VENV_DIR="${VID2WECHAT_VENV_DIR:-${XDG_CACHE_HOME:-$HOME/.cache}/vid2wechat-skill-venv}"
VENV_PY="$VENV_DIR/bin/python"
STAMP_FILE="$VENV_DIR/.req_stamp"

if [ ! -x "$VENV_PY" ]; then
  mkdir -p "$(dirname "$VENV_DIR")"
  if command -v uv >/dev/null 2>&1; then
    uv venv --quiet "$VENV_DIR" 1>&2
  elif command -v python3 >/dev/null 2>&1; then
    python3 -m venv "$VENV_DIR" 1>&2
  else
    echo "[ERROR] 未找到 uv 或 python3（需要 Python >= 3.10）。请先安装 Python 3.10+ 或 uv。" >&2
    exit 1
  fi
fi

# 检查依赖指纹，仅在首次安装或 requirements.txt 变更时安装 yt-dlp
REQ_HASH="$(cat "$REQ_FILE" | tr -d '[:space:]')"
CUR_HASH=""
if [ -f "$STAMP_FILE" ]; then
  CUR_HASH="$(cat "$STAMP_FILE")"
fi

if [ "$REQ_HASH" != "$CUR_HASH" ]; then
  if "$VENV_PY" -c "import yt_dlp" >/dev/null 2>&1; then
    :
  else
    echo "[Vid2WeChat Skill] 首次初始化隔离环境依赖（仅需一次）..." >&2
    if command -v uv >/dev/null 2>&1; then
      uv pip install --quiet --python "$VENV_PY" -r "$REQ_FILE" 1>&2
    else
      "$VENV_PY" -m pip install --quiet --upgrade pip 1>&2 || true
      "$VENV_PY" -m pip install --quiet -r "$REQ_FILE" 1>&2
    fi
    printf '%s' "$REQ_HASH" > "$STAMP_FILE"
  fi
fi

exec "$VENV_PY" "$SCRIPT_DIR/vid2wechat_entry.py" "$@"
