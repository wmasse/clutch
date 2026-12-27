# Wraps a CLUTCH zip in one program: CLUTCH-setup.exe. Uses the C# compiler that comes with Windows.
param([Parameter(Mandatory)][string]$Zip, [Parameter(Mandatory)][string]$Out, [Parameter(Mandatory)][string]$Version)
$ErrorActionPreference = 'Stop'
if ($Version -notmatch '^\d+\.\d+\.\d+$') { throw "This isn't a version: $Version" }
$csc = "$env:SystemRoot\Microsoft.NET\Framework64\v4.0.30319\csc.exe"
$info = "$Out.info.cs"
[IO.File]::WriteAllText($info, @"
using System.Reflection;
[assembly: AssemblyTitle("CLUTCH setup")]
[assembly: AssemblyProduct("CLUTCH")]
[assembly: AssemblyVersion("$Version.0")]
[assembly: AssemblyFileVersion("$Version.0")]
"@)
try {
    & $csc /nologo /target:winexe /platform:x64 /optimize+ "/out:$Out" "/resource:$Zip,clutch.zip" `
        "/win32icon:$PSScriptRoot\..\..\assets\clutch.ico" "/win32manifest:$PSScriptRoot\setup.manifest" `
        /r:System.dll /r:System.Drawing.dll /r:System.Windows.Forms.dll /r:System.IO.Compression.dll `
        "$PSScriptRoot\Setup.cs" $info
    if ($LASTEXITCODE -ne 0) { throw 'The setup program could not be made.' }
} finally { Remove-Item -LiteralPath $info -Force -Confirm:$false -ErrorAction SilentlyContinue }
