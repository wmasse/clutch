# Put a finished build in place of the installed app, or leave the installed app exactly as it was.
# The new files are copied next to the app and checked first. Then everything is moved, never copied or deleted, and
# each move is written down, so any error puts the old version back. The data folder is never touched.
# The version you had stays in $Previous.
param([Parameter(Mandatory)][string]$New, [Parameter(Mandatory)][string]$App, [Parameter(Mandatory)][string]$Previous)
$ErrorActionPreference = 'Stop'

function Get-Size($dir) {
    $m = Get-ChildItem -LiteralPath $dir -Recurse -File -Force | Measure-Object Length -Sum
    "$($m.Count) files, $([long]$m.Sum) bytes"
}

New-Item -ItemType Directory -Force $App | Out-Null
$in = "$App\_new"
$aside = "$Previous-$(Get-Date -Format yyyyMMdd-HHmmss-fff)"
if (Test-Path -LiteralPath $aside) { throw "Not installed: $aside already exists. The version you had is still in place." }
if (Test-Path -LiteralPath $in) { Remove-Item -LiteralPath $in -Recurse -Force }  # from an install that was cut off
$moves = New-Object System.Collections.ArrayList
function Move-Noted($from, $to) {
    if (Test-Path -LiteralPath $from -PathType Container) { [IO.Directory]::Move($from, $to) } else { [IO.File]::Move($from, $to) }
    [void]$moves.Add(@($from, $to))
}

try {
    Copy-Item -LiteralPath $New -Destination $in -Recurse -Force
    if ((Get-Size $in) -ne (Get-Size $New)) { throw 'the new files did not all arrive' }
    New-Item -ItemType Directory -Force $aside | Out-Null
    foreach ($part in '_internal', 'CLUTCH.exe') {
        $from = "$App\$part"
        if (Test-Path -LiteralPath $from) {
            $done = $false
            foreach ($try in 1..5) {  # a virus scanner may hold a file for a moment
                try { Move-Noted $from "$aside\$part"; $done = $true; break } catch { $last = $_; Start-Sleep -Milliseconds 400 }
            }
            if (-not $done) { throw "$part could not be moved, probably because another program is using it ($($last.Exception.Message))" }
        }
        Move-Noted "$in\$part" $from
    }
} catch {
    $why = "$($_.Exception.Message)"
    for ($i = $moves.Count - 1; $i -ge 0; $i--) {
        $from, $to = $moves[$i]
        if (Test-Path -LiteralPath $to -PathType Container) { [IO.Directory]::Move($to, $from) } else { [IO.File]::Move($to, $from) }
    }
    Remove-Item -LiteralPath $in -Recurse -Force -ErrorAction SilentlyContinue
    if (Test-Path -LiteralPath $aside) { try { [IO.Directory]::Delete($aside, $false) } catch { } }  # only when it's empty
    throw "Not installed: $why. The version you had is still in place."
}
Remove-Item -LiteralPath $in -Recurse -Force -ErrorAction SilentlyContinue
# keep only the version from just before this one
Get-ChildItem -Path "$Previous-*" -Directory | Where-Object { $_.FullName -ne $aside } |
    ForEach-Object { Remove-Item -LiteralPath $_.FullName -Recurse -Force -ErrorAction SilentlyContinue }
Write-Host "Installed $App\CLUTCH.exe. The version before it is in $aside"
