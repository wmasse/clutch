# Build CLUTCH.exe and install it to %USERPROFILE%\Apps\CLUTCH.
# Builds in a staging folder and checks it first; swap.ps1 then installs it, or puts the old version back.
# The data folder (heroes, settings, stats) is never moved or deleted.
param([int]$ClosePid = 0,    # a running CLUTCH to close just before the files are swapped
      [switch]$NoInstall)   # only build and check
$ErrorActionPreference = 'Stop'
$root  = Split-Path $PSScriptRoot -Parent
$py    = "$env:USERPROFILE\.venvs\clutch\Scripts\python.exe"
$app   = "$env:USERPROFILE\Apps\CLUTCH"
$work  = "$env:USERPROFILE\.venvs\clutch-build"
$stage = "$work\stage"
$new   = "$stage\CLUTCH"
Set-Location $root

& $py tools\make_icon.py

# safety copy of your data (the build itself doesn't touch it)
if (-not $NoInstall -and (Test-Path "$app\data")) {
    New-Item -ItemType Directory -Force $work | Out-Null
    Copy-Item -Recurse "$app\data" "$work\data-backup-$(Get-Date -Format yyyyMMdd-HHmmss)"
    Get-ChildItem $work -Directory -Filter 'data-backup-*' | Sort-Object Name -Descending | Select-Object -Skip 5 |
        Remove-Item -Recurse -Force
}

$exclude = @('PySide6.QtWebEngineCore','PySide6.QtWebEngineWidgets','PySide6.Qt3DCore','PySide6.QtQuick',
             'PySide6.QtQml','PySide6.QtPdf','PySide6.QtCharts','PySide6.QtDataVisualization','PySide6.QtBluetooth',
             'PySide6.QtSql','PySide6.QtTest','PySide6.QtDesigner','tkinter','matplotlib') |
           ForEach-Object { '--exclude-module'; $_ }

$ErrorActionPreference = 'Continue'  # PyInstaller logs to stderr
& $py -m PyInstaller --noconfirm --windowed --name CLUTCH `
    --icon "$root\assets\clutch.ico" --add-data "$root\assets;assets" `
    --add-data "$root\tools\update.ps1;assets" --add-data "$root\tools\swap.ps1;assets" `
    --collect-data googleapiclient --hidden-import obsws_python --hidden-import send2trash `
    --hidden-import imageio_ffmpeg --collect-binaries imageio_ffmpeg `
    --distpath $stage --workpath $work --specpath $work @exclude "$root\app.py" 2>&1 |
    ForEach-Object { "$_" } | Select-String -Pattern "ERROR|Error:|WARNING: Hidden|completed"
$code = $LASTEXITCODE
$ErrorActionPreference = 'Stop'
if ($code -ne 0) { throw "PyInstaller failed (exit $code). The installed app was not changed." }
foreach ($f in 'CLUTCH.exe', '_internal\python312.dll', '_internal\base_library.zip', '_internal\assets',
             '_internal\assets\update.ps1', '_internal\assets\swap.ps1') {
    if (-not (Test-Path "$new\$f")) { throw "Build is missing $f. The installed app was not changed." }
}
# Google's library brings descriptions of 600 services (110 MB); CLUTCH only uses YouTube
Get-ChildItem "$new\_internal\googleapiclient\discovery_cache\documents" -Filter *.json |
    Where-Object Name -ne 'youtube.v3.json' | Remove-Item -Force -Confirm:$false
# the montage maker's AI tools; without them it still works, a little less sharp
if (Test-Path "$root\vendor") { Copy-Item -Recurse -Force "$root\vendor" "$new\_internal\vendor" }
else { Write-Host 'No vendor folder: montages will be made without the AI tools.' }
# hears "Clutch, clip that"
& "$PSScriptRoot\voice\make.ps1" -Out "$new\_internal\assets\CLUTCH-voice.exe"
# everyone else's work that is in here, and its licenses
& $py tools\licenses.py "$new\_internal"
if ($LASTEXITCODE -ne 0) { throw 'The licenses could not be collected. The installed app was not changed.' }
# the new CLUTCH.exe opens every page, cuts a clip and plays it, in a folder of its own and without being seen
$check = "$work\check"
Remove-Item -Recurse -Force $check -ErrorAction SilentlyContinue
$run = Start-Process "$new\CLUTCH.exe" -ArgumentList '--check', "`"$check`"" -PassThru
if (-not $run.WaitForExit(120000)) { Stop-Process -Id $run.Id -Force -Confirm:$false; throw "The new CLUTCH.exe hangs. The installed app was not changed." }
$said = if (Test-Path "$check\check.txt") { (Get-Content "$check\check.txt" -Raw).Trim() } else { 'it closed without a word' }
if ($said -ne 'OK') { throw "The new CLUTCH.exe doesn't work: $said. The installed app was not changed." }
if ($NoInstall) { Write-Host "Built and checked $new. Nothing was installed."; return }
if ($ClosePid -and (Get-Process -Id $ClosePid -ErrorAction SilentlyContinue).ProcessName -eq 'CLUTCH') {
    Stop-Process -Id $ClosePid -Confirm:$false; Start-Sleep 2
}
if (Get-Process CLUTCH -ErrorAction SilentlyContinue) { throw "CLUTCH is running: quit it, then build again. The installed app was not changed." }

& "$PSScriptRoot\swap.ps1" -New $new -App $app -Previous "$work\previous"
