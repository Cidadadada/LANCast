@echo off
chcp 65001 >nul
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
  echo [1/2] Creating virtual environment...
  python -m venv .venv
  if errorlevel 1 goto :fail
)

echo [2/2] Checking dependencies...
.venv\Scripts\python.exe -m pip install --disable-pip-version-check -q -r requirements.txt
if errorlevel 1 goto :fail

echo.
echo Sender starting. Control panel will open at http://localhost:42104
echo Keep this window open. Press Ctrl+C to stop.
echo.

start "" http://localhost:42104
.venv\Scripts\python.exe -m sender.main
pause
exit /b 0

:fail
echo.
echo Setup failed. Please install Python 3.10+ and run this script again.
pause
exit /b 1
