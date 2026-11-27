#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$(realpath "$0")")"

if [[ ! -x .venv/bin/python ]]; then
    "${PYTHON_BIN:-python3}" -m venv .venv
fi

.venv/bin/python -m pip install -i https://pypi.tuna.tsinghua.edu.cn/simple --only-binary=:all: -r requirements.txt
exec .venv/bin/python -m streamlit run app.py "$@"
