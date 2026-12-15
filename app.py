# -*- coding: utf-8 -*-
"""音频分轨工具 —— 本地 Web 服务（FastAPI）。

四种分离引擎（实现见 engine.py）：
  2stem    引擎 A：中置声道提取（mid/side）+ librosa HPSS 谱掩码，纯 CPU、无需模型
  4stem    引擎 B：demucs htdemucs 四轨（人声/鼓/贝斯/其他）
  mdx      引擎 C：MDX-Net（audio-separator，子进程 worker 隔离同名包冲突）
  ensemble 引擎 D：demucs 人声与 MDX 人声逐帧中值融合

任务生命周期：uploaded → queued → processing → done / failed / cancelled
  - 提交分离后接口立即返回（202），重计算在后台线程 / 子进程执行，事件循环不阻塞；
  - 前端轮询 GET /api/tasks/{id} 拿真实阶段与进度；
  - 取消靠 threading.Event + demucs 分段回调 + 子进程终止三处检查点；
  - 过期任务由后台清理线程回收 uploads/ 与 output/ 下的对应文件。

本模块只依赖 FastAPI，engine.py 在真正处理音频时才导入，服务启动不必等科学计算库。
"""
from __future__ import annotations

import os
import sys

# pythonw（无控制台窗口启动）下 sys.stdout/stderr 为 None，uvicorn 日志写入会直接崩溃；
# 重定向到本目录日志文件，保证“双击启动分轨工具.bat”的隐藏窗口方式可用且有日志可查。
if sys.stdout is None:
    sys.stdout = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "server_out.log"), "a", encoding="utf-8", buffering=1)
if sys.stderr is None:
    sys.stderr = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "server_err.log"), "a", encoding="utf-8", buffering=1)

import importlib.metadata
import shutil
import tempfile
import threading
import time
import uuid
import zipfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import FastAPI, HTTPException, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from starlette.background import BackgroundTask

from config import (
    ALLOWED_EXTS,
    APP_VERSION,
    CLEANUP_INTERVAL_S,
    DEFAULT_MDX_MODEL,
    MAX_TASKS,
    MAX_UPLOAD_BYTES,
    MDX_TMP_DIR,
    MODELS_DIR,
    MODES,
    OUTPUT_DIR,
    STATIC_DIR,
    TARGET_SR,
    TASK_TTL_HOURS,
    UPLOAD_CHUNK,
    UPLOAD_DIR,
    TaskCancelled,
)

ENGINE_PROBE_TTL_S = 300

TASKS: dict[str, "Task"] = {}
TASKS_LOCK = threading.Lock()
EXECUTOR = ThreadPoolExecutor(max_workers=4, thread_name_prefix="sep")

_ENGINE_CACHE: dict[str, Any] = {"ts": 0.0, "data": None}
_ENGINE_LOCK = threading.Lock()

# 兼容旧调用方（tests / 外部脚本）从 app 直接取引擎函数；按需从 engine 导入。
_ENGINE_EXPORTS = {
    "default_mdx_model_path", "load_audio_stereo", "probe_duration", "resolve_ffmpeg",
    "run_mdx_worker", "save_track_wavs", "separate_2stem", "separate_4stem",
    "separate_ensemble", "separate_mdx", "soft_limit", "spectral_denoise",
}


def __getattr__(name: str) -> Any:
    if name in _ENGINE_EXPORTS:
        import engine

        return getattr(engine, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


# ---------------------------------------------------------------- 任务模型
@dataclass
class Task:
    task_id: str
    file: Path
    filename: str
    duration: float
    status: str = "uploaded"          # uploaded / queued / processing / done / failed / cancelled
    mode: str | None = None
    denoise: bool = False
    progress: float = 0.0
    stage: str = ""
    tracks: list = field(default_factory=list)
    error: str | None = None
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    cancel_event: threading.Event = field(default_factory=threading.Event)
    future: Any = None

    def touch(self) -> None:
        self.updated_at = time.time()

    def to_dict(self, with_tracks: bool = True) -> dict:
        data = {
            "task_id": self.task_id,
            "filename": self.filename,
            "status": self.status,
            "mode": self.mode,
            "denoise": self.denoise,
            "progress": round(self.progress, 4),
            "stage": self.stage,
            "duration": self.duration,
            "error": self.error,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }
        if with_tracks:
            data["tracks"] = self.tracks
        return data


class Reporter:
    """把引擎内部的阶段 / 进度写回任务，并提供取消检查点。"""

    def __init__(self, task: Task):
        self.task = task

    def __call__(self, stage: str, progress: float) -> None:
        self.task.stage = stage
        self.task.progress = max(0.0, min(1.0, float(progress)))
        self.task.touch()

    def check(self) -> None:
        if self.task.cancel_event.is_set():
            raise TaskCancelled("任务已取消")


def _get_task(task_id: str) -> Task:
    with TASKS_LOCK:
        task = TASKS.get(task_id)
    if task is None:
        raise HTTPException(404, "任务不存在，请先上传音频")
    return task


# ---------------------------------------------------------------- 引擎可用性
def _pkg_version(name: str) -> str | None:
    try:
        return importlib.metadata.version(name)
    except Exception:
        return None


def probe_engines(force: bool = False) -> dict:
    """探测四种模式是否可用（只读包元数据与文件，不导入重依赖，毫秒级）。"""
    now = time.time()
    with _ENGINE_LOCK:
        cached = _ENGINE_CACHE["data"]
        if not force and cached is not None and now - _ENGINE_CACHE["ts"] < ENGINE_PROBE_TTL_S:
            return cached

    demucs = _pkg_version("demucs")
    torch = _pkg_version("torch")
    separator = _pkg_version("audio-separator")
    onnxruntime = _pkg_version("onnxruntime-gpu") or _pkg_version("onnxruntime")
    model_path = MODELS_DIR / DEFAULT_MDX_MODEL
    model_ok = model_path.is_file()
    imageio_ffmpeg = _pkg_version("imageio-ffmpeg")

    has_demucs = bool(demucs and torch)
    has_mdx = bool(separator and model_ok)

    def _detail(ok: bool, ok_text: str, miss_text: str) -> str:
        return ok_text if ok else miss_text

    data = {
        "2stem": {
            "available": True,
            "detail": "纯 CPU 中置提取 + HPSS，无需模型与额外依赖",
        },
        "4stem": {
            "available": has_demucs,
            "detail": _detail(has_demucs, f"demucs {demucs} + torch {torch}",
                              "未安装 demucs / torch，执行 pip install demucs 后可用"),
        },
        "mdx": {
            "available": has_mdx,
            "detail": _detail(
                has_mdx,
                f"audio-separator {separator}，模型 {DEFAULT_MDX_MODEL}"
                + (f"，onnxruntime {onnxruntime}" if onnxruntime else ""),
                ("缺少模型文件 models/" + DEFAULT_MDX_MODEL) if not model_ok
                else "未安装 audio-separator，执行 pip install audio-separator 后可用",
            ),
        },
        "ensemble": {
            "available": has_demucs and has_mdx,
            "detail": _detail(has_demucs and has_mdx, "demucs 与 MDX 均就绪",
                              "需要同时具备 demucs 与 MDX（模型 + audio-separator）"),
        },
        "ffmpeg": {
            "path": shutil.which("ffmpeg"),
            "imageio_ffmpeg": imageio_ffmpeg,
            "note": "解码兜底优先使用 imageio_ffmpeg 自带的现代 ffmpeg",
        },
    }

    with _ENGINE_LOCK:
        _ENGINE_CACHE["ts"] = now
        _ENGINE_CACHE["data"] = data
    return data


# ---------------------------------------------------------------- 清理
def delete_task_files(task_id: str, task: Task | None = None) -> None:
    """删除任务的上传文件、分离产物与 worker 临时目录。"""
    if task is not None and task.file:
        Path(task.file).unlink(missing_ok=True)
    shutil.rmtree(OUTPUT_DIR / task_id, ignore_errors=True)
    shutil.rmtree(MDX_TMP_DIR / task_id, ignore_errors=True)


def cleanup_expired(now: float | None = None, ttl_hours: float | None = None) -> dict:
    """回收过期任务（只动本服务登记过的任务，历史遗留文件不受影响）。"""
    now = time.time() if now is None else now
    ttl = TASK_TTL_HOURS if ttl_hours is None else ttl_hours
    with TASKS_LOCK:
        snapshot = list(TASKS.items())

    removed: list[str] = []
    for task_id, task in snapshot:
        if task.status in ("queued", "processing"):
            continue
        if now - task.updated_at < ttl * 3600:
            continue
        delete_task_files(task_id, task)
        with TASKS_LOCK:
            TASKS.pop(task_id, None)
        removed.append(task_id)

    # 数量上限：超出时淘汰最老的已结束任务
    with TASKS_LOCK:
        if len(TASKS) > MAX_TASKS:
            finished = sorted(
                (t for t in TASKS.values() if t.status not in ("queued", "processing")),
                key=lambda t: t.updated_at,
            )
            overflow = len(TASKS) - MAX_TASKS
            for task in finished[:overflow]:
                delete_task_files(task.task_id, task)
                TASKS.pop(task.task_id, None)
                removed.append(task.task_id)

    return {"removed": removed, "remaining": len(TASKS)}


def _cleanup_loop(stop: threading.Event) -> None:
    while not stop.wait(CLEANUP_INTERVAL_S):
        try:
            cleanup_expired()
        except Exception as e:  # noqa: BLE001  清理失败不能拖垮服务
            print(f"[cleanup] 失败: {e}", file=sys.stderr)


# ---------------------------------------------------------------- 后台分离
def _run_task(task: Task) -> None:
    import engine

    reporter = Reporter(task)
    try:
        task.status = "processing"
        task.touch()
        task_dir = OUTPUT_DIR / task.task_id
        task_dir.mkdir(parents=True, exist_ok=True)

        if task.mode == "2stem":
            reporter("加载音频", 0.03)
            y, sr = engine.load_audio_stereo(task.file, report=reporter, check=reporter.check)
            tracks = engine.separate_2stem(y, sr, denoise=task.denoise,
                                           report=reporter, check=reporter.check)
            reporter("导出音轨", 0.95)
            task.tracks = engine.save_track_wavs(tracks, task.task_id, sr)
        elif task.mode == "4stem":
            reporter("加载音频", 0.03)
            y, sr = engine.load_audio_stereo(task.file, report=reporter, check=reporter.check)
            tracks = engine.separate_4stem(y, sr, report=reporter, check=reporter.check)
            reporter("导出音轨", 0.95)
            task.tracks = engine.save_track_wavs(tracks, task.task_id, sr)
        elif task.mode == "mdx":
            task.tracks = engine.separate_mdx(task.task_id, task.file, task_dir,
                                              report=reporter, check=reporter.check)
        else:  # ensemble
            tracks, sr = engine.separate_ensemble(task.task_id, task.file, task_dir,
                                                  report=reporter, check=reporter.check)
            reporter("导出音轨", 0.95)
            task.tracks = engine.save_track_wavs(tracks, task.task_id, sr)

        reporter("完成", 1.0)
        task.status = "done"
    except TaskCancelled:
        task.status = "cancelled"
        task.stage = "已取消"
        task.error = None
        task.tracks = []
        shutil.rmtree(OUTPUT_DIR / task.task_id, ignore_errors=True)  # 丢弃半成品
    except Exception as e:  # noqa: BLE001  任何失败都要落到任务状态上，不能让线程静默死掉
        task.status = "failed"
        task.error = str(e)
    finally:
        task.touch()


# ---------------------------------------------------------------- 应用实例
@asynccontextmanager
async def lifespan(_app: FastAPI):
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    stop = threading.Event()
    cleaner = threading.Thread(target=_cleanup_loop, args=(stop,),
                               name="sep-cleanup", daemon=True)
    cleaner.start()
    try:
        yield
    finally:
        stop.set()


# 必须在路由装饰器之前建好实例
app = FastAPI(title="Audio Separator", version=APP_VERSION, lifespan=lifespan)


# ---------------------------------------------------------------- API
class SeparateRequest(BaseModel):
    mode: str = "2stem"      # "2stem" | "4stem" | "mdx" | "ensemble"
    denoise: bool = False    # 仅 2stem 模式生效，其余模式忽略


@app.get("/api/health")
def api_health():
    with TASKS_LOCK:
        total = len(TASKS)
        running = sum(1 for t in TASKS.values() if t.status in ("queued", "processing"))
    return {
        "status": "ok",
        "version": APP_VERSION,
        "engines": probe_engines(),
        "tasks": {"total": total, "running": running},
        "limits": {
            "max_upload_mb": MAX_UPLOAD_BYTES // (1024 * 1024),
            "task_ttl_hours": TASK_TTL_HOURS,
            "max_tasks": MAX_TASKS,
        },
    }


@app.post("/api/upload")
def api_upload(file: UploadFile):
    ext = Path(file.filename or "").suffix.lower()
    if ext not in ALLOWED_EXTS:
        raise HTTPException(400, f"不支持的格式 {ext or '(无后缀)'}，仅支持 mp3/wav/flac/m4a/ogg")

    task_id = uuid.uuid4().hex[:12]
    dest = UPLOAD_DIR / f"{task_id}{ext}"
    try:
        received = 0
        with open(dest, "wb") as f:
            while True:
                chunk = file.file.read(UPLOAD_CHUNK)
                if not chunk:
                    break
                received += len(chunk)
                if received > MAX_UPLOAD_BYTES:   # 超限即中止并删除半成品
                    raise HTTPException(413, "文件超过 200MB 上传上限，请压缩或截短后再试")
                f.write(chunk)

        import engine

        duration = engine.probe_duration(dest)   # 只读文件头，不解码整首
    except HTTPException:
        dest.unlink(missing_ok=True)
        raise
    except Exception as e:
        dest.unlink(missing_ok=True)
        raise HTTPException(400, f"音频解析失败: {e}")

    task = Task(task_id=task_id, file=dest, filename=file.filename or dest.name, duration=duration)
    with TASKS_LOCK:
        TASKS[task_id] = task
    return {"task_id": task_id, "filename": task.filename,
            "duration": duration, "sample_rate": TARGET_SR}


@app.post("/api/separate/{task_id}", status_code=202)
def api_separate(task_id: str, req: SeparateRequest):
    """提交分离任务，立即返回（202）；用 GET /api/tasks/{id} 轮询进度。"""
    task = _get_task(task_id)
    if req.mode not in MODES:
        raise HTTPException(400, "mode 仅支持 2stem / 4stem / mdx / ensemble")
    if task.status in ("queued", "processing"):
        raise HTTPException(409, "该任务正在处理中，请先等待完成或取消")

    engines = probe_engines()
    info = engines.get(req.mode) or {}
    if not info.get("available"):
        raise HTTPException(400, f"{req.mode} 模式当前不可用：{info.get('detail', '未知原因')}")

    task.mode = req.mode
    task.denoise = req.denoise
    task.status = "queued"
    task.stage = "排队中"
    task.progress = 0.0
    task.error = None
    task.tracks = []
    task.cancel_event.clear()
    task.touch()
    task.future = EXECUTOR.submit(_run_task, task)
    return task.to_dict()


@app.get("/api/tasks")
def api_tasks():
    with TASKS_LOCK:
        items = list(TASKS.values())
    items.sort(key=lambda t: t.created_at, reverse=True)
    return {"tasks": [t.to_dict(with_tracks=False) for t in items[:MAX_TASKS]]}


@app.get("/api/tasks/{task_id}")
def api_task(task_id: str):
    return _get_task(task_id).to_dict()


@app.get("/api/tracks/{task_id}")
def api_tracks(task_id: str):
    """旧接口兼容：等价于 GET /api/tasks/{task_id}。"""
    return _get_task(task_id).to_dict()


@app.post("/api/tasks/{task_id}/cancel")
def api_cancel(task_id: str):
    task = _get_task(task_id)
    if task.status not in ("queued", "processing"):
        raise HTTPException(409, "任务不在排队或处理中，无需取消")
    task.cancel_event.set()
    if task.future is not None and task.future.cancel():   # 还没轮到执行，直接撤下
        task.status = "cancelled"
        task.stage = "已取消"
    else:
        task.stage = "正在取消…"
    task.touch()
    return task.to_dict()


@app.delete("/api/tasks/{task_id}")
def api_delete(task_id: str):
    task = _get_task(task_id)
    if task.status in ("queued", "processing"):
        raise HTTPException(409, "任务正在处理，请先取消再删除")
    delete_task_files(task_id, task)
    with TASKS_LOCK:
        TASKS.pop(task_id, None)
    return {"deleted": task_id}


@app.get("/api/tasks/{task_id}/zip")
def api_task_zip(task_id: str):
    """把该任务的全部音轨打包成 zip 下载。"""
    task = _get_task(task_id)
    if task.status != "done" or not task.tracks:
        raise HTTPException(409, "任务尚未完成，没有可下载的音轨")

    tmp_path = Path(tempfile.gettempdir()) / f"audio_separator_{task_id}.zip"
    with zipfile.ZipFile(tmp_path, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as zf:
        for track in task.tracks:
            path = Path(track["path"])
            if path.is_file():
                zf.write(path, arcname=path.name)
    stem = Path(task.filename).stem or task_id
    return FileResponse(
        tmp_path,
        media_type="application/zip",
        filename=f"{stem}_tracks.zip",
        background=BackgroundTask(lambda: tmp_path.unlink(missing_ok=True)),
    )


@app.post("/api/cleanup")
def api_cleanup():
    """手动触发一次过期任务回收。"""
    return cleanup_expired()


# ---------------------------------------------------------------- 静态资源
# StaticFiles 构造时就会校验目录存在，必须在 mount 之前建好
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
app.mount("/output", StaticFiles(directory=OUTPUT_DIR), name="output")


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(STATIC_DIR / "index.html")


@app.exception_handler(Exception)
async def unhandled_exception_handler(request, exc):
    return JSONResponse(status_code=500, content={"detail": f"服务器内部错误: {exc}"})


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=8765)
