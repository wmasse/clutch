# Turn the checked build (tools\build.ps1 -NoInstall) into the file people download: CLUTCH-windows.zip.
# Nothing personal goes in: the build has no data folder, and this stops if one turns up.
param([string]$Out = "$env:USERPROFILE\.venvs\clutch-build")
$ErrorActionPreference = 'Stop'
$new = "$env:USERPROFILE\.venvs\clutch-build\stage\CLUTCH"
$zip = "$Out\CLUTCH-windows.zip"
$check = "$env:USERPROFILE\.venvs\clutch-build\check\check.txt"
if (-not (Test-Path "$new\CLUTCH.exe")) { throw 'Build it first: tools\build.ps1 -NoInstall' }
if ((Get-Content $check -Raw).Trim() -ne 'OK') { throw 'The last build failed its check.' }
$extra = Get-ChildItem $new -Name | Where-Object { $_ -notin 'CLUTCH.exe', '_internal' }
if ($extra) { throw "This doesn't belong in a download: $extra" }
if (Test-Path $zip) { Remove-Item $zip -Confirm:$false }
Add-Type -AssemblyName System.IO.Compression.FileSystem
[IO.Compression.ZipFile]::CreateFromDirectory($new, $zip, 'Optimal', $true)
$hash = (Get-FileHash $zip -Algorithm SHA256).Hash
Write-Host ("{0}  {1:n0} MB`nSHA-256 {2}" -f $zip, ((Get-Item $zip).Length / 1MB), $hash)
