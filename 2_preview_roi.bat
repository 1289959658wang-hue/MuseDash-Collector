@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"

set "PY="
if exist ".venv_rec\Scripts\python.exe" set "PY=.venv_rec\Scripts\python.exe"
if "%PY%"=="" (
    python -c "import sys" >nul 2>nul
    if not errorlevel 1 set "PY=python"
)
if "%PY%"=="" (
    py -3 -c "import sys" >nul 2>nul
    if not errorlevel 1 set "PY=py -3"
)
if "%PY%"=="" (
    echo [ERROR] Python not found. Run 1_setup.bat first.
    pause
    exit /b 1
)

echo Switching in 2.5s... Please switch to Muse Dash gameplay screen now!
"%PY%" record_musedash.py --preview-roi --delay 2.5
echo.
echo Please inspect recordings\roi_preview_full.png and recordings\roi_preview_crop.png.
pause
