param([Parameter(Mandatory = $true)][string]$PlanPath)

# The helper is copied to the cache before the old application exits. It uses
# only Windows PowerShell/.NET and the JSON handoff, never application modules.
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$changes = New-Object System.Collections.ArrayList
$safeCache = $null
$backupRoot = $null
$transactionStarted = $false
$committed = $false

function Full-Path([string]$Value) {
    if ([string]::IsNullOrWhiteSpace($Value) -or -not [IO.Path]::IsPathRooted($Value)) {
        throw 'An absolute update path is required'
    }
    $full = [IO.Path]::GetFullPath($Value)
    if ($full -eq [IO.Path]::GetPathRoot($full)) { return $full }
    return $full.TrimEnd([char[]]'\/')
}

function Same-Path([string]$Left, [string]$Right) {
    return [string]::Equals($Left, $Right, [StringComparison]::OrdinalIgnoreCase)
}

function Is-Under([string]$Path, [string]$Root) {
    return $Path.StartsWith($Root.TrimEnd([char[]]'\/') + '\', [StringComparison]::OrdinalIgnoreCase)
}

function Assert-NoReparse([string]$Path) {
    $cursor = $Path
    while (-not [string]::IsNullOrEmpty($cursor)) {
        if (Test-Path -LiteralPath $cursor) {
            $item = Get-Item -LiteralPath $cursor -Force
            if (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
                throw 'Reparse points are not allowed in update paths'
            }
        }
        $parent = [IO.Path]::GetDirectoryName($cursor)
        if ($parent -eq $cursor) { break }
        $cursor = $parent
    }
}

function Relative-Path([object]$Value) {
    if ($Value -isnot [string] -or [string]::IsNullOrEmpty($Value) -or $Value.Contains('\')) {
        throw 'Expected a canonical relative program path'
    }
    foreach ($part in $Value.Split('/')) {
        if ($part -eq '' -or $part -eq '.' -or $part -eq '..' -or
            $part -match '[\. ]$' -or $part -match '[\x00-\x1f<>:"|?*]' -or
            $part -match '^(?i:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?$') {
            throw 'Unsafe program path'
        }
        if ($part.ToLowerInvariant() -in @('preconfig.json', 'cs2toolkit_data_path.txt', 'cs2toolkit',
            'release_endpoints.local.json', 'update-cache', 'install-plan.json', 'install-result.json',
            'installed.json', 'pending.json') -or $part -match '\.(log|jsonl)(\.|$)' -or
            $part.StartsWith('.cs2toolkit-update-', [StringComparison]::OrdinalIgnoreCase)) {
            throw 'Protected data path'
        }
    }
    return $Value
}

function File-Path([string]$Root, [string]$Relative) {
    $relative = Relative-Path $Relative
    $path = Full-Path ([IO.Path]::Combine($Root, $relative.Replace('/', '\')))
    if (-not (Is-Under $path $Root)) { throw 'Program path escapes its intended directory' }
    Assert-NoReparse $path
    if ((Test-Path -LiteralPath $path) -and -not (Test-Path -LiteralPath $path -PathType Leaf)) {
        throw 'A program file collides with a directory'
    }
    $parent = [IO.Path]::GetDirectoryName($path)
    while ((Is-Under $parent $Root)) {
        if ((Test-Path -LiteralPath $parent) -and -not (Test-Path -LiteralPath $parent -PathType Container)) {
            throw 'A program directory collides with a file'
        }
        $parent = [IO.Path]::GetDirectoryName($parent)
    }
    return $path
}

function Assert-ProgramPath([string]$Relative) {
    $parts = $Relative.ToLowerInvariant().Split('/')
    foreach ($part in $parts) {
        if ($part -in @('configs', 'music_kits', 'imported', 'thumbnails', 'redirects')) {
            throw 'The update targets a protected user data directory'
        }
    }
    $name = $parts[-1]
    if ($name -eq 'preconfig.json' -or $name -match '\.(log|jsonl|redirect)$' -or $name.Contains('redirect')) {
        throw 'The update targets protected user data'
    }
    $target = File-Path $installRoot $Relative
    if ((Same-Path $target $safeCache) -or (Is-Under $target $safeCache)) {
        throw 'A program file cannot overwrite its update cache'
    }
    if (-not (Same-Path $dataRoot $installRoot) -and (Is-Under $dataRoot $installRoot) -and
        ((Same-Path $target $dataRoot) -or (Is-Under $target $dataRoot))) {
        throw 'A program file cannot overwrite the selected user data directory'
    }
}

function Assert-Hash([string]$Path, [string]$Expected) {
    if ($Expected -cnotmatch '^[0-9a-f]{64}$' -or -not (Test-Path -LiteralPath $Path -PathType Leaf)) {
        throw 'Missing staged file or invalid SHA-256'
    }
    $stream = [IO.File]::OpenRead($Path)
    $algorithm = [Security.Cryptography.SHA256]::Create()
    try { $actual = [BitConverter]::ToString($algorithm.ComputeHash($stream)).Replace('-', '').ToLowerInvariant() }
    finally { $algorithm.Dispose(); $stream.Dispose() }
    if ($actual -cne $Expected) {
        throw 'Staged program file failed SHA-256 verification'
    }
}

function Write-CacheJson([string]$Relative, [object]$Value) {
    # These filenames are reserved for updater state, never accepted as program paths.
    if ($Relative -notin @('installed.json', 'install-result.json')) { throw 'Invalid state file' }
    $path = Full-Path ([IO.Path]::Combine($safeCache, $Relative))
    Assert-NoReparse $path
    [IO.File]::WriteAllText($path, ($Value | ConvertTo-Json -Depth 12), (New-Object Text.UTF8Encoding($false)))
}

function Ensure-Parent([string]$Path, [string]$Root) {
    Assert-NoReparse $Path
    $parent = [IO.Path]::GetDirectoryName($Path)
    if (-not ((Same-Path $parent $Root) -or (Is-Under $parent $Root))) {
        throw 'Directory creation escaped its intended root'
    }
    if (-not (Test-Path -LiteralPath $parent)) {
        # Directory.CreateDirectory has literal semantics even for '[' in names.
        [void][IO.Directory]::CreateDirectory($parent)
    }
    Assert-NoReparse $parent
}

function Retire-Original([object]$Record) {
    $target = File-Path $installRoot $Record.target
    $backup = File-Path $backupRoot $Record.target
    $original = Test-Path -LiteralPath $target -PathType Leaf
    $change = [PSCustomObject]@{ Target = $Record.target; Backup = $backup; Original = $original; Retired = $false }
    # Register before any write so a partial Copy-Item is removed on failure.
    [void]$changes.Add($change)
    if ($original) {
        Ensure-Parent $backup $backupRoot
        Move-Item -LiteralPath $target -Destination $backup
        $change.Retired = $true
    }
    return $change
}

function Install-File([object]$Record) {
    $source = File-Path $stageRoot $Record.source
    $target = File-Path $installRoot $Record.target
    Assert-Hash $source $Record.sha256
    Ensure-Parent $target $installRoot
    Copy-Item -LiteralPath $source -Destination $target
    Assert-Hash $target $Record.sha256
}

function Remove-OwnBackup {
    if ($null -eq $backupRoot -or -not (Test-Path -LiteralPath $backupRoot)) { return }
    $validated = Full-Path $backupRoot
    if (-not (Same-Path ([IO.Path]::GetDirectoryName($validated)) $safeCache) -or
        [IO.Path]::GetFileName($validated) -cnotmatch '^install-backup-[0-9a-f]{32}$') {
        throw 'Refusing cleanup of an unowned backup directory'
    }
    Assert-NoReparse $validated
    # Inspect without following any junction before a recursive delete.
    $directories = New-Object System.Collections.Stack
    $directories.Push($validated)
    while ($directories.Count -gt 0) {
        $directory = [string]$directories.Pop()
        foreach ($item in Get-ChildItem -LiteralPath $directory -Force) {
            if (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
                throw 'Refusing cleanup of a backup containing a reparse point'
            }
            if ($item.PSIsContainer) { $directories.Push($item.FullName) }
        }
    }
    Remove-Item -LiteralPath $validated -Recurse -Force
}

function Remove-OwnStage {
    if (-not (Is-Under $stageRoot $safeCache)) { throw 'Invalid stage cleanup location' }
    $relative = $stageRoot.Substring($safeCache.TrimEnd([char[]]'\/').Length + 1)
    $first = $relative.Split('\')[0]
    if ($first -cnotmatch '^(download|install-stage)-[0-9a-f]{32}$') { return }
    $owned = Full-Path ([IO.Path]::Combine($safeCache, $first))
    if (-not (Same-Path ([IO.Path]::GetDirectoryName($owned)) $safeCache)) { throw 'Stage escaped its cache' }
    Assert-NoReparse $owned
    $directories = New-Object System.Collections.Stack
    $directories.Push($owned)
    while ($directories.Count -gt 0) {
        foreach ($item in Get-ChildItem -LiteralPath ([string]$directories.Pop()) -Force) {
            if (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) { throw 'Unsafe stage cleanup' }
            if ($item.PSIsContainer) { $directories.Push($item.FullName) }
        }
    }
    Remove-Item -LiteralPath $owned -Recurse -Force
}

function Undo-Changes {
    $failed = $false
    # Entry was registered first, therefore reverse order restores it last.
    for ($index = $changes.Count - 1; $index -ge 0; $index--) {
        $change = $changes[$index]
        try {
            $target = File-Path $installRoot $change.Target
            if ($change.Original -and -not $change.Retired) { continue }
            if (Test-Path -LiteralPath $target -PathType Leaf) {
                Remove-Item -LiteralPath $target -Force
            }
            if ($change.Original) {
                Assert-NoReparse $change.Backup
                Ensure-Parent $target $installRoot
                Move-Item -LiteralPath $change.Backup -Destination $target
            }
        } catch {
            $failed = $true
        }
    }
    return (-not $failed)
}

try {
    $safeCache = Full-Path $PSScriptRoot
    Assert-NoReparse $safeCache
    $planFile = Full-Path $PlanPath
    Assert-NoReparse $planFile
    if (-not (Same-Path $planFile ([IO.Path]::Combine($safeCache, 'install-plan.json')))) {
        throw 'The plan must be the cache-local installer handoff'
    }
    $plan = Get-Content -LiteralPath $planFile -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($plan.schema -ne 1 -or -not (Same-Path (Full-Path $plan.cache_root) $safeCache)) {
        throw 'Invalid installer plan or cache'
    }
    foreach ($pair in @(@('script_path', 'apply_update.ps1'), @('status_path', 'install-result.json'),
                        @('receipt_path', 'installed.json'), @('pending_path', 'pending.json'))) {
        if (-not (Same-Path (Full-Path $plan.($pair[0])) ([IO.Path]::Combine($safeCache, $pair[1])))) {
            throw 'Invalid cache-local handoff path'
        }
    }
    $installRoot = Full-Path $plan.install_root
    $stageRoot = Full-Path $plan.stage_root
    $dataRoot = Full-Path $plan.data_dir
    foreach ($directory in @($installRoot, $stageRoot, $safeCache)) {
        Assert-NoReparse $directory
        if (-not (Test-Path -LiteralPath $directory -PathType Container)) { throw 'Missing update directory' }
    }
    Assert-NoReparse $dataRoot
    if (-not (Is-Under $stageRoot $safeCache) -or (Same-Path $installRoot $safeCache) -or
        (Is-Under $installRoot $safeCache) -or (Same-Path $installRoot $stageRoot) -or
        (Is-Under $installRoot $stageRoot)) { throw 'Unsafe update directory overlap' }
    $backupRoot = Full-Path $plan.backup_root
    if (-not (Same-Path ([IO.Path]::GetDirectoryName($backupRoot)) $safeCache) -or
        [IO.Path]::GetFileName($backupRoot) -cnotmatch '^install-backup-[0-9a-f]{32}$' -or
        (Test-Path -LiteralPath $backupRoot)) { throw 'Invalid private backup directory' }
    Assert-NoReparse $backupRoot
    $alias = Relative-Path $plan.entrypoint_alias
    if (-not $alias.EndsWith('.exe', [StringComparison]::OrdinalIgnoreCase)) { throw 'Invalid executable alias' }
    $expectedProcess = Full-Path $plan.process_executable
    $processId = [int]$plan.pid
    if ($processId -le 0 -or $plan.archive_sha256 -cnotmatch '^[0-9a-f]{64}$') {
        throw 'Invalid process or archive identity'
    }
    # Capture this process object once: do not poll a PID that may be reused.
    $oldProcess = Get-Process -Id $processId -ErrorAction SilentlyContinue
    if ($null -ne $oldProcess) {
        $oldProcess.Refresh()
        if (-not $oldProcess.HasExited) {
            try { $actualProcess = Full-Path $oldProcess.Path } catch { throw 'Cannot verify the old executable path' }
            if (-not (Same-Path $actualProcess $expectedProcess)) { throw 'Old process executable path mismatch' }
            if (-not $oldProcess.WaitForExit(120000)) { throw 'Timed out waiting for the old application to exit' }
        }
    }

    # Validate both the plan and the staged manifest after waiting, before touching
    # any program file. The helper never trusts arbitrary source->target mappings.
    $manifestRecords = @($plan.files | Where-Object { $_.source -ceq 'update-manifest.json' })
    if ($manifestRecords.Count -ne 1 -or $manifestRecords[0].target -cne 'update-manifest.json') {
        throw 'The staged manifest must be a hashed program file'
    }
    $manifestPath = File-Path $stageRoot 'update-manifest.json'
    Assert-Hash $manifestPath $manifestRecords[0].sha256
    $manifest = Get-Content -LiteralPath $manifestPath -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($manifest.schema -ne 1 -or $manifest.version -isnot [string] -or
        [string]::IsNullOrEmpty($manifest.version) -or $manifest.build_id -isnot [string] -or
        [string]::IsNullOrEmpty($manifest.build_id) -or $plan.version -cne $manifest.version -or
        $plan.build_id -cne $manifest.build_id) { throw 'Manifest identity mismatch' }
    $entry = Relative-Path $manifest.entrypoint
    $runtime = Relative-Path $manifest.runtime_entrypoint
    $expected = @{}
    $targets = @{}
    foreach ($property in $manifest.files.PSObject.Properties) {
        $source = Relative-Path $property.Name
        if ($source -ieq 'update-manifest.json' -or $expected.ContainsKey($source)) {
            throw 'Duplicate or reserved manifest file'
        }
        $target = $source
        if ($source -ceq $entry) { $target = $alias }
        Assert-ProgramPath $target
        if ($targets.ContainsKey($target)) { throw 'Aliased program paths collide' }
        $expected[$source] = [PSCustomObject]@{ Target = $target; Hash = $property.Value }
        $targets[$target] = $true
    }
    if (-not $expected.ContainsKey($entry) -or -not $expected.ContainsKey($runtime) -or
        $plan.files.Count -ne ($expected.Count + 1)) { throw 'Manifest program files do not match the plan' }
    foreach ($path in $targets.Keys) {
        $parts = $path.Split('/')
        for ($index = 1; $index -lt $parts.Count; $index++) {
            if ($targets.ContainsKey(($parts[0..($index - 1)] -join '/'))) {
                throw 'A program file is also a directory'
            }
        }
    }
    $sources = @{}
    $entryRecord = $null
    foreach ($record in $plan.files) {
        $source = Relative-Path $record.source
        $target = Relative-Path $record.target
        if ($sources.ContainsKey($source)) { throw 'Duplicate installer source file' }
        $sources[$source] = $true
        if ($source -cne 'update-manifest.json') {
            if (-not $expected.ContainsKey($source) -or $expected[$source].Target -cne $target -or
                $expected[$source].Hash.ToLowerInvariant() -cne $record.sha256) {
                throw 'Installer mapping does not match the staged manifest'
            }
        }
        Assert-ProgramPath $target
        Assert-Hash (File-Path $stageRoot $source) $record.sha256
        if ($source -ceq $entry) { $entryRecord = $record }
    }
    if ($null -eq $entryRecord) { throw 'Missing new executable entrypoint' }
    [void][IO.Directory]::CreateDirectory($backupRoot)
    $transactionStarted = $true
    # Retire the old outer executable first. No new launch can observe a runtime
    # being replaced; rollback restores this executable only after its runtime.
    [void](Retire-Original $entryRecord)
    foreach ($record in $plan.files) {
        if ($record.source -ceq $entry) { continue }
        [void](Retire-Original $record)
        Install-File $record
    }
    Install-File $entryRecord
    Write-CacheJson 'installed.json' ([ordered]@{ version = $manifest.version;
        archive_sha256 = $plan.archive_sha256; build_id = $manifest.build_id; entrypoint = $alias })
    $committed = $true
    $pending = [IO.Path]::Combine($safeCache, 'pending.json')
    Assert-NoReparse $pending
    if (Test-Path -LiteralPath $pending) { Remove-Item -LiteralPath $pending -Force }
    Remove-OwnBackup
    Remove-OwnStage
    Write-CacheJson 'install-result.json' @{ status = 'installed'; message = 'Update installed after application exit' }
} catch {
    $message = $_.Exception.Message
    $status = 'failed'
    if ($committed) {
        # A cache cleanup error cannot undo an already committed installation.
        $status = 'installed'
        $message = 'Update installed; cache cleanup: ' + $message
    } elseif ($transactionStarted) {
        if (Undo-Changes) {
            try { Remove-OwnBackup } catch { $message += '; backup retained: ' + $_.Exception.Message }
        } else {
            $status = 'rollback_failed'
            $message += '; original files retained in the private backup directory'
        }
    }
    if ($null -ne $safeCache) {
        try { Write-CacheJson 'install-result.json' @{ status = $status; message = $message } } catch { exit 1 }
    } else { exit 1 }
}
if ($committed) {
    # Notification is a post-commit best effort. It must never turn a successful
    # update into a rollback, or advertise success before the final files exist.
    try {
        $noticeScript = [IO.Path]::Combine($PSScriptRoot, 'update_notice.ps1')
        Assert-NoReparse $noticeScript
        . $noticeScript
        $notification = Show-UpdateCompletionNotice -Version $plan.version `
            -ExecutablePath (File-Path $installRoot $alias)
    } catch {
        $notification = 'failed'
    }
    try {
        $resultPath = [IO.Path]::Combine($safeCache, 'install-result.json')
        Assert-NoReparse $resultPath
        $result = Get-Content -LiteralPath $resultPath -Raw -Encoding UTF8 | ConvertFrom-Json
        $result | Add-Member -NotePropertyName notification -NotePropertyValue $notification -Force
        Write-CacheJson 'install-result.json' $result
    } catch { }
}
exit 0
