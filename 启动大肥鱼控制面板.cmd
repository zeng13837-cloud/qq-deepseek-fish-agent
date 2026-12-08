@echo off
chcp 65001 >nul
setlocal
set "ROOT_DIR=%~dp0"
set "TARGET_CMD=%ROOT_DIR%launcher\start_console.cmd"
if not exist "%TARGET_CMD%" (
    echo [ERROR] Control panel script not found: %TARGET_CMD%
    pause
    exit /b 1
)
call "%TARGET_CMD%"
endlocal
