#!/bin/bash
# 深空数能 · Kimi K3.1 专项与协议缓存一键测试启动器（macOS：双击运行）
# 首次运行若提示“无法验证开发者”：右键本文件 → 打开；或在终端执行
#   xattr -d com.apple.quarantine 启动测试.command

cd "$(dirname "$0")" || exit 1

PY_VER="${LAUNCHER_PY:-3.12}"   # uv 使用的 Python 版本（可用环境变量 LAUNCHER_PY 覆盖）
UV=""
INTERACTIVE=1
if [ $# -gt 0 ]; then
  INTERACTIVE=0
fi

find_uv() {
  if command -v uv >/dev/null 2>&1; then UV="$(command -v uv)"; return 0; fi
  for c in "$HOME/.local/bin/uv" "$HOME/.cargo/bin/uv" "/opt/homebrew/bin/uv" "/usr/local/bin/uv"; do
    if [ -x "$c" ]; then UV="$c"; return 0; fi
  done
  return 1
}

finish() {
  local code="${1:-0}"
  if [ "$INTERACTIVE" -eq 1 ]; then
    echo
    echo "启动器已结束，可以关闭此窗口。"
    read -r -p "按回车键关闭..." _
  fi
  exit "$code"
}

echo "================================================================"
echo " 深空数能 · Kimi K3.1 专项与协议缓存一键测试启动器"
echo " 目录：$(cd ../.. && pwd)"
echo "================================================================"

if ! find_uv; then
  if [ "$INTERACTIVE" -eq 1 ]; then
    echo "未找到 uv（Python 环境管理工具）。"
    read -r -p "是否现在用官方脚本安装 uv？[Y/n] " ans
    case "$ans" in
      n|N|no|NO|No) ;;
      *)
        curl -LsSf https://astral.sh/uv/install.sh | sh
        find_uv || echo "uv 安装后仍未找到，改用本机 Python。"
        ;;
    esac
  fi
fi

if [ -n "$UV" ]; then
  echo "使用 uv：${UV}（首次运行会自动准备 Python ${PY_VER} 与依赖 httpx/pyyaml，请稍候）"
  "$UV" run --no-project --python "$PY_VER" \
    --with httpx --with pyyaml \
    python launcher.py "$@"
  finish $?
fi

# ---- 兜底：本机 python3 + pip ----
PY=""
if [ -x ".venv/bin/python" ]; then
  PY=".venv/bin/python"
else
  for c in python3 /opt/homebrew/bin/python3 /usr/local/bin/python3 /usr/bin/python3; do
    if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' >/dev/null 2>&1; then
      PY="$(command -v "$c")"
      break
    fi
  done
fi
if [ -z "$PY" ]; then
  echo "未找到 Python 3.9 及以上版本。请安装 uv（推荐）或从 https://www.python.org 安装 Python 后重试。"
  finish 1
fi
echo "使用本机 Python：$PY"
if ! "$PY" -c 'import httpx, yaml' >/dev/null 2>&1; then
  echo "正在安装依赖：pip install --user -r requirements.txt"
  if ! "$PY" -m pip install --user -r requirements.txt; then
    echo "pip --user 不可用，改为在本文件夹创建虚拟环境 .venv ..."
    if "$PY" -m venv .venv && .venv/bin/python -m pip install -r requirements.txt; then
      PY=".venv/bin/python"
    else
      echo "依赖安装失败，请检查网络后重试。"
      finish 1
    fi
  fi
fi
"$PY" launcher.py "$@"
finish $?
