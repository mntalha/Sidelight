@echo off
rem Double-click to remove Sidelight. Your settings in %APPDATA%\Sidelight are kept.
rem Programs run by full path from System32, so nothing in the current folder can stand in for them.
set NoDefaultCurrentDirectoryInExePath=1
set "script=%~dp0uninstall.ps1"
rem Outside the app folder, so this window doesn't keep the folder in use while it's deleted.
cd /d "%SystemRoot%\System32"
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -ExecutionPolicy Bypass -File "%script%"
pause
