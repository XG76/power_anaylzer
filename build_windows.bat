@echo off
cd /d "%~dp0"

if not exist .venv\Scripts\python.exe (
    echo Creating Python virtual environment...
    py -3 -m venv .venv
    if errorlevel 1 goto :failed
)

echo Installing dependencies from Tsinghua mirror...
.venv\Scripts\python.exe -m pip install -i https://pypi.tuna.tsinghua.edu.cn/simple --only-binary=:all: -r requirements.txt "pyinstaller>=6,<7"
if errorlevel 1 goto :failed

echo Building Windows executable...
.venv\Scripts\python.exe -m PyInstaller --noconfirm --onefile --name kaco-power-analyzer --add-data "app.py;." --hidden-import app --collect-all streamlit --collect-all plotly packaged_app.py
if errorlevel 1 goto :failed
if not exist dist\kaco-power-analyzer.exe goto :failed

echo.
echo Build complete: %CD%\dist\kaco-power-analyzer.exe
echo Run it with: dist\kaco-power-analyzer.exe
exit /b 0

:failed
echo Build failed. Review the error above.
exit /b 1
