# Removes the Sidelight in this folder (installed by install.ps1): the app, its shortcuts and its entry in
# Settings > Apps. Settings in %APPDATA%\Sidelight and keys saved in Windows Credential Manager are kept.
$ErrorActionPreference = "Continue"
$target = $PSScriptRoot.TrimEnd("\")
if (-not (Test-Path (Join-Path $target "Sidelight.exe"))) {
    Write-Host "Sidelight.exe isn't in $target, so there's nothing to remove here."
    exit 1
}

function Test-InTarget([string]$path) {
    $path -and [IO.Path]::GetFullPath($path).StartsWith("$target\", [StringComparison]::OrdinalIgnoreCase)
}

Get-Process -Name Sidelight -ErrorAction SilentlyContinue |
    Where-Object { Test-InTarget $_.Path } |
    ForEach-Object { Stop-Process -Id $_.Id -Force; $_.WaitForExit(10000) | Out-Null }

# Only this copy's shortcuts and entry: a Sidelight installed somewhere else keeps its own.
$shell = New-Object -ComObject WScript.Shell
foreach ($folder in @([Environment]::GetFolderPath("Programs"), [Environment]::GetFolderPath("Desktop"))) {
    $link = Join-Path $folder "Sidelight.lnk"
    if ((Test-Path $link) -and (Test-InTarget $shell.CreateShortcut($link).TargetPath)) { Remove-Item -Path $link -Force }
}
$key = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\Sidelight"
$entry = Get-ItemProperty -Path $key -ErrorAction SilentlyContinue
if ($entry -and "$($entry.InstallLocation)".TrimEnd("\") -ieq $target) { Remove-Item -Path $key -Recurse -Force }

# This script runs from the folder it removes: a separate process, started outside it, deletes it once this one ends.
Start-Process -FilePath "cmd.exe" -ArgumentList "/c ping -n 3 127.0.0.1 >nul & rmdir /s /q `"$target`"" `
    -WorkingDirectory $env:TEMP -WindowStyle Hidden
Write-Host "Sidelight was removed. Your settings stay in $env:APPDATA\Sidelight; delete that folder to remove them too."
