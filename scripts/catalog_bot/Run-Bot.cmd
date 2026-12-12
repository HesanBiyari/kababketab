@echo off
setlocal
chcp 65001 >nul
pushd "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    python -m venv .venv
    if errorlevel 1 goto failed
)
if not exist ".venv\dependencies-ready" (
    ".venv\Scripts\python.exe" -m pip install -r requirements.txt
    if errorlevel 1 goto failed
    type nul > ".venv\dependencies-ready"
)
".venv\Scripts\python.exe" -X utf8 kababketab_bot.py %*
if errorlevel 1 goto failed
goto end
:failed
echo Setup or execution failed. Install Python 3.11+ and check your Internet connection.
:end
popd
pause
