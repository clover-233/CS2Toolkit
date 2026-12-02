param([string]$ManifestPath = (Join-Path (Split-Path -Parent $PSScriptRoot) 'Package.appxmanifest'))
$ErrorActionPreference = 'Stop'
[xml]$manifest = Get-Content -LiteralPath $ManifestPath -Raw -Encoding UTF8
# Extracted from the signed SDK 7.3.2511061 Private.winmd GuidAttribute blobs using ILDasm.
# Updating the SDK requires re-extracting this reference, not copying its readme registration example.
$expected = Get-Content -LiteralPath (Join-Path $PSScriptRoot 'GameBar-7.3.2511061-Iids.json') -Raw -Encoding UTF8 | ConvertFrom-Json
$seenIds = @{}
$seenNames = @{}
$count = 0
foreach ($interface in $manifest.SelectNodes('//*[local-name()="ProxyStub"]/*[local-name()="Interface"]')) {
    $name = [string]$interface.Name
    $id = ([guid]$interface.InterfaceId).ToString().ToUpperInvariant()
    if ($seenIds.ContainsKey($id)) { throw ('Duplicate ProxyStub IID: ' + $id + ' (' + $name + ')') }
    if ($seenNames.ContainsKey($name)) { throw ('Duplicate ProxyStub interface name: ' + $name) }
    $property = $expected.PSObject.Properties[$name]
    if ($null -eq $property -or $property.Value -cne $id) { throw ('ProxyStub registration differs from SDK metadata: ' + $name + ' = ' + $id) }
    $seenIds[$id] = $true; $seenNames[$name] = $true; $count++
}
if ($count -lt 1) { throw 'ProxyStub interface registrations are missing.' }
'PASS manifest: ' + $count + ' unique interface names/IIDs match SDK metadata.'
