@echo off
setlocal EnableExtensions
cd /d "%~dp0"
title My AI Agent - Installation

echo ========================================
echo       My AI Agent - Installation 0.33.0
echo ========================================
echo.

set "PYTHON_CMD="
where py >nul 2>nul
if not errorlevel 1 (
  py -3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3,11) else 1)" >nul 2>nul
  if not errorlevel 1 set "PYTHON_CMD=py -3"
)
if not defined PYTHON_CMD (
  where python >nul 2>nul
  if not errorlevel 1 (
    python -c "import sys; raise SystemExit(0 if sys.version_info >= (3,11) else 1)" >nul 2>nul
    if not errorlevel 1 set "PYTHON_CMD=python"
  )
)
if not defined PYTHON_CMD (
  echo Python 3.11 or newer was not found.
  echo Install Python from https://www.python.org/downloads/windows/
  goto failed
)

if not exist ".venv\Scripts\python.exe" (
  echo Creating virtual environment...
  %PYTHON_CMD% -m venv .venv
  if errorlevel 1 goto failed
) else (
  echo Existing virtual environment found; reusing it.
)

set "PIP_DISABLE_PIP_VERSION_CHECK=1"
echo.
echo Installing or updating the lean runtime dependencies...
echo Index: https://pypi.org/simple
echo Existing packages are reused; pip downloads only missing or newer requirements.
echo.
".venv\Scripts\python.exe" -m pip install --retries 2 --timeout 20 --index-url https://pypi.org/simple -r requirements.txt
if errorlevel 1 goto network_failed

echo.
echo Verifying installed packages...
".venv\Scripts\python.exe" -c "import PySide6, keyring, psutil, markdown_it, matplotlib, pydantic" 
if errorlevel 1 (
  echo A required package could not be imported after installation.
  goto failed
)

echo.
echo Installation completed successfully.
echo If you are upgrading from an older version, your settings, API keys, workspace and chat history are kept.
echo Your Windows Credential Manager entries and workspace data are kept outside this folder.
echo Now double-click START_AGENT.bat to open the desktop app.
pause
exit /b 0

:network_failed
echo.
echo Dependency installation failed.
echo Review the pip error above.
echo If it says "No space left on device" or Errno 28, free disk space and retry.
echo This release uses PySide6-Essentials and avoids optional WebEngine/PDF/Addons packages.
goto failed

:failed
echo.
echo Installation failed. Read the error messages above.
pause
exit /b 1
