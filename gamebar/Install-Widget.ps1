param([switch]$ValidateOnly, [switch]$NoDialogs)

$ErrorActionPreference = 'Stop'
# This helper uses only Windows PowerShell's built-in modules. A parent started
# by PowerShell 7 can otherwise pass incompatible module search directories.
$env:PSModulePath = [IO.Path]::Combine($PSHOME, 'Modules')
Set-StrictMode -Version 2.0
$script:InstallationStage = 'validate_files'
try { [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false) } catch { }

# All inputs are local, fixed paths. No SDK, private key, policy change, or network is needed.
function Assert-LeafCertificate([Security.Cryptography.X509Certificates.X509Certificate2]$Certificate) {
    if ($Certificate.Subject -cne 'CN=CS2ToolkitLocalTest') { throw '公共证书的主题不是 CN=CS2ToolkitLocalTest。' }
    if ($Certificate.HasPrivateKey) { throw '安装文件必须是公共证书，不能包含私钥。' }
    $now = [DateTime]::UtcNow
    if ($Certificate.NotBefore.ToUniversalTime() -gt $now -or $Certificate.NotAfter.ToUniversalTime() -le $now) { throw '本地测试证书尚未生效或已经过期。' }
    $codeSigning = $false
    foreach ($extension in $Certificate.Extensions) {
        if ($extension.Oid.Value -eq '2.5.29.19') {
            $constraints = [Security.Cryptography.X509Certificates.X509BasicConstraintsExtension]::new($extension, $extension.Critical)
            if ($constraints.CertificateAuthority) { throw '拒绝导入 CA 证书；这里只允许代码签名叶证书。' }
        }
        if ($extension.Oid.Value -eq '2.5.29.37') {
            $usage = [Security.Cryptography.X509Certificates.X509EnhancedKeyUsageExtension]::new($extension, $extension.Critical)
            foreach ($oid in $usage.EnhancedKeyUsages) { if ($oid.Value -eq '1.3.6.1.5.5.7.3.3') { $codeSigning = $true } }
        }
        if ($extension.Oid.Value -eq '2.5.29.15') {
            $usage = [Security.Cryptography.X509Certificates.X509KeyUsageExtension]::new($extension, $extension.Critical)
            $forbidden = [Security.Cryptography.X509Certificates.X509KeyUsageFlags]::KeyCertSign -bor [Security.Cryptography.X509Certificates.X509KeyUsageFlags]::CrlSign
            if (($usage.KeyUsages -band $forbidden) -ne 0) { throw '拒绝具有证书签发权限的证书。' }
        }
    }
    if (-not $codeSigning) { throw '公共证书缺少代码签名 EKU。' }
}

function Assert-Hash([string]$Path, [string]$Expected, [string]$Label) {
    if ($Expected -notmatch '\A[0-9a-fA-F]{64}\z') { throw "$Label 的 SHA-256 清单格式不正确。" }
    if (-not [IO.File]::Exists($Path)) { throw "缺少$Label：$Path" }
    $stream = [IO.File]::OpenRead($Path)
    $hasher = [Security.Cryptography.SHA256]::Create()
    try { $actual = [BitConverter]::ToString($hasher.ComputeHash($stream)).Replace('-', '') }
    finally { $hasher.Dispose(); $stream.Dispose() }
    if ($actual -ine $Expected) { throw "$Label 校验失败：文件可能损坏或已被修改。" }
}

function Initialize-SignatureVerifier {
    Add-Type -AssemblyName System.Security
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    if ('CS2Toolkit.LocalPackageTrust' -as [type]) { return }
    Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
namespace CS2Toolkit {
    public static class LocalPackageTrust {
        [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
        private struct FileInfo {
            public uint Size;
            [MarshalAs(UnmanagedType.LPWStr)] public string Path;
            public IntPtr File;
            public IntPtr Subject;
        }
        [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
        private struct TrustData {
            public uint Size;
            public IntPtr Policy;
            public IntPtr Sip;
            public uint Ui;
            public uint Revocation;
            public uint Choice;
            public IntPtr FileInfo;
            public uint StateAction;
            public IntPtr State;
            public IntPtr Url;
            public uint Flags;
            public uint Context;
            public IntPtr SignatureSettings;
        }
        [DllImport("wintrust.dll", ExactSpelling = true, CharSet = CharSet.Unicode)]
        private static extern int WinVerifyTrust(IntPtr window, ref Guid action, ref TrustData data);
        public static int VerifyOffline(string path) {
            var file = new FileInfo { Size = (uint)Marshal.SizeOf(typeof(FileInfo)), Path = path };
            IntPtr pointer = Marshal.AllocHGlobal(Marshal.SizeOf(typeof(FileInfo)));
            var data = new TrustData {
                Size = (uint)Marshal.SizeOf(typeof(TrustData)), Ui = 2, Choice = 1,
                FileInfo = pointer, StateAction = 1,
                // WTD_REVOCATION_CHECK_NONE | WTD_CACHE_ONLY_URL_RETRIEVAL.
                Flags = 0x10u | 0x1000u
            };
            Guid action = new Guid("00AAC56B-CD44-11d0-8CC2-00C04FC295EE");
            Marshal.StructureToPtr(file, pointer, false);
            try { return WinVerifyTrust(new IntPtr(-1), ref action, ref data); }
            finally {
                data.StateAction = 2;
                WinVerifyTrust(new IntPtr(-1), ref action, ref data);
                Marshal.DestroyStructure(pointer, typeof(FileInfo));
                Marshal.FreeHGlobal(pointer);
            }
        }
    }
}
'@
}

function Read-SignedPackage([string]$Path) {
    $zip = [IO.Compression.ZipFile]::OpenRead($Path)
    try {
        $signatureEntry = $zip.GetEntry('AppxSignature.p7x')
        if ($null -eq $signatureEntry -or $signatureEntry.Length -lt 5 -or $signatureEntry.Length -gt 1048576) { throw '应用包没有有效的 APPX 签名。' }
        $stream = $signatureEntry.Open()
        $memory = [IO.MemoryStream]::new()
        try { $stream.CopyTo($memory); $signatureBytes = $memory.ToArray() }
        finally { $stream.Dispose(); $memory.Dispose() }
        if ([Text.Encoding]::ASCII.GetString($signatureBytes, 0, 4) -cne 'PKCX') { throw '应用包签名格式不正确。' }
        $cmsBytes = [byte[]]::new($signatureBytes.Length - 4)
        [Array]::Copy($signatureBytes, 4, $cmsBytes, 0, $cmsBytes.Length)
        $cms = [Security.Cryptography.Pkcs.SignedCms]::new()
        $cms.Decode($cmsBytes)
        if ($cms.SignerInfos.Count -ne 1 -or $null -eq $cms.SignerInfos[0].Certificate) { throw '应用包签名者不唯一或缺少签名证书。' }
        # true verifies the cryptographic signature without building a trust chain or using the network.
        $cms.CheckSignature($true)
        $entry = $zip.GetEntry('AppxManifest.xml')
        if ($null -eq $entry -or $entry.Length -gt 262144) { throw '应用包清单缺失或超出限制。' }
        $settings = [Xml.XmlReaderSettings]::new()
        $settings.DtdProcessing = [Xml.DtdProcessing]::Prohibit
        $settings.XmlResolver = $null
        $input = $entry.Open()
        $reader = [Xml.XmlReader]::Create($input, $settings)
        try { $xml = [Xml.XmlDocument]::new(); $xml.XmlResolver = $null; $xml.Load($reader) }
        finally { $reader.Dispose(); $input.Dispose() }
        return [pscustomobject]@{ Certificate = $cms.SignerInfos[0].Certificate; Manifest = $xml }
    }
    finally { $zip.Dispose() }
}

function Test-MachineTrust([Security.Cryptography.X509Certificates.X509Certificate2]$Certificate) {
    $store = [Security.Cryptography.X509Certificates.X509Store]::new('TrustedPeople', 'LocalMachine')
    try {
        $store.Open([Security.Cryptography.X509Certificates.OpenFlags]::ReadOnly)
        $matches = $store.Certificates.Find([Security.Cryptography.X509Certificates.X509FindType]::FindByThumbprint, $Certificate.Thumbprint, $false)
        foreach ($candidate in $matches) {
            if ([Convert]::ToBase64String($candidate.RawData) -ceq [Convert]::ToBase64String($Certificate.RawData)) { return $true }
        }
        return $false
    }
    finally { $store.Close() }
}

function Assert-InstallationFiles {
    $manifestPath = Join-Path $PSScriptRoot 'installation.json'
    if (-not [IO.File]::Exists($manifestPath) -or ([IO.FileInfo]$manifestPath).Length -gt 65536) { throw '安装清单 installation.json 缺失或无效。' }
    $manifest = Get-Content -LiteralPath $manifestPath -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($manifest.schema -ne 1 -or $manifest.certificate_thumbprint -notmatch '\A[0-9a-fA-F]{40}\z') { throw '安装清单版本或证书指纹无效。' }
    $packagePath = Join-Path $PSScriptRoot 'CS2Toolkit.GameBar.appx'
    $certificatePath = Join-Path $PSScriptRoot 'CS2Toolkit.GameBar.cer'
    Assert-Hash $packagePath $manifest.package_sha256 '应用包'
    Assert-Hash $certificatePath $manifest.certificate_sha256 '公共证书'
    $certificateBytes = [IO.File]::ReadAllBytes($certificatePath)
    if ($certificateBytes.Length -gt 16384) { throw '公共证书文件过大。' }
    $certificate = [Security.Cryptography.X509Certificates.X509Certificate2]::new($certificateBytes)
    Assert-LeafCertificate $certificate
    if ($certificate.Thumbprint -ine $manifest.certificate_thumbprint) { throw '公共证书指纹与安装清单不一致。' }
    Initialize-SignatureVerifier
    $package = Read-SignedPackage $packagePath
    if ($package.Certificate.Thumbprint -ine $certificate.Thumbprint) { throw '应用包签名证书与公共证书不一致。' }
    if ($package.Manifest.Package.Identity.Name -cne 'CS2Toolkit.GameBar' -or $package.Manifest.Package.Identity.Publisher -cne 'CN=CS2ToolkitLocalTest' -or $package.Manifest.Package.Identity.ProcessorArchitecture -cne 'x64') { throw '应用包身份不符合 CS2Toolkit.GameBar x64。' }
    $trustCode = [CS2Toolkit.LocalPackageTrust]::VerifyOffline($packagePath)
    # Before importing our leaf, only missing-root/chain trust is acceptable; hash/policy/signature errors are rejected.
    if ($trustCode -ne 0 -and $trustCode -ne -2146762487 -and $trustCode -ne -2146762486) { throw ('应用包签名校验失败，WinTrust={0:X8}。' -f $trustCode) }
    $dependencies = @($manifest.dependencies)
    if ($dependencies.Count -gt 10 -or ($dependencies.Count -eq 1 -and $null -eq $dependencies[0])) { throw '依赖清单无效。' }
    $names = @{}
    $dependencyPaths = @()
    $dependencyRecords = @()
    foreach ($dependency in $dependencies) {
        if ($dependency.name -notmatch '\A[A-Za-z0-9._-]+\.appx\z' -or $names.ContainsKey($dependency.name)) { throw '依赖文件名重复或不安全。' }
        $names[$dependency.name] = $true
        $path = Join-Path (Join-Path $PSScriptRoot 'Dependencies\x64') $dependency.name
        Assert-Hash $path $dependency.sha256 ('依赖 ' + $dependency.name)
        $signed = Read-SignedPackage $path
        if ($signed.Certificate.Subject -notmatch '(?:^|,\s*)O=Microsoft Corporation(?:,|$)' -or [CS2Toolkit.LocalPackageTrust]::VerifyOffline($path) -ne 0) { throw ('Microsoft 依赖签名无效：' + $dependency.name) }
        $dependencyPaths += $path
        $identity = $signed.Manifest.Package.Identity
        $dependencyRecords += [pscustomobject]@{
            Path = $path; Name = [string]$identity.Name; Version = [version]$identity.Version
            Architecture = [string]$identity.ProcessorArchitecture; Publisher = [string]$identity.Publisher
        }
    }
    return [pscustomobject]@{
        PackagePath = $packagePath; Certificate = $certificate; CertificateBytes = $certificateBytes
        CertificateHash = [string]$manifest.certificate_sha256; DependencyPaths = [string[]]$dependencyPaths
        DependencyRecords = @($dependencyRecords)
        Trusted = (Test-MachineTrust $certificate); SignatureTrustCode = $trustCode
    }
}

function Get-DependencyInstallPlan([object[]]$Dependencies) {
    $paths = @()
    $status = @()
    foreach ($dependency in $Dependencies) {
        # Query only the original/current user, and require the same signed package identity.
        $satisfied = $false
        foreach ($installed in @(Get-AppxPackage -Name $dependency.Name -ErrorAction Stop)) {
            if ($installed.Name -ceq $dependency.Name -and $installed.Publisher -ieq $dependency.Publisher -and
                [string]$installed.Architecture -ieq $dependency.Architecture -and [version]$installed.Version -ge $dependency.Version) {
                $satisfied = $true
                break
            }
        }
        if (-not $satisfied) { $paths += $dependency.Path }
        $status += [pscustomobject]@{
            name = $dependency.Name; minimum_version = [string]$dependency.Version; architecture = $dependency.Architecture
            action = $(if ($satisfied) { 'already_satisfied' } else { 'install_required' })
        }
    }
    return [pscustomobject]@{ Paths = [string[]]$paths; Status = @($status) }
}

function Import-LeafWithElevation($Validation) {
    # Embed public DER bytes, not a mutable file path or a private key, in the fixed-purpose elevated command.
    $encodedCertificate = [Convert]::ToBase64String($Validation.CertificateBytes)
    $thumbprint = $Validation.Certificate.Thumbprint
    $expectedHash = $Validation.CertificateHash
    $leafValidation = ${function:Assert-LeafCertificate}.ToString()
    $command = @"
`$ErrorActionPreference = 'Stop'
function Assert-LeafCertificate { $leafValidation }
try {
    `$bytes = [Convert]::FromBase64String('$encodedCertificate')
    `$sha = [Security.Cryptography.SHA256]::Create()
    try { `$actualHash = [BitConverter]::ToString(`$sha.ComputeHash(`$bytes)).Replace('-', '') } finally { `$sha.Dispose() }
    if (`$actualHash -ine '$expectedHash') { throw 'Certificate SHA-256 mismatch.' }
    `$certificate = [Security.Cryptography.X509Certificates.X509Certificate2]::new(`$bytes)
    Assert-LeafCertificate `$certificate
    if (`$certificate.Thumbprint -ine '$thumbprint') { throw 'Certificate thumbprint mismatch.' }
    `$store = [Security.Cryptography.X509Certificates.X509Store]::new('TrustedPeople', 'LocalMachine')
    try { `$store.Open([Security.Cryptography.X509Certificates.OpenFlags]::ReadWrite); `$store.Add(`$certificate) } finally { `$store.Close() }
    exit 0
} catch { exit 1 }
"@
    $encodedCommand = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($command))
    $powershell = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
    try {
        $process = Start-Process -FilePath $powershell -ArgumentList @('-NoProfile', '-NonInteractive', '-EncodedCommand', $encodedCommand) -Verb RunAs -WindowStyle Hidden -Wait -PassThru
        $script:InstallationStage = 'certificate_import_result'
        if ($process.ExitCode -ne 0 -or -not (Test-MachineTrust $Validation.Certificate)) { throw ('导入公共叶证书失败，应用尚未安装。子进程退出码：' + $process.ExitCode) }
    }
    catch { throw [InvalidOperationException]::new(('证书信任未完成（可能取消了管理员确认）。' + $_.Exception.Message), $_.Exception) }
}

try {
    $validation = Assert-InstallationFiles
    $script:InstallationStage = 'select_dependencies'
    $plan = Get-DependencyInstallPlan $validation.DependencyRecords
    if ($ValidateOnly) {
        [pscustomobject]@{ valid = $true; package = 'CS2Toolkit.GameBar.appx'; certificate_thumbprint = $validation.Certificate.Thumbprint; trusted_people = $validation.Trusted; signature_trust_code = $validation.SignatureTrustCode; dependencies = @($validation.DependencyPaths | ForEach-Object { [IO.Path]::GetFileName($_) }); dependencies_to_install = @($plan.Paths | ForEach-Object { [IO.Path]::GetFileName($_) }); dependency_status = $plan.Status } | ConvertTo-Json -Depth 5 -Compress
        exit 0
    }
    $script:InstallationStage = 'import_certificate'
    if (-not $validation.Trusted) { Import-LeafWithElevation $validation }
    # Revalidate all package/dependency bytes immediately before current-user deployment.
    $script:InstallationStage = 'revalidate_files'
    $validation = Assert-InstallationFiles
    if (-not $validation.Trusted -or $validation.SignatureTrustCode -ne 0) { throw '公共证书信任校验未通过，未安装应用。' }
    $script:InstallationStage = 'select_dependencies'
    $plan = Get-DependencyInstallPlan $validation.DependencyRecords
    $arguments = @{ Path = $validation.PackagePath; ErrorAction = 'Stop' }
    if ($plan.Paths.Count -gt 0) { $arguments.DependencyPath = $plan.Paths }
    $script:InstallationStage = 'install_package'
    Add-AppxPackage @arguments
    [pscustomobject]@{ valid = $true; installed = $true; stage = 'completed'; dependency_status = $plan.Status } | ConvertTo-Json -Depth 5 -Compress
    try { [Console]::Out.Flush() } catch { }
    if ($NoDialogs) { exit 0 }
    Add-Type -AssemblyName System.Windows.Forms
    [void][Windows.Forms.MessageBox]::Show("安装完成。`r`n`r`n1. 按 Win + G。`r`n2. 小组件菜单 → CS2 工具箱 · 全屏覆盖。`r`n3. 点击固定图标。`r`n4. 在 Game Bar 顶部启用鼠标穿透。`r`n5. 返回游戏后再按 Win + G 收起设置。", 'CS2 工具箱 · 全屏覆盖', 'OK', 'Information')
    exit 0
}
catch {
    $failure = $_
    $message = $_.Exception.Message
    $message = $message.Replace($PSScriptRoot, '<安装目录>')
    if ($env:USERPROFILE) { $message = $message.Replace($env:USERPROFILE, '<用户目录>') }
    $chain = @()
    $exception = $failure.Exception
    for ($depth = 0; $null -ne $exception -and $depth -lt 5; $depth++) {
        $detail = $exception.Message.Replace($PSScriptRoot, '<安装目录>')
        if ($env:USERPROFILE) { $detail = $detail.Replace($env:USERPROFILE, '<用户目录>') }
        $entry = [ordered]@{ type = $exception.GetType().FullName; message = $detail; hresult = ('{0:X8}' -f $exception.HResult) }
        if ($exception -is [ComponentModel.Win32Exception]) { $entry['native_error_code'] = $exception.NativeErrorCode }
        $chain += [pscustomobject]$entry
        $exception = $exception.InnerException
    }
    [pscustomobject]@{ valid = $false; installed = $false; stage = $script:InstallationStage; error = $message; exception_type = $failure.Exception.GetType().FullName; script_line = $failure.InvocationInfo.ScriptLineNumber; hresult = ('{0:X8}' -f $failure.Exception.HResult); exception_chain = $chain } | ConvertTo-Json -Depth 6 -Compress
    try { [Console]::Out.Flush() } catch { }
    if ($ValidateOnly -or $NoDialogs) { exit 1 }
    try { Add-Type -AssemblyName System.Windows.Forms; [void][Windows.Forms.MessageBox]::Show($message, 'CS2 工具箱 · 全屏覆盖安装失败', 'OK', 'Error') }
    catch { Write-Error $message }
    exit 1
}
