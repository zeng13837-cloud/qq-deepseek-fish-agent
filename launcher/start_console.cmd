@echo off
chcp 65001 >nul
setlocal
set "LAUNCHER_DIR=%~dp0"
set "PROJECT_ROOT=%LAUNCHER_DIR%.."
set "PYW_EXE=%PROJECT_ROOT%\backend\.venv\Scripts\pythonw.exe"
set "PY_EXE=%PROJECT_ROOT%\backend\.venv\Scripts\python.exe"
set "CONSOLE_PY=%LAUNCHER_DIR%console_app.py"
if not exist "%PYW_EXE%" (
    echo [ERROR] Pythonw not found: %PYW_EXE%
    pause
    exit /b 1
)
if not exist "%CONSOLE_PY%" (
    echo [ERROR] Console script not found: %CONSOLE_PY%
    pause
    exit /b 1
)
start "" "%PYW_EXE%" "%CONSOLE_PY%"
endlocal
