import base64
import ctypes
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from app.logic import gamebar_install as install


def encoded_command(text):
    return base64.b64encode(text.encode('utf-16le')).decode('ascii')


def contaminated_environment(directory):
    """Mimic a Core Utility manifest shadowing Desktop's Get-FileHash script function."""
    module = Path(directory) / 'poison modules/Microsoft.PowerShell.Utility'
    module.mkdir(parents=True)
    shell_root = install.windows_powershell().parent
    assembly = str(shell_root / 'Microsoft.PowerShell.Commands.Utility.dll').replace("'", "''")
    (module / 'Microsoft.PowerShell.Utility.psd1').write_text(
        "@{ModuleVersion='7.0.0';GUID='69e20fad-20b7-482e-866a-bec578361052';"
        "NestedModules=@('" + assembly + "');CmdletsToExport=@('Get-FileHash','ConvertFrom-Json','ConvertTo-Json','Add-Type');"
        "FunctionsToExport=@();AliasesToExport=@()}", encoding='utf-8-sig')
    environment = {key: value for key, value in os.environ.items() if key.upper() != 'PSMODULEPATH'}
    environment['psModulePath'] = str(module.parent) + ';' + str(shell_root / 'Modules')
    return environment


class GameBarInstallTests(unittest.TestCase):
    def test_clean_child_environment_removes_ps7_module_path_case_insensitively(self):
        original = {'psModulePath': 'PS7 modules', 'PATH': r'C:\Windows\System32', 'KEEP': 'value'}
        cleaned = install.clean_external_environment(original)
        self.assertFalse(any(key.upper() == 'PSMODULEPATH' for key in cleaned))
        self.assertEqual(cleaned['KEEP'], 'value')
        self.assertEqual(original['psModulePath'], 'PS7 modules')

    def test_frozen_paths_removed_without_removing_similarly_named_neighbour(self):
        original = {'Path': r'E:\工具箱\_internal;E:\工具箱\_internal\PySide6;E:\工具箱\_internal-extra;C:\Windows\System32'}
        cleaned = install.clean_external_environment(original, bundle_dir=r'E:\工具箱\_internal')
        self.assertEqual(cleaned['PATH'], r'E:\工具箱\_internal-extra;C:\Windows\System32')

    def test_non_frozen_environment_keeps_unrelated_path(self):
        cleaned = install.clean_external_environment({'PATH': r'C:\one;D:\two'}, bundle_dir='')
        self.assertEqual(cleaned['PATH'], r'C:\one;D:\two')

    def test_external_spawn_cleans_environment_and_restores_dll_directory(self):
        with patch.object(install, '_get_dll_directory', return_value=r'E:\bundle'), \
             patch.object(install, '_set_dll_directory') as setter, \
             patch.object(install.subprocess, 'Popen', return_value='process') as popen:
            process = install.start_external_process(['program.exe'], env={'PSModulePath': 'poison', 'PATH': ''})
        self.assertEqual(process, 'process')
        self.assertNotIn('PSModulePath', popen.call_args.kwargs['env'])
        if sys.platform == 'win32':
            self.assertEqual(setter.call_args_list, [unittest.mock.call(None), unittest.mock.call(r'E:\bundle')])

    def test_dll_directory_restored_when_spawn_fails(self):
        with patch.object(install, '_get_dll_directory', return_value=r'E:\bundle'), \
             patch.object(install, '_set_dll_directory') as setter, \
             patch.object(install.subprocess, 'Popen', side_effect=OSError('spawn failed')):
            with self.assertRaises(OSError):
                install.start_external_process(['missing.exe'])
        if sys.platform == 'win32':
            self.assertEqual(setter.call_args_list[-1], unittest.mock.call(r'E:\bundle'))

    @unittest.skipUnless(os.name == 'nt', 'Windows installer')
    def test_widget_launcher_uses_absolute_windows_powershell_without_policy_override(self):
        with tempfile.TemporaryDirectory() as directory:
            helper = Path(directory) / '有空格 installer.ps1'
            helper.write_text('exit 0', encoding='utf-8-sig')
            with patch.object(install, 'start_external_process', return_value='process') as start:
                self.assertEqual(install.start_widget_installer(helper, validate_only=True, no_dialogs=True), 'process')
            args = start.call_args.args[0]
            self.assertEqual(Path(args[0]), install.windows_powershell())
            self.assertTrue(Path(args[0]).is_absolute())
            self.assertEqual(args[args.index('-File') + 1], str(helper))
            self.assertIn('-ValidateOnly', args)
            self.assertIn('-NoDialogs', args)
            self.assertNotIn('-ExecutionPolicy', args)
            self.assertEqual(start.call_args.kwargs['cwd'], str(Path(args[0]).parent))

    def test_missing_installer_is_a_clear_startup_failure(self):
        with self.assertRaises(FileNotFoundError):
            install.start_widget_installer(Path('missing-installer.ps1'))

    @unittest.skipUnless(os.name == 'nt', 'Windows PowerShell module reproduction')
    def test_real_child_recovers_commands_from_contaminated_module_environment(self):
        with tempfile.TemporaryDirectory() as directory:
            dirty = contaminated_environment(directory)
            raw = subprocess.run([str(install.windows_powershell()), '-NoProfile', '-NonInteractive', '-EncodedCommand',
                                  encoded_command("$ErrorActionPreference='Stop'; Get-Command Get-FileHash -ErrorAction Stop | Out-Null")],
                                 env=dirty, capture_output=True, timeout=30, creationflags=subprocess.CREATE_NO_WINDOW)
            # Some Windows PS builds append their default module directory even
            # to an invalid value. Recovery must work whether they do or not.
            command = """$ErrorActionPreference='Stop';$ProgressPreference='SilentlyContinue';[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false)
$names=@('Get-FileHash','ConvertFrom-Json','Add-Type','Get-AppxPackage')
$result=@();foreach($name in $names){$result+=@{name=$name;module=(Get-Command $name -ErrorAction Stop).ModuleName}}
ConvertTo-Json -InputObject $result -Compress"""
            child = install.start_external_process(
                [str(install.windows_powershell()), '-NoProfile', '-NonInteractive', '-EncodedCommand', encoded_command(command)],
                env=dirty, stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=subprocess.CREATE_NO_WINDOW)
            stdout, stderr = child.communicate(timeout=30)
            self.assertEqual(child.returncode, 0, stderr.decode('utf-8', 'replace'))
            self.assertEqual(len(json.loads(stdout.decode('utf-8-sig'))), 4)

    @unittest.skipUnless(os.name == 'nt', 'Windows DLL search inheritance')
    def test_real_child_does_not_inherit_bundle_dll_directory_and_parent_restores(self):
        command = r'''$ErrorActionPreference='Stop';$ProgressPreference='SilentlyContinue'
Add-Type -TypeDefinition 'using System;using System.Text;using System.Runtime.InteropServices;public static class DllProbe{[DllImport("kernel32.dll",CharSet=CharSet.Unicode)]static extern uint GetDllDirectoryW(uint n,StringBuilder p);public static string Read(){var b=new StringBuilder(32768);GetDllDirectoryW(32768,b);return b.ToString();}}'
[Console]::WriteLine([DllProbe]::Read())'''
        previous = install._get_dll_directory()
        with tempfile.TemporaryDirectory() as directory:
            try:
                install._set_dll_directory(directory)
                child = install.start_external_process(
                    [str(install.windows_powershell()), '-NoProfile', '-NonInteractive', '-EncodedCommand', encoded_command(command)],
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=subprocess.CREATE_NO_WINDOW)
                stdout, stderr = child.communicate(timeout=30)
                self.assertEqual(child.returncode, 0, stderr.decode('utf-8', 'replace'))
                self.assertEqual(stdout.decode('utf-8-sig').strip(), '')
                self.assertEqual(install._get_dll_directory(), directory)
            finally:
                install._set_dll_directory(previous)

    @unittest.skipUnless(os.name == 'nt', 'Windows PowerShell helper')
    def test_installer_sha256_does_not_require_get_filehash(self):
        helper = Path(__file__).resolve().parents[1] / 'gamebar/Install-Widget.ps1'
        with tempfile.TemporaryDirectory() as directory:
            asset = Path(directory) / 'payload.bin'
            asset.write_bytes(b'known local payload')
            script = Path(directory) / 'check.ps1'
            script.write_text('''param($Helper,$Asset,$Expected)
$ErrorActionPreference='Stop';$t=$null;$e=$null
$ast=[Management.Automation.Language.Parser]::ParseFile($Helper,[ref]$t,[ref]$e)
foreach($f in $ast.FindAll({param($n)$n -is [Management.Automation.Language.FunctionDefinitionAst]},$false)){Invoke-Expression $f.Extent.Text}
function Get-FileHash {throw 'Get-FileHash must not be required'}
Assert-Hash $Asset $Expected 'test payload'
[Console]::WriteLine('ok')
''', encoding='utf-8-sig')
            child = install.start_external_process(
                [str(install.windows_powershell()), '-NoProfile', '-NonInteractive', '-File', str(script),
                 '-Helper', str(helper), '-Asset', str(asset), '-Expected', hashlib.sha256(asset.read_bytes()).hexdigest()],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=subprocess.CREATE_NO_WINDOW)
            stdout, stderr = child.communicate(timeout=30)
            self.assertEqual(child.returncode, 0, stderr.decode('utf-8', 'replace'))
            self.assertIn(b'ok', stdout)

    @unittest.skipUnless(os.name == 'nt', 'Windows PowerShell helper')
    def test_validate_only_on_real_signed_bundle_with_contaminated_environment(self):
        bundle = os.environ.get('CS2TOOLKIT_GAMEBAR_TEST_BUNDLE')
        if not bundle:
            self.skipTest('Set CS2TOOLKIT_GAMEBAR_TEST_BUNDLE to the signed local fixture')
        helper = Path(__file__).resolve().parents[1] / 'gamebar/Install-Widget.ps1'
        with tempfile.TemporaryDirectory() as directory:
            import shutil
            fixture = Path(directory) / 'signed fixture'
            shutil.copytree(bundle, fixture)
            shutil.copyfile(helper, fixture / 'Install-Widget.ps1')
            dirty = contaminated_environment(directory)
            # Direct invocation also checks the helper's own module bootstrap, independent of Python cleanup.
            result = subprocess.run([str(install.windows_powershell()), '-NoProfile', '-NonInteractive', '-File',
                                     str(fixture / 'Install-Widget.ps1'), '-ValidateOnly', '-NoDialogs'],
                                    env=dirty, capture_output=True, timeout=30, creationflags=subprocess.CREATE_NO_WINDOW)
            self.assertEqual(result.returncode, 0, result.stderr.decode('utf-8', 'replace') + result.stdout.decode('utf-8', 'replace'))
            self.assertTrue(json.loads(result.stdout.decode('utf-8-sig'))['valid'])


if __name__ == '__main__':
    unittest.main()
