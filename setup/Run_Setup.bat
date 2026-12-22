@echo off
setlocal
net session >nul 2>&1
if %errorlevel% neq 0 (
    powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
    exit /b
)
cd /d "%~dp0"
echo ============================================================
echo   EffectSystem / ControlGUI One-Shot PC Setup (Admin)
echo ============================================================
echo.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0setup_pc.ps1"
echo.
echo Done. Press any key to close...
pause >nul
