# Build CLUTCH.exe and install it to %USERPROFILE%\Apps\CLUTCH.
# Builds in a staging folder and checks it first, so a failed build never breaks the installed app.
# The data folder (heroes, settings, stats) is never moved or deleted.
param([int]$ClosePid = 0)  # a running CLUTCH to close just before the files are swapped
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
$keep = "$work\data-backup"
if (Test-Path "$app\data") {
    New-Item -ItemType Directory -Force $work | Out-Null
    Remove-Item -Recurse -Force $keep -ErrorAction SilentlyContinue
    Copy-Item -Recurse "$app\data" $keep
}

$exclude = @('PySide6.QtWebEngineCore','PySide6.QtWebEngineWidgets','PySide6.Qt3DCore','PySide6.QtQuick',
             'PySide6.QtQml','PySide6.QtPdf','PySide6.QtCharts','PySide6.QtDataVisualization','PySide6.QtBluetooth',
             'PySide6.QtSql','PySide6.QtTest','PySide6.QtDesigner','tkinter','matplotlib') |
           ForEach-Object { '--exclude-module'; $_ }

$ErrorActionPreference = 'Continue'  # PyInstaller logs to stderr
& $py -m PyInstaller --noconfirm --windowed --name CLUTCH `
    --icon "$root\assets\clutch.ico" --add-data "$root\assets;assets" `
    --collect-data googleapiclient --hidden-import obsws_python --hidden-import send2trash `
    --hidden-import imageio_ffmpeg --collect-binaries imageio_ffmpeg `
    --distpath $stage --workpath $work --specpath $work @exclude "$root\app.py" 2>&1 |
    ForEach-Object { "$_" } | Select-String -Pattern "ERROR|Error:|WARNING: Hidden|completed"
$code = $LASTEXITCODE
$ErrorActionPreference = 'Stop'
if ($code -ne 0) { throw "PyInstaller failed (exit $code). The installed app was not changed." }
foreach ($f in 'CLUTCH.exe', '_internal\python312.dll', '_internal\base_library.zip', '_internal\assets') {
    if (-not (Test-Path "$new\$f")) { throw "Build is missing $f. The installed app was not changed." }
}
if ($ClosePid -and (Get-Process -Id $ClosePid -ErrorAction SilentlyContinue).ProcessName -eq 'CLUTCH') {
    Stop-Process -Id $ClosePid -Confirm:$false; Start-Sleep 2
}
if (Get-Process CLUTCH -ErrorAction SilentlyContinue) { throw "CLUTCH is running: quit it, then build again. The installed app was not changed." }

# Swap in the new files. A file another program has loaded can't be deleted, but it can be moved aside.
New-Item -ItemType Directory -Force $app | Out-Null
$old = "$work\old-$(Get-Date -Format yyyyMMdd-HHmmss)"
New-Item -ItemType Directory -Force $old | Out-Null
$n = 0
foreach ($part in "$app\_internal", "$app\CLUTCH.exe") {
    if (-not (Test-Path $part)) { continue }
    Get-ChildItem $part -Recurse -File -Force | ForEach-Object { $n++; Move-Item -LiteralPath $_.FullName "$old\$n-$($_.Name)" }
    if (Test-Path $part -PathType Container) { Remove-Item -Recurse -Force $part }
}
Copy-Item "$new\*" $app -Recurse -Force
Get-ChildItem $work -Directory -Filter 'old-*' | ForEach-Object {  # files still in use go next time
    Remove-Item -Recurse -Force $_.FullName -ErrorAction SilentlyContinue
}

$want = (Get-ChildItem $new -Recurse -File).Count
$have = (Get-ChildItem "$app\_internal" -Recurse -File).Count + 1
if ($have -lt $want) { throw "Install is incomplete: $have of $want files." }
Write-Host "Built $app\CLUTCH.exe ($have files)"
