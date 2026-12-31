@echo off
chcp 65001 >nul
echo 正在停止 AI 内容雷达后台服务...
powershell -NoProfile -Command "Get-CimInstance Win32_Process -Filter \"Name='pythonw.exe'\" | Where-Object { $_.CommandLine -like '*ai-content-radar*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }"
echo 已停止。（数据不会丢失，下次开机自动重启，或双击"启动工作台.bat"）
timeout /t 3 >nul
