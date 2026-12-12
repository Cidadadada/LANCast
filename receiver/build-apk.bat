@echo off
chcp 65001 >nul
title LANCast 接收端 APK 编译
cd /d "%~dp0"

set TOOLS=%~dp0..\.buildtools
set JAVA_HOME=%TOOLS%\jdk17
set ANDROID_HOME=%TOOLS%\android-sdk
set PATH=%JAVA_HOME%\bin;%TOOLS%\gradle-8.9\bin;%PATH%

if not exist "%JAVA_HOME%\bin\java.exe" (
    echo [错误] 未找到内置 JDK17：%JAVA_HOME%
    echo 首次使用请先按 README 说明下载工具链到 .buildtools 目录。
    pause
    exit /b 1
)
if not exist "%TOOLS%\gradle-8.9\bin\gradle.bat" (
    echo [错误] 未找到内置 Gradle：%TOOLS%\gradle-8.9
    pause
    exit /b 1
)

echo ============================================
echo  编译 LANCast 接收端 APK
echo ============================================
echo.

gradle assembleDebug --no-daemon
if errorlevel 1 (
    echo.
    echo [失败] 编译出错，请查看上方日志。
    pause
    exit /b 1
)

copy /Y app\build\outputs\apk\debug\app-debug.apk LANCast-receiver.apk >nul
echo.
echo [完成] APK 已生成：%~dp0LANCast-receiver.apk
echo.
pause
