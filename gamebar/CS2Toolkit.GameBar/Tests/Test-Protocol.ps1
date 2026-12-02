$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$outputRoot = Join-Path $env:TEMP 'CS2Toolkit-GameBar-ProtocolTests'
New-Item -ItemType Directory -Path $outputRoot -Force | Out-Null
$compiler = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
$binary = Join-Path $outputRoot 'ProtocolTests.exe'
& $compiler /nologo /target:exe "/out:$binary" /r:System.Runtime.Serialization.dll (Join-Path $projectRoot 'Protocol.cs') (Join-Path $projectRoot 'ResizeGate.cs') (Join-Path $projectRoot 'SizeSearch.cs') (Join-Path $projectRoot 'KillPlacement.cs') (Join-Path $PSScriptRoot 'ProtocolTests.cs')
if ($LASTEXITCODE -ne 0) { throw 'Protocol test compilation failed.' }
& $binary
if ($LASTEXITCODE -ne 0) { throw 'Protocol tests failed.' }
