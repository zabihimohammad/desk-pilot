@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\pythonw.exe" (
  echo My AI Agent is not installed yet.
  echo Please double-click install_windows.bat first.
  pause
  exit /b 1
)
set "PYTHONPATH=%~dp0src"
".venv\Scripts\pythonw.exe" launch.py
if errorlevel 1 (
  echo My AI Agent could not start. Check the startup log in %%LOCALAPPDATA%%\MyAIAgent\logs\startup.log
  pause
)
