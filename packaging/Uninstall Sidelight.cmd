@echo off
rem Double-click to remove Sidelight. Your settings in %APPDATA%\Sidelight are kept.
set "script=%~dp0uninstall.ps1"
rem Run from outside the app folder, so this window doesn't keep the folder in use while it's deleted.
cd /d "%TEMP%"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%script%"
pause
