@echo off
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo Cannot find .venv\Scripts\python.exe.
    echo Run the setup steps in README.md first.
    pause
    exit /b 1
)

echo Starting QQQ Pilot bot (PAPER ONLY) and dashboard...
echo Close the two new windows to stop them. Use runtime\STOP for an emergency pause.

start "QQQ Pilot - Bot (PAPER ONLY)" /D "%~dp0" cmd /k ".venv\Scripts\python.exe -m bot run"
start "QQQ Pilot - Dashboard" /D "%~dp0" cmd /k ".venv\Scripts\python.exe -m uvicorn web.app:create_app --factory --host 127.0.0.1 --port 8000"

timeout /t 3 /nobreak >nul
start "" "http://127.0.0.1:8000"
