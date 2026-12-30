@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo [ERROR] Python venv not found: .venv\Scripts\python.exe
  echo Create the venv and install dependencies first.
  pause
  exit /b 1
)
echo Starting CS2 Demo 2D Viewer...
echo Open http://127.0.0.1:5000 in your browser.
echo Drop a .dem or .zip file to start. Press Ctrl+C to stop.
".venv\Scripts\python.exe" "app\server.py"
pause
