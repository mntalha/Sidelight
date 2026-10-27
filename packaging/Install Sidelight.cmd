@echo off
rem Double-click to install (or update) Sidelight for you. No administrator rights needed.
rem Programs run by full path, so nothing in this folder (or in Downloads) can stand in for them.
set NoDefaultCurrentDirectoryInExePath=1
if not exist "%~dp0app\Sidelight.exe" (
    echo Extract the whole zip first ^(right-click it, then Extract All^), then run Install Sidelight from the extracted folder.
    pause
    exit /b 1
)
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1"
if errorlevel 1 (
    echo.
    echo Installing Sidelight didn't work: see the message above.
    pause
)
