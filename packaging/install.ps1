# Installs Sidelight for the current user (no administrator rights needed): copies the app to
# %LOCALAPPDATA%\Programs\Sidelight, adds Start menu and desktop shortcuts and an entry in Settings > Apps, then
# starts it. Running it again updates an installed Sidelight; settings in %APPDATA%\Sidelight are kept.
$ErrorActionPreference = "Stop"
$source = Join-Path $PSScriptRoot "app"
$target = Join-Path $env:LOCALAPPDATA "Programs\Sidelight"
$exe = Join-Path $target "Sidelight.exe"
$powershell = Join-Path $env:SystemRoot "System32\WindowsPowerShell\v1.0\powershell.exe"

if (-not (Test-Path -LiteralPath (Join-Path $source "Sidelight.exe"))) {
    throw "The app folder isn't next to this installer. Extract the whole zip first, then run Install Sidelight again."
}

Write-Host "Installing Sidelight to $target ..."
# A Sidelight running from the install folder keeps its files open: ask it to close, which lets it delete its
# conversations on the way out, and end it if it hasn't closed after a few seconds (a version without --quit).
$running = @(Get-Process -Name Sidelight -ErrorAction SilentlyContinue |
    Where-Object { $_.Path -and $_.Path.StartsWith("$target\", [StringComparison]::OrdinalIgnoreCase) })
if ($running.Count) {
    Start-Process -FilePath $exe -ArgumentList "--quit" -WorkingDirectory $target -Wait -ErrorAction SilentlyContinue
    foreach ($process in $running) {
        if (-not $process.WaitForExit(8000)) { Stop-Process -Id $process.Id -Force; $process.WaitForExit(10000) | Out-Null }
    }
}

if (Test-Path -LiteralPath $target) {
    # .NET deletes a link inside the folder without going into what it points to (Windows PowerShell's Remove-Item
    # would empty that folder too).
    try { [IO.Directory]::Delete($target, $true) }
    catch {
        $reason = if ($_.Exception.InnerException) { $_.Exception.InnerException.Message } else { $_.Exception.Message }
        throw "Couldn't remove the Sidelight installed now: $reason Close it and try again."
    }
}
New-Item -ItemType Directory -Path $target -Force | Out-Null
Get-ChildItem -LiteralPath $source -Force | Copy-Item -Destination $target -Recurse -Force
# Files from a downloaded zip are marked as coming from the internet; installed, they're trusted like any app.
Get-ChildItem -LiteralPath $target -Recurse -File | Unblock-File

$shell = New-Object -ComObject WScript.Shell
foreach ($folder in @([Environment]::GetFolderPath("Programs"), [Environment]::GetFolderPath("Desktop"))) {
    $link = $shell.CreateShortcut((Join-Path $folder "Sidelight.lnk"))
    $link.TargetPath = $exe
    $link.WorkingDirectory = $target
    $link.IconLocation = "$exe,0"
    $link.Description = "Sidelight: a helper at the side of your screen"
    $link.Save()
}

# Settings > Apps lists it and can uninstall it.
$key = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\Sidelight"
New-Item -Path $key -Force | Out-Null
$size = [int]((Get-ChildItem -LiteralPath $target -Recurse -File | Measure-Object -Property Length -Sum).Sum / 1KB)
$values = [ordered]@{
    DisplayName     = "Sidelight"
    DisplayVersion  = (Get-Item -LiteralPath $exe).VersionInfo.ProductVersion
    Publisher       = "Talha Kilic"
    InstallLocation = $target
    DisplayIcon     = "$exe,0"
    UninstallString = "`"$powershell`" -NoProfile -ExecutionPolicy Bypass -File `"$target\uninstall.ps1`""
}
foreach ($name in $values.Keys) { Set-ItemProperty -Path $key -Name $name -Value $values[$name] }
foreach ($name in "NoModify", "NoRepair") { Set-ItemProperty -Path $key -Name $name -Value 1 -Type DWord }
Set-ItemProperty -Path $key -Name EstimatedSize -Value $size -Type DWord

Write-Host "Done: Sidelight is in the Start menu and on your desktop. Starting it..."
Start-Process -FilePath $exe -WorkingDirectory $target
