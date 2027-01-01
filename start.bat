@echo off
setlocal EnableExtensions
cd /d "%~dp0"

REM Double-click launcher for Windows cmd.
REM Creates .venv if missing, installs deps if needed, starts the web
REM console, and opens the local URL in the default browser.

where python >nul 2>&1
if errorlevel 1 (
  echo Python was not found on PATH. Install Python 3.12 and try again.
  pause
  exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
  echo Creating virtual environment...
  python -m venv .venv
  if errorlevel 1 (
    echo Failed to create .venv
    pause
    exit /b 1
  )
)

set "PY=.venv\Scripts\python.exe"

"%PY%" -c "import apagent, fastapi, uvicorn, dotenv" >nul 2>&1
if errorlevel 1 (
  echo Installing dependencies...
  "%PY%" -m pip install --upgrade pip
  if errorlevel 1 (
    echo pip upgrade failed
    pause
    exit /b 1
  )
  "%PY%" -m pip install -e ".[dev]"
  if errorlevel 1 (
    echo Dependency install failed
    pause
    exit /b 1
  )
)

if not exist ".env" (
  if exist ".env.example" (
    echo Creating .env from .env.example — add DEEPSEEK_API_KEY before live LLM calls.
    copy /Y ".env.example" ".env" >nul
  )
)

echo Starting web console at http://127.0.0.1:8000
start "" "http://127.0.0.1:8000"
"%PY%" -m uvicorn apagent.api.app:app --host 127.0.0.1 --port 8000
if errorlevel 1 (
  echo Server exited with an error.
  pause
  exit /b 1
)
endlocal
