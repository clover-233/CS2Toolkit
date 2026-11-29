function Show-UpdateCompletionNotice {
    param([Parameter(Mandatory = $true)][string]$Version,
          [Parameter(Mandatory = $true)][string]$ExecutablePath)

    # The application has exited. Use only built-in Windows/.NET components;
    # keep this short-lived tray icon alive long enough to deliver the balloon.
    Add-Type -AssemblyName System.Windows.Forms
    Add-Type -AssemblyName System.Drawing
    $tray = $null
    $ownedIcon = $null
    try {
        $tray = New-Object -TypeName System.Windows.Forms.NotifyIcon
        try { $ownedIcon = [Drawing.Icon]::ExtractAssociatedIcon($ExecutablePath) } catch { }
        if ($null -eq $ownedIcon) { $ownedIcon = [Drawing.SystemIcons]::Information.Clone() }
        $tray.Icon = $ownedIcon
        $tray.Text = 'CS2 工具箱'
        $tray.BalloonTipTitle = 'CS2 工具箱更新完成'
        $tray.BalloonTipText = "$Version 已安装完成，请重新启动工具箱以使用新版本。"
        $tray.BalloonTipIcon = [Windows.Forms.ToolTipIcon]::Info
        $tray.Visible = $true
        $tray.ShowBalloonTip(10000)
        for ($index = 0; $index -lt 150; $index++) {
            [Windows.Forms.Application]::DoEvents()
            Start-Sleep -Milliseconds 200
        }
        return 'submitted'
    } finally {
        if ($null -ne $tray) {
            $tray.Visible = $false
            $tray.Dispose()
        }
        if ($null -ne $ownedIcon) { $ownedIcon.Dispose() }
    }
}
