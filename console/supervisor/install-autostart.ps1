# 注册开机自启（两层，任一层都能在登录后拉起守护进程；守护进程有单实例锁，不会起两份）：
#  1. 启动文件夹脚本 MemoryGatewaySupervisor.vbs —— 不需要管理员，登录即启动
#  2. 计划任务 MemoryGatewaySupervisor —— 需要管理员运行本脚本；守护进程自己挂了 1 分钟后重试，
#     另每 5 分钟补位触发一次
# 守护进程负责在网关 / worker / 看板代理崩溃时自动重启它们。
# 用法：powershell -ExecutionPolicy Bypass -File install-autostart.ps1   （右键「以管理员身份运行」可同时注册计划任务）
$root = Split-Path -Parent $PSScriptRoot
$script = Join-Path $PSScriptRoot 'supervisor.py'
$pyw = 'C:\Python314\pythonw.exe'
if (-not (Test-Path $pyw)) { $pyw = (Get-Command pythonw.exe).Source }
$user = "$env:USERDOMAIN\$env:USERNAME"
$startup = [Environment]::GetFolderPath('Startup')

# 1. 启动文件夹
$vbs = Join-Path $startup 'MemoryGatewaySupervisor.vbs'
$cmd = '"' + $pyw + '" "' + $script + '" run'
$body = "' 记忆网关守护进程：登录后静默启动（由 F:\memory_console\supervisor\install-autostart.ps1 生成）`r`n" +
        "CreateObject(""WScript.Shell"").Run """ + $cmd.Replace('"', '""') + """, 0, False`r`n"
[IO.File]::WriteAllText($vbs, $body, [Text.Encoding]::Unicode)
Write-Host "已写入启动文件夹：$vbs"

# 旧的开机脚本指向不存在的 gateway\start-gateway.bat，留着只会失败；移到 run\retired 备查
$old = Join-Path $startup 'MemoryGateway.vbs'
if (Test-Path $old) {
    $dest = Join-Path $root 'run\retired'
    New-Item -ItemType Directory -Force -Path $dest | Out-Null
    Move-Item -Force $old (Join-Path $dest 'MemoryGateway.vbs')
    Write-Host "旧的启动脚本 MemoryGateway.vbs 已移到 $dest"
}

# 2. 计划任务（需要管理员）
try {
    $action = New-ScheduledTaskAction -Execute $pyw -Argument "`"$script`" run" -WorkingDirectory $root
    $trigger = New-ScheduledTaskTrigger -AtLogOn -User $user
    $trigger.Repetition = (New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval (New-TimeSpan -Minutes 5)).Repetition
    $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable `
        -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) `
        -MultipleInstances IgnoreNew -Hidden
    $principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
    Register-ScheduledTask -TaskPath '\' -TaskName 'MemoryGatewaySupervisor' -Action $action -Trigger $trigger `
        -Settings $settings -Principal $principal -Description '记忆网关守护进程：拉起 gateway.exe / worker.exe / 看板代理，崩溃自动重启。代码在 F:\memory_console' -Force -ErrorAction Stop | Out-Null
    Write-Host "已注册计划任务 MemoryGatewaySupervisor（守护进程自身崩溃也会被拉起）"
} catch {
    Write-Host "计划任务没注册上（$($_.Exception.Message.Trim())）。"
    Write-Host "启动文件夹已能保证开机自启；如需守护进程自身崩溃也自动拉起，请右键本脚本「以管理员身份运行」一次。"
}
