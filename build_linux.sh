#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$(realpath "$0")")"

build_venv="${BUILD_VENV:-$PWD/.venv}"
if [[ ! -x "$build_venv/bin/python" ]]; then
    "${PYTHON_BIN:-python3}" -m venv "$build_venv"
fi

"$build_venv/bin/python" -m pip install -i https://pypi.tuna.tsinghua.edu.cn/simple --only-binary=:all: \
    -r requirements.txt 'pyinstaller>=6,<7'

"$build_venv/bin/python" -m PyInstaller --noconfirm --onefile \
    --name kaco-power-analyzer \
    --add-data 'app.py:.' \
    --hidden-import app \
    --collect-all streamlit \
    --collect-all plotly \
    packaged_app.py

echo "打包完成：$PWD/dist/kaco-power-analyzer"
