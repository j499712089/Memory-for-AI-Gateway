# 取消开机自启（不会停止正在运行的服务；要停服务请运行 stop.bat）
# 用法：powershell -ExecutionPolicy Bypass -File uninstall-autostart.ps1
$vbs = Join-Path ([Environment]::GetFolderPath('Startup')) 'MemoryGatewaySupervisor.vbs'
if (Test-Path $vbs) { Remove-Item $vbs; Write-Host "已移除启动文件夹脚本 $vbs" }
Unregister-ScheduledTask -TaskPath '\' -TaskName 'MemoryGatewaySupervisor' -Confirm:$false -ErrorAction SilentlyContinue
Write-Host "已删除计划任务 MemoryGatewaySupervisor（如果有）"
