@echo off
setlocal
cd /d "%~dp0"
echo Restoring the files saved before the last applied update...
if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" rollback.py
) else (
  python rollback.py
)
echo.
pause
