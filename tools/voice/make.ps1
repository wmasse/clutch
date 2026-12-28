# Makes CLUTCH-voice.exe, which hears "Clutch, clip that". Uses the C# compiler that comes with Windows.
param([string]$Out = "$PSScriptRoot\..\..\assets\CLUTCH-voice.exe")
$ErrorActionPreference = 'Stop'
$net = "$env:SystemRoot\Microsoft.NET\Framework64\v4.0.30319"
& "$net\csc.exe" /nologo /target:exe /platform:x64 /optimize+ "/out:$Out" /r:System.dll /r:System.Core.dll `
    "/r:$net\WPF\System.Speech.dll" "$PSScriptRoot\Voice.cs"
if ($LASTEXITCODE -ne 0) { throw 'CLUTCH-voice.exe could not be made.' }
