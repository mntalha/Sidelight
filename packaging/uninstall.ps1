# Removes the Sidelight that install.ps1 installed in %LOCALAPPDATA%\Programs\Sidelight: the app, its shortcuts and
# its entry in Settings > Apps. Settings in %APPDATA%\Sidelight and keys saved in Windows Credential Manager are kept.
$ErrorActionPreference = "Continue"
$target = $PSScriptRoot.TrimEnd("\")
$installed = (Join-Path $env:LOCALAPPDATA "Programs\Sidelight").TrimEnd("\")
$system32 = Join-Path $env:SystemRoot "System32"
# Only the installed copy: one run from anywhere else (an extracted zip in Downloads, the desktop) is left alone, and
# so is the folder it's in.
if ($target -ine $installed -or -not (Test-Path -LiteralPath (Join-Path $target "Sidelight.exe"))) {
    Write-Host "This isn't the Sidelight that Install Sidelight installed (that one goes in $installed), so nothing"
    Write-Host "was removed. To remove this copy, close it and delete its folder yourself: $target"
    exit 1
}

function Test-InTarget([string]$path) {
    $path -and [IO.Path]::GetFullPath($path).StartsWith("$target\", [StringComparison]::OrdinalIgnoreCase)
}

Get-Process -Name Sidelight -ErrorAction SilentlyContinue |
    Where-Object { Test-InTarget $_.Path } |
    ForEach-Object { Stop-Process -Id $_.Id -Force; $_.WaitForExit(10000) | Out-Null }

# Only this copy's shortcuts and entry.
$shell = New-Object -ComObject WScript.Shell
foreach ($folder in @([Environment]::GetFolderPath("Programs"), [Environment]::GetFolderPath("Desktop"))) {
    $link = Join-Path $folder "Sidelight.lnk"
    if ((Test-Path -LiteralPath $link) -and (Test-InTarget $shell.CreateShortcut($link).TargetPath)) {
        Remove-Item -LiteralPath $link -Force
    }
}
$key = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\Sidelight"
$entry = Get-ItemProperty -Path $key -ErrorAction SilentlyContinue
if ($entry -and "$($entry.InstallLocation)".TrimEnd("\") -ieq $target) { Remove-Item -Path $key -Recurse -Force }

# This script runs from the folder it removes: a separate process deletes the folder once this one has ended. It runs
# programs by full path from System32, so nothing in the current folder can stand in for them, and rmdir deletes links
# in the folder without going into what they point to.
$command = "`"`"$(Join-Path $system32 'PING.EXE')`" -n 3 127.0.0.1 >nul & rmdir /s /q `"$target`"`""
Start-Process -FilePath (Join-Path $system32 "cmd.exe") -ArgumentList "/d /s /c $command" `
    -WorkingDirectory $system32 -WindowStyle Hidden
Write-Host "Sidelight was removed. Your settings stay in $env:APPDATA\Sidelight; delete that folder to remove them too."
