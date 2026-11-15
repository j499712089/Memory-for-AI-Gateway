@echo off
chcp 65001 >nul
REM 停止守护进程及其托管的网关、worker、看板代理。开机自启仍保留，下次登录会再启动。
C:\Python314\python.exe "%~dp0supervisor\supervisor.py" stop
timeout /t 8 >nul
C:\Python314\python.exe "%~dp0supervisor\supervisor.py" status
pause
