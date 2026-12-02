$ErrorActionPreference = 'Stop'
$project = Split-Path -Parent $PSScriptRoot
$source = Get-Content -LiteralPath (Join-Path $project 'App.cs') -Raw -Encoding UTF8
$start = $source.IndexOf('internal static class Program')
$appClass = [regex]::Match($source, 'public sealed (?:partial )?class App : Application')
$end = if ($appClass.Success) { $appClass.Index } else { -1 }
if ($start -lt 0 -or $end -le $start) { throw 'Cannot extract the production Program startup class.' }
$fragment = 'using System;using System.Threading;using Windows.UI.Xaml;namespace CS2Toolkit.GameBar{' + $source.Substring($start, $end - $start) + '}'
$output = Join-Path $env:TEMP 'CS2Toolkit-StartupTests'
New-Item -ItemType Directory -Path $output -Force | Out-Null
$program = Join-Path $output 'Program.cs'
[IO.File]::WriteAllText($program, $fragment)
$binary = Join-Path $output 'StartupTests.exe'
& (Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe') /nologo /target:exe /main:CS2Toolkit.GameBar.StartupTests "/out:$binary" $program (Join-Path $PSScriptRoot 'StartupTests.cs')
if ($LASTEXITCODE -ne 0) { throw 'Startup regression test compilation failed.' }
& $binary
if ($LASTEXITCODE -ne 0) { throw 'Startup regression test failed.' }
