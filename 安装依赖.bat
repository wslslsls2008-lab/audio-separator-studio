@echo off
chcp 65001 >nul
rem 安装/重装依赖（换新电脑时使用）。本文件请以 UTF-8（无 BOM）编码保存。
cd /d "%~dp0"

echo 正在安装依赖（pip install -r requirements.txt）...
echo 视网络情况可能需要几分钟，请耐心等待。
echo.
pip install -r requirements.txt
if errorlevel 1 (
    echo.
    echo [错误] 安装失败。请检查：
    echo   1. python / pip 是否已加入 PATH（命令行输入 python --version 测试）
    echo   2. 网络是否可用（必要时配置 pip 镜像源，如 -i https://pypi.tuna.tsinghua.edu.cn/simple）
    pause
    exit /b 1
)

echo.
echo ============================================
echo  基础依赖安装完成。可选增强功能按需手动安装：
echo.
echo  [MDX 模式 / 集成模式]
echo    pip install audio-separator
echo    并下载模型 models/UVR-MDX-NET-Inst_HQ_3.onnx（约 64MB，见 README）
echo.
echo  [GPU 加速 - 可选，与 CPU 版 onnxruntime 冲突，二选一]
echo    pip install onnxruntime-gpu   （需 CUDA 12.x + cuDNN 9）
echo.
echo  [4 轨模式 / 集成模式 - demucs，体积较大]
echo    pip install demucs
echo    （依赖 torch；未安装时 2stem 模式仍可正常使用）
echo ============================================
echo.
echo 提示：MDX 模型缺失时，服务会在首次使用时尝试自动联网下载（需可访问 GitHub）。
pause
exit /b 0
