#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

PYTHON_BIN="${PYTHON_BIN:-python3}"
if ! command -v "$PYTHON_BIN" >/dev/null 2>&1; then
    PYTHON_BIN="python"
fi

NEED_SETUP=0
if [ ! -f ".venv/bin/python" ]; then
    NEED_SETUP=1
else
    if ! .venv/bin/python -c "import sys, google.genai, pymupdf, rapidfuzz, typer" >/dev/null 2>&1; then
        echo "[WARN] 기존 .venv가 다른 PC 경로를 참조하거나 손상되어 재생성합니다..."
        rm -rf ".venv"
        NEED_SETUP=1
    fi
fi

if [ "$NEED_SETUP" -eq 1 ]; then
    echo "[INFO] 현재 PC에 맞는 Python 가상환경(.venv)을 생성하고 패키지를 설치합니다..."
    "$PYTHON_BIN" -m venv .venv
    .venv/bin/python -m pip install --upgrade pip
    .venv/bin/pip install -r requirements.txt
fi

if [ ! -f ".env" ]; then
    echo "[WARN] .env 파일이 없습니다. './run.sh --setup'을 먼저 실행해 초기 폴더와 .env를 생성하세요."
fi

export PYTHONUTF8=1
exec .venv/bin/python main.py "$@"
