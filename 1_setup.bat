@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"

set "SYS_PY="
python -c "import sys, venv" >nul 2>nul
if not errorlevel 1 set "SYS_PY=python"
if "%SYS_PY%"=="" (
    py -3 -c "import sys, venv" >nul 2>nul
    if not errorlevel 1 set "SYS_PY=py -3"
)
if "%SYS_PY%"=="" (
    echo [ERROR] Python 3.10+ with venv not found. Install Python from python.org and check "Add Python to PATH".
    pause
    exit /b 1
)

if not exist ".venv_rec\Scripts\python.exe" (
    echo [1/3] Creating lightweight .venv_rec environment...
    %SYS_PY% -m venv .venv_rec
)
if not exist ".venv_rec\Scripts\python.exe" (
    echo [ERROR] Failed to create .venv_rec.
    pause
    exit /b 1
)

echo [2/3] Installing mss and pillow...
".venv_rec\Scripts\python.exe" -m pip install --disable-pip-version-check --retries 2 --timeout 15 -r requirements.txt
if errorlevel 1 (
    echo [WARN] Default PyPI failed, retrying via Tsinghua mirror...
    ".venv_rec\Scripts\python.exe" -m pip install --disable-pip-version-check --retries 2 --timeout 15 -i https://pypi.tuna.tsinghua.edu.cn/simple --trusted-host pypi.tuna.tsinghua.edu.cn -r requirements.txt
)

echo [3/3] Verifying installation...
".venv_rec\Scripts\python.exe" -c "import mss, PIL; print('[OK] Verified mss + pillow:', mss.__version__)"
if errorlevel 1 (
    echo [ERROR] Dependency verification failed. Delete .venv_rec and retry with network enabled.
    pause
    exit /b 1
)

echo.
echo [OK] Setup finished cleanly! Next run 2_preview_roi.bat or 3_start_record.bat.
pause
