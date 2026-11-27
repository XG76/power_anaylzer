@echo off
setlocal
cd /d "%~dp0"

python --version
python -c "import sys; sys.exit(0 if (3, 10) <= sys.version_info[:2] <= (3, 13) else 1)"
if errorlevel 1 goto :unsupported_python

if not exist .venv\Scripts\python.exe (
    echo Creating Python virtual environment...
    python -m venv .venv
    if errorlevel 1 goto :failed
)

.venv\Scripts\python.exe -c "import sys; sys.exit(0 if (3, 10) <= sys.version_info[:2] <= (3, 13) else 1)"
if errorlevel 1 goto :unsupported_venv
.venv\Scripts\python.exe --version

echo Installing dependencies from Tsinghua mirror...
.venv\Scripts\python.exe -m pip install -i https://pypi.tuna.tsinghua.edu.cn/simple --only-binary=:all: -r requirements.txt "pyinstaller>=6,<7"
if errorlevel 1 (
    echo Mirror install failed. Retrying with official PyPI...
    .venv\Scripts\python.exe -m pip install -i https://pypi.org/simple --only-binary=:all: -r requirements.txt "pyinstaller>=6,<7"
    if errorlevel 1 goto :failed
)

echo Building Windows executable...
.venv\Scripts\python.exe -m PyInstaller --noconfirm --onefile --name kaco-power-analyzer --add-data "app.py;." --hidden-import app --collect-all streamlit --collect-all plotly packaged_app.py
if errorlevel 1 goto :failed
if not exist dist\kaco-power-analyzer.exe goto :failed

echo.
echo Build complete: %CD%\dist\kaco-power-analyzer.exe
echo Run it with: dist\kaco-power-analyzer.exe
exit /b 0

:unsupported_python
echo Python on PATH must be version 3.10 through 3.13. The Windows workflow installs Python 3.11.
exit /b 1

:unsupported_venv
echo Existing .venv uses an unsupported Python version. Recreate it with Python 3.10 through 3.13.
exit /b 1

:failed
echo Build failed. Review the error above.
exit /b 1
