@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"

REM Edit PLAYER and KEYS below before recording.
REM KEYS order MUST be: [Air-Alt Air-Main Ground-Main Ground-Alt]
REM Example (2-key F=air, J=ground): E F J I
set PLAYER=friend
set KEYS=W D ; [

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

echo ========================================================
echo Player: %PLAYER%
echo Keys [Air-Alt, Air-Main, Ground-Main, Ground-Alt]: %KEYS%
echo ========================================================
"%PY%" record_musedash.py --keys %KEYS% --player "%PLAYER%" --start-paused
pause
