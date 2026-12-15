@echo off
chcp 65001 >nul
setlocal
rem 启动音频分轨工具（双击即用）。本文件请以 UTF-8（无 BOM）编码保存。
set "APP_DIR=%~dp0"
set "URL=http://127.0.0.1:8765"

echo [1/3] 检测分轨服务是否已在运行...
call :probe
if not errorlevel 1 goto ready

echo [2/3] 未检测到服务，正在后台启动 app.py ...
where pythonw >nul 2>nul
if not errorlevel 1 (
    start "" /d "%APP_DIR%" pythonw app.py
) else (
    start "Audio Separator Server" /min /d "%APP_DIR%" python app.py
)

echo [3/3] 等待服务就绪（最多 180 秒）...
set /a tries=0
:waitloop
call :probe
if not errorlevel 1 goto ready
set /a tries+=1
if %tries% geq 180 goto timeout
ping -n 2 127.0.0.1 >nul
goto waitloop

:timeout
echo.
echo [错误] 等待 180 秒后服务仍未就绪，启动失败。
echo 可能原因：
echo   1. Python 不在 PATH 中（命令窗口输入 python 无法运行）
echo   2. 依赖未安装，请先双击本目录下的 安装依赖.bat
echo   3. 8765 端口被其他程序占用，请双击 停止分轨工具.bat 后重试
echo   4. 首次启动要导入科学计算库，慢机器可能超过 3 分钟，可再等一会儿后刷新浏览器
echo 详细报错可查看本目录下的 server_err.log（如有）
pause
exit /b 1

:ready
echo 服务已就绪，正在打开浏览器...
start "" "%URL%"
echo.
echo 服务已在后台运行，本窗口可以关闭。
echo 如需停止服务，请双击本目录下的 停止分轨工具.bat
pause
exit /b 0

:probe
powershell -NoProfile -Command "try { $r = Invoke-WebRequest -Uri 'http://127.0.0.1:8765/api/health' -UseBasicParsing -TimeoutSec 2; if ($r.StatusCode -eq 200) { exit 0 } else { exit 1 } } catch { exit 1 }"
exit /b %errorlevel%
