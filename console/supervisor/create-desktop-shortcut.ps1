# 在桌面建「记忆网关」快捷方式：双击打开看板，服务没开会先自动启动（不需要管理员）
# 用法：powershell -ExecutionPolicy Bypass -File create-desktop-shortcut.ps1
$root = Split-Path -Parent $PSScriptRoot
$sh = New-Object -ComObject WScript.Shell
$p = Join-Path ([Environment]::GetFolderPath('Desktop')) '记忆网关.lnk'
$l = $sh.CreateShortcut($p)
$l.TargetPath = Join-Path $root 'open-dashboard.vbs'
$l.WorkingDirectory = $root
$l.IconLocation = (Join-Path $PSScriptRoot 'memory-gateway.ico') + ',0'
$l.Description = '打开记忆网关看板（服务没开会先自动启动）'
$l.Save()
Write-Host "已在桌面创建：$p"
