# Removes the Sidelight that install.ps1 installed in %LOCALAPPDATA%\Programs\Sidelight: the app, its shortcuts and
# its entry in Settings > Apps, and any conversations the Copilot runtime left on disk for it. Settings in
# %APPDATA%\Sidelight and keys saved in Windows Credential Manager are kept.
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

# Ask it to close (it deletes its conversations on the way out); end it if it hasn't after a few seconds.
$running = @(Get-Process -Name Sidelight -ErrorAction SilentlyContinue | Where-Object { Test-InTarget $_.Path })
if ($running.Count) {
    Start-Process -FilePath (Join-Path $target "Sidelight.exe") -ArgumentList "--quit" -WorkingDirectory $target `
        -Wait -ErrorAction SilentlyContinue
    foreach ($process in $running) {
        if (-not $process.WaitForExit(8000)) { Stop-Process -Id $process.Id -Force; $process.WaitForExit(10000) | Out-Null }
    }
}

# Conversations the Copilot runtime kept on disk when Sidelight couldn't close normally aren't settings: they go.
# Sidelight's own runtime folder holds only Sidelight's; in the Copilot CLI's folder, only those Sidelight listed.
$runtime = Join-Path $env:APPDATA "Sidelight\copilot"
$sessions = Join-Path $runtime "session-state"
if (Test-Path -LiteralPath $sessions) {
    foreach ($folder in Get-ChildItem -LiteralPath $sessions -Directory -Force) {
        try { [IO.Directory]::Delete($folder.FullName, $true) } catch { }
    }
}
$ledger = Join-Path $runtime "open-sessions.json"
if (Test-Path -LiteralPath $ledger) {
    $copilotHome = if ($env:COPILOT_HOME) { $env:COPILOT_HOME } else { Join-Path $HOME ".copilot" }
    try { $ids = Get-Content -LiteralPath $ledger -Raw | ConvertFrom-Json } catch { $ids = @() }
    foreach ($id in @($ids)) {
        $folder = Join-Path $copilotHome "session-state\$id"
        if ("$id" -match '^[A-Za-z0-9][A-Za-z0-9_-]{7,127}$' -and (Test-Path -LiteralPath $folder)) {
            try { [IO.Directory]::Delete($folder, $true) } catch { }
        }
    }
    Remove-Item -LiteralPath $ledger -Force -ErrorAction SilentlyContinue
}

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
Write-Host "Sidelight was removed. Your settings and chat history stay in $env:APPDATA\Sidelight; delete that folder to remove them too."
