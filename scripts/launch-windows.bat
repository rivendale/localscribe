@echo off
setlocal
cd /d "%~dp0\.."

set "HOST=127.0.0.1"
set "PORT=8768"
if not defined LOCALSCRIBE_VAULT_DIR set "LOCALSCRIBE_VAULT_DIR=%USERPROFILE%\localscribe-vault"

where py >nul 2>nul
if %errorlevel%==0 (
  set "SYS_PY=py -3"
) else (
  set "SYS_PY=python"
)

if not exist ".venv\Scripts\python.exe" (
  echo Creating local virtual environment in .venv ...
  %SYS_PY% -m venv .venv
  if errorlevel 1 (
    echo Failed to create .venv. Make sure Python 3.11+ is installed.
    pause
    exit /b 1
  )
)

".venv\Scripts\python.exe" -c "import localscribe" >nul 2>nul
if errorlevel 1 (
  echo Installing LocalScribe into .venv ...
  ".venv\Scripts\python.exe" -m pip install -e .
  if errorlevel 1 (
    echo Installation failed. Check your Python/pip environment.
    pause
    exit /b 1
  )
)

echo.
echo Starting LocalScribe on http://%HOST%:%PORT%
echo Vault folder: %LOCALSCRIBE_VAULT_DIR%
echo Press Ctrl+C to stop.
echo.
start "" "http://%HOST%:%PORT%"
".venv\Scripts\python.exe" -m localscribe.cli serve --host %HOST% --port %PORT%
endlocal
