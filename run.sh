#!/usr/bin/env bash
# 启动 QPan金融终端（macOS / Linux）。第一次运行会自动创建虚拟环境并安装依赖。
#   ./run.sh           启动服务
#   ./run.sh test      运行测试
set -euo pipefail
cd "$(dirname "$0")"

MODE="run"
REQ="requirements.txt"
if [ "${1:-}" = "test" ]; then
  MODE="test"
  REQ="requirements-dev.txt"
  shift
fi

PYTHON_BIN="${PYTHON:-python3}"
if [ ! -x .venv/bin/python ]; then
  if ! command -v "$PYTHON_BIN" >/dev/null 2>&1; then
    echo "没有找到 $PYTHON_BIN。请先安装 Python 3.10 或更新的版本：https://www.python.org/downloads/" >&2
    exit 1
  fi
  if ! "$PYTHON_BIN" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)'; then
    echo "需要 Python 3.10 或更新的版本，当前是：$("$PYTHON_BIN" --version 2>&1)" >&2
    echo "装好新版本后可以这样指定：PYTHON=python3.12 ./run.sh" >&2
    exit 1
  fi
  echo "首次运行：创建虚拟环境（.venv）…"
  "$PYTHON_BIN" -m venv .venv
fi

# 依赖清单有变化（或还没装过）时才安装
STAMP=".venv/.installed-$MODE"
WANT="$(cat requirements.txt requirements-dev.txt | cksum)"
if [ ! -f "$STAMP" ] || [ "$(cat "$STAMP")" != "$WANT" ]; then
  echo "安装依赖（只在首次或依赖变化时进行，约 1~2 分钟）…"
  .venv/bin/python -m pip install --quiet --upgrade pip
  .venv/bin/python -m pip install --quiet -r "$REQ"
  echo "$WANT" > "$STAMP"
fi

if [ "$MODE" = "test" ]; then
  exec .venv/bin/python -m pytest tests -q "$@"
fi
exec .venv/bin/python -m stockagent "$@"
