@echo off
chcp 65001 >nul
REM 启动记忆网关全套服务（网关 + worker + 看板代理），由守护进程托管：崩溃自动重启。
REM 已注册开机自启时走计划任务（与开机启动是同一个实例）；没注册时直接用 pythonw 启动守护进程。
schtasks /query /tn "MemoryGatewaySupervisor" >nul 2>&1
if %errorlevel% equ 0 (
    schtasks /run /tn "MemoryGatewaySupervisor" >nul
    echo 已通过计划任务启动守护进程。
) else (
    start "" C:\Python314\pythonw.exe "%~dp0supervisor\supervisor.py" run
    echo 已直接启动守护进程（未注册开机自启，可运行 supervisor\install-autostart.ps1 注册）。
)
echo 十几秒后打开看板：http://127.0.0.1:8200/
echo 看板左下角的灯显示服务健康；日志在 %~dp0run\logs
timeout /t 5 >nul
