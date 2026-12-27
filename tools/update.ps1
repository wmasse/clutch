# Started by CLUTCH when you press Update: waits until it has closed, puts the new version in place with swap.ps1 (which
# puts the old one back if anything fails), writes down how it went, and opens CLUTCH again.
param([Parameter(Mandatory)][int]$WaitFor, [Parameter(Mandatory)][string]$New, [Parameter(Mandatory)][string]$App,
      [Parameter(Mandatory)][string]$Result)
$ErrorActionPreference = 'Stop'
$running = Get-Process -Id $WaitFor -ErrorAction SilentlyContinue
if ($running -and -not $running.WaitForExit(180000)) {
    [IO.File]::WriteAllText($Result, "Not installed: CLUTCH was still busy. The version you had is still in place.")
    exit 1  # it's still running, so there's nothing to open again
}
try {
    & "$PSScriptRoot\swap.ps1" -New $New -App $App -Previous "$App\_previous"
    $said = 'OK'
} catch { $said = "$($_.Exception.Message)" }
[IO.File]::WriteAllText($Result, $said)
Set-Location $env:SystemRoot
if (Test-Path -LiteralPath "$App\CLUTCH.exe") { Start-Process -FilePath "$App\CLUTCH.exe" -WorkingDirectory $App }
# only a folder CLUTCH made for this
if ((Split-Path $PSScriptRoot -Leaf) -match '^(_update|clutch-update-.+)$') {
    Remove-Item -LiteralPath $PSScriptRoot -Recurse -Force -Confirm:$false -ErrorAction SilentlyContinue
}
