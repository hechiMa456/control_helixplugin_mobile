@echo off
setlocal
net session >nul 2>&1
if %errorlevel% neq 0 (
    powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
    exit /b
)
cd /d "%~dp0"
echo ============================================================
echo   Virtual Display Driver Setup (1440x1920 @ 60Hz Portrait)
echo ============================================================
echo.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0setup_vdd.ps1" -Width 1440 -Height 1920 -RefreshRate 60
echo.
echo Done. Press any key to close...
pause >nul
