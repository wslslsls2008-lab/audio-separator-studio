# -*- coding: utf-8 -*-
"""项目路径与运行参数（不含重依赖，app.py / engine.py / 测试共用）。

放在这里的原因：服务启动只需要 FastAPI，不必为了拿几个路径而导入 numpy/librosa；
engine.py 只在真正处理音频时才被导入。
"""
from __future__ import annotations

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
UPLOAD_DIR = BASE_DIR / "uploads"
OUTPUT_DIR = BASE_DIR / "output"
STATIC_DIR = BASE_DIR / "static"
MODELS_DIR = BASE_DIR / "models"
MDX_WORKER = BASE_DIR / "mdx_worker.py"
MDX_TMP_DIR = OUTPUT_DIR / ".mdx_tmp"

APP_VERSION = "0.2.0"

TARGET_SR = 44100
ALLOWED_EXTS = {".mp3", ".wav", ".flac", ".m4a", ".ogg"}
MAX_UPLOAD_BYTES = 200 * 1024 * 1024   # 上传大小上限 200MB
UPLOAD_CHUNK = 1024 * 1024             # 分块写入块大小
MDX_TIMEOUT_S = 1800                   # mdx worker 子进程超时
DEFAULT_MDX_MODEL = "UVR-MDX-NET-Inst_HQ_3.onnx"

# 任务回收：超过 TTL 且已结束的任务会被后台线程删掉 uploads/ 与 output/ 下的对应文件。
# 只清理本服务登记过的任务，服务重启前留下的历史文件一律不动。
TASK_TTL_HOURS = float(os.environ.get("SEP_TASK_TTL_HOURS", "24"))
CLEANUP_INTERVAL_S = int(os.environ.get("SEP_CLEANUP_INTERVAL_S", "600"))
MAX_TASKS = int(os.environ.get("SEP_MAX_TASKS", "60"))

MODES = ("2stem", "4stem", "mdx", "ensemble")


class TaskCancelled(Exception):
    """任务被用户取消，由引擎在检查点抛出。"""
