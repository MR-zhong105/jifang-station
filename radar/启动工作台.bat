@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo 正在启动 AI 内容雷达工作台...
echo 浏览器将自动打开 http://127.0.0.1:8765
echo 关闭此窗口即停止服务。
echo.
python app.py
pause
