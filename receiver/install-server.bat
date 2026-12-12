@echo off
chcp 65001 >nul
title LANCast 接收端安装服务
cd /d "%~dp0"

set APK=%~dp0LANCast-receiver.apk
if not exist "%APK%" (
    echo [错误] 未找到 LANCast-receiver.apk
    echo 请先运行 build-apk.bat 编译，或确认 APK 已放在本目录。
    pause
    exit /b 1
)

echo ============================================
echo  LANCast 接收端安装服务
echo ============================================
echo.
echo 本机局域网 IP:
for /f "tokens=2 delims=:" %%a in ('ipconfig ^| findstr /c:"IPv4"') do echo   http://%%a:8899/
echo.
echo 在投影仪上打开浏览器，访问上面的地址，下载 APK 并安装。
echo 按 Ctrl+C 停止服务。
echo ============================================
echo.

python -m http.server 8899 --bind 0.0.0.0
pause
