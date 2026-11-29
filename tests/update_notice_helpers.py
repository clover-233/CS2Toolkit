"""Run the real installer while recording its OS notification boundary."""
import os
from pathlib import Path
import subprocess


def launch_recorded_installer(install_module, plan, base, *, fail_notice=False):
    script, plan = install_module.prepare_install_helpers(plan)
    wrapper = Path(base)/'record-notification.ps1'
    wrapper.write_text(r'''
function global:New-Object {
    [CmdletBinding()]
    param([Parameter(Position=0, Mandatory=$true)][string]$TypeName,
          [Parameter(Position=1)][object[]]$ArgumentList)
    if ($TypeName -eq 'System.Windows.Forms.NotifyIcon') {
        $icon = [PSCustomObject]@{ Text=''; Icon=$null; Visible=$false;
            BalloonTipTitle=''; BalloonTipText=''; BalloonTipIcon=$null }
        $icon | Add-Member ScriptMethod ShowBalloonTip {
            param($milliseconds)
            if ($env:CS2_NOTICE_FAIL -eq '1') { throw 'Notification transport unavailable' }
            $status = Get-Content -LiteralPath (Join-Path $env:CS2_NOTICE_CACHE 'install-result.json') -Raw -Encoding UTF8 | ConvertFrom-Json
            $record = @{ title=$this.BalloonTipTitle; text=$this.BalloonTipText;
                milliseconds=$milliseconds; installed_status=$status.status;
                entry_bytes=[Convert]::ToBase64String([IO.File]::ReadAllBytes($env:CS2_NOTICE_ENTRY)) }
            [IO.File]::WriteAllText($env:CS2_NOTICE_RECORD, ($record | ConvertTo-Json),
                                  (New-Object Text.UTF8Encoding($false)))
        }
        $icon | Add-Member ScriptMethod Dispose {
            if (Test-Path -LiteralPath $env:CS2_NOTICE_RECORD) {
                $record = Get-Content -LiteralPath $env:CS2_NOTICE_RECORD -Raw -Encoding UTF8 | ConvertFrom-Json
                $record | Add-Member NoteProperty disposed $true
                $record | Add-Member NoteProperty visible_at_dispose $this.Visible
                [IO.File]::WriteAllText($env:CS2_NOTICE_RECORD, ($record | ConvertTo-Json),
                                      (New-Object Text.UTF8Encoding($false)))
            }
        }
        return $icon
    }
    return Microsoft.PowerShell.Utility\New-Object @PSBoundParameters
}
function global:Start-Sleep { param([int]$Milliseconds, [int]$Seconds) }
& $env:CS2_NOTICE_HELPER -PlanPath $env:CS2_NOTICE_PLAN
''', encoding='utf-8')
    import json
    document = json.loads(Path(plan).read_text(encoding='utf-8'))
    environment = dict(os.environ, CS2_NOTICE_HELPER=str(script), CS2_NOTICE_PLAN=str(plan),
        CS2_NOTICE_CACHE=document['cache_root'], CS2_NOTICE_RECORD=str(Path(base)/'notice.json'),
        CS2_NOTICE_ENTRY=str(Path(document['install_root'])/document['entrypoint_alias']),
        CS2_NOTICE_FAIL='1' if fail_notice else '0')
    with (Path(base)/'helper.stdout.log').open('wb') as output, (Path(base)/'helper.stderr.log').open('wb') as error:
        return subprocess.Popen(['powershell.exe', '-NoLogo', '-NoProfile', '-NonInteractive', '-STA',
            '-ExecutionPolicy', 'Bypass', '-WindowStyle', 'Hidden', '-File', str(wrapper)],
            env=environment, creationflags=subprocess.CREATE_NO_WINDOW,
            stdin=subprocess.DEVNULL, stdout=output, stderr=error)
