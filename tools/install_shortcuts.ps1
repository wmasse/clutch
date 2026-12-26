# Adds CLUTCH to the Start Menu and Desktop (points at %USERPROFILE%\Apps\CLUTCH\CLUTCH.exe).
$exe = Join-Path $env:USERPROFILE 'Apps\CLUTCH\CLUTCH.exe'
if (-not (Test-Path $exe)) { Write-Host "CLUTCH.exe not found at $exe. Run tools\build.ps1 first."; exit 1 }
$shell = New-Object -ComObject WScript.Shell
$targets = @(
    (Join-Path ([Environment]::GetFolderPath('Programs')) 'CLUTCH.lnk'),
    (Join-Path ([Environment]::GetFolderPath('Desktop')) 'CLUTCH.lnk')
)
foreach ($lnk in $targets) {
    $s = $shell.CreateShortcut($lnk)
    $s.TargetPath = $exe
    $s.WorkingDirectory = Split-Path $exe
    $s.IconLocation = "$exe,0"
    $s.Description = 'CLUTCH - Overwatch auto-clipper'
    $s.Save()
    Write-Host "Created $lnk"
}
