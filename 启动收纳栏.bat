@echo off
setlocal
cd /d "%~dp0"

set "DOCK_PYTHONW=%HAKIMI_DOCK_PYTHONW%"
if not defined DOCK_PYTHONW if exist "%~dp0.venv\Scripts\pythonw.exe" set "DOCK_PYTHONW=%~dp0.venv\Scripts\pythonw.exe"
if not defined DOCK_PYTHONW for %%I in (pythonw.exe) do set "DOCK_PYTHONW=%%~$PATH:I"
if not defined DOCK_PYTHONW goto unavailable
if not exist "%DOCK_PYTHONW%" goto unavailable

start "" "%DOCK_PYTHONW%" "%~dp0main.py"
exit /b %errorlevel%

:unavailable
echo Pythonw.exe was not found. Activate the dock environment or set HAKIMI_DOCK_PYTHONW.
pause
exit /b 1
