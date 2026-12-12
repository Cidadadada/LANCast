@echo off
chcp 65001 >nul
title LANCast 崩溃日志抓取
cd /d "%~dp0"

set ADB=%~dp0..\.buildtools\android-sdk\platform-tools\adb.exe
if not exist "%ADB%" (
    echo [错误] 未找到 adb：%ADB%
    pause
    exit /b 1
)

echo ============================================
echo  LANCast 崩溃日志抓取
echo ============================================
echo.
echo 使用前请在手机上：
echo   1. 设置 - 关于手机 - 连点「版本号」7次开启开发者选项
echo   2. 开发者选项 - 开启「USB 调试」
echo   3. 用数据线连接电脑，手机上点「允许」
echo.
echo 然后按任意键开始抓取，同时在手机上打开 LANCast App，
echo 复现一次连接操作（输入 IP - 手动连接）。
echo 抓到结果后按 Ctrl+C 停止。
echo ============================================
pause >nul

"%ADB%" logcat -c
"%ADB%" logcat -v time LANCast:V AndroidRuntime:E *:S > "%~dp0crash-log.txt" 2>&1
echo.
echo 日志已保存到：%~dp0crash-log.txt
pause
