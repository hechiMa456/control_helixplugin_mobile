@echo off
setlocal
net session >nul 2>&1
if %errorlevel% neq 0 (
    powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
    exit /b
)
cd /d "%~dp0"
echo ============================================================
echo   Cleanup USB Power-Management Registry Values (Admin)
echo ============================================================
echo.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0cleanup_usb_power_reg.ps1"
echo.
echo Done. Press any key to close...
pause >nul
