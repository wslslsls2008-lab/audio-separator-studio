@echo off
chcp 65001 >nul
setlocal enabledelayedexpansion
rem 停止音频分轨工具后台服务。本文件请以 UTF-8（无 BOM）编码保存。

echo 正在查找监听 8765 端口的进程...
set "TARGET_PID="
for /f "tokens=5" %%a in ('netstat -ano ^| findstr ":8765" ^| findstr "LISTENING"') do set "TARGET_PID=%%a"

if "!TARGET_PID!"=="" (
    echo 未检测到正在运行的分轨服务：8765 端口当前没有监听进程。
    pause
    exit /b 0
)

echo 找到服务进程 PID=!TARGET_PID! ，正在结束...
taskkill /PID !TARGET_PID! /F >nul 2>nul
if errorlevel 1 (
    echo [错误] 结束进程 !TARGET_PID! 失败，请右键“以管理员身份运行”本脚本后重试。
    pause
    exit /b 1
)

rem 再次确认端口已释放
set "STILL="
for /f "tokens=5" %%a in ('netstat -ano ^| findstr ":8765" ^| findstr "LISTENING"') do set "STILL=%%a"
if "!STILL!"=="" (
    echo 分轨服务已停止，8765 端口已释放。
) else (
    echo [警告] 8765 端口仍被监听，PID=!STILL! 。该进程可能不是分轨工具，
    echo        请自行确认后在任务管理器中处理。
)
pause
exit /b 0
