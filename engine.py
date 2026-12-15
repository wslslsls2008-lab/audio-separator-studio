# -*- coding: utf-8 -*-
"""音频分离引擎（重依赖：numpy / librosa / soundfile / torch / demucs / audio-separator）。

app.py 只在真正处理音频时才 import 本模块，因此服务启动、/api/health、任务管理都不必
等待科学计算库导入（冷启动时这些库要几十秒）。

每个引擎函数都接受两个可选钩子：
  report(stage, progress)  上报当前阶段与 0~1 进度
  check()                  取消检查点，已取消则抛 TaskCancelled
两者缺省为空操作，所以既能被服务调用，也能被测试直接调用。
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import librosa
import numpy as np
import soundfile as sf

from config import (
    DEFAULT_MDX_MODEL,
    MDX_TIMEOUT_S,
    MDX_TMP_DIR,
    MDX_WORKER,
    MODELS_DIR,
    OUTPUT_DIR,
    TARGET_SR,
    TaskCancelled,
)

__all__ = [
    "load_audio_stereo",
    "probe_duration",
    "resolve_ffmpeg",
    "run_mdx_worker",
    "save_track_wavs",
    "separate_2stem",
    "separate_4stem",
    "separate_ensemble",
    "separate_mdx",
    "soft_limit",
    "spectral_denoise",
]

_UNSET = object()
_FFMPEG_CACHE: object = _UNSET

# demucs 模型全局缓存：get_model + to(device) 约 3s，缓存后重复调用不再重载
_DEMUCS_CACHE: dict = {"model": None, "device": None}
_DEMUCS_LOCK = threading.Lock()


def _noop_report(stage: str, progress: float) -> None:
    pass


def _noop_check() -> None:
    pass


# ---------------------------------------------------------------- ffmpeg / 探测
def resolve_ffmpeg() -> str | None:
    """返回可用的 ffmpeg 可执行文件路径。

    优先 imageio_ffmpeg 自带的现代版本：PATH 里的 ffmpeg 可能是 2013 年的老版本，
    不支持新编码器与现代命令行选项。找不到任何可用版本时返回 None。
    """
    global _FFMPEG_CACHE
    if _FFMPEG_CACHE is not _UNSET:
        return _FFMPEG_CACHE  # type: ignore[return-value]

    exe = None
    try:
        import imageio_ffmpeg

        candidate = imageio_ffmpeg.get_ffmpeg_exe()
        if candidate and Path(candidate).exists():
            exe = candidate
    except Exception:
        exe = None
    if exe is None:
        exe = shutil.which("ffmpeg")

    _FFMPEG_CACHE = exe
    return exe


_DURATION_RE = re.compile(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)")


def probe_duration(path: Path) -> float:
    """只读音频头信息拿时长（秒），不解码整段音频。

    上传阶段用它替代整首解码：200MB 的文件不必为了拿时长先跑一遍完整解码。
    """
    try:
        info = sf.info(str(path))
        if info.frames and info.samplerate:
            return round(info.frames / info.samplerate, 3)
    except Exception:
        pass

    ffmpeg = resolve_ffmpeg()
    if ffmpeg:
        try:
            proc = subprocess.run([ffmpeg, "-i", str(path)],
                                  capture_output=True, text=True, timeout=120)
        except Exception as e:
            raise RuntimeError(f"ffmpeg 探测失败: {e}") from e
        match = _DURATION_RE.search(proc.stderr or "")
        if match:
            hours, minutes, seconds = int(match.group(1)), int(match.group(2)), float(match.group(3))
            return round(hours * 3600 + minutes * 60 + seconds, 3)

    raise RuntimeError("无法解析音频时长，文件可能已损坏或格式不受支持")


# ---------------------------------------------------------------- 音频加载
def load_audio_stereo(path: Path, report=None, check=None) -> tuple:
    """加载音频并统一为 44100Hz、float32、shape=(2, N) 的立体声数组。

    优先 soundfile / librosa，失败时调用 ffmpeg 转码为 wav 兜底。
    """
    report = report or _noop_report
    check = check or _noop_check

    y, sr = None, None
    try:
        data, sr = sf.read(str(path), dtype="float32", always_2d=True)
        y = data.T  # -> (channels, samples)
    except Exception:
        try:
            y, sr = librosa.load(str(path), sr=None, mono=False)
            y = np.atleast_2d(y)
        except Exception:
            ffmpeg = resolve_ffmpeg()
            if not ffmpeg:
                raise RuntimeError("音频解码失败（soundfile/librosa 不可用，且未找到 ffmpeg）")
            conv = path.with_suffix(".conv.wav")
            try:
                subprocess.run(
                    [ffmpeg, "-y", "-i", str(path),
                     "-ar", str(TARGET_SR), "-ac", "2", str(conv)],
                    capture_output=True, check=True, timeout=600,
                )
            except Exception as e:
                raise RuntimeError(f"音频解码失败（soundfile/librosa/ffmpeg 均不可用）: {e}") from e
            data, sr = sf.read(str(conv), dtype="float32", always_2d=True)
            y = data.T
            conv.unlink(missing_ok=True)

    # 统一为 (channels, samples)；mono -> 复制双声道；>2 声道取前两路
    if y.ndim == 1:
        y = np.stack([y, y])
    elif y.shape[0] > y.shape[1] and y.shape[1] <= 8:  # (samples, channels)
        y = y.T
    if y.shape[0] == 1:
        y = np.repeat(y, 2, axis=0)
    elif y.shape[0] > 2:
        y = y[:2]
    y = y.astype(np.float32)

    check()
    if sr != TARGET_SR:
        report("重采样到 44100Hz", 0.08)
        y = librosa.resample(y, orig_sr=sr, target_sr=TARGET_SR)
        sr = TARGET_SR
    return y, sr


# ---------------------------------------------------------------- 引擎 A 核心
def spectral_denoise(y: np.ndarray, sr: int, alpha: float = 2.0) -> np.ndarray:
    """简版谱减降噪：用能量最低的 10% 帧估计噪声谱，做幅度谱减。"""
    D = librosa.stft(y.astype(np.float64))
    mag = np.abs(D)
    frame_energy = mag.mean(axis=0)
    n_quiet = max(1, int(frame_energy.size * 0.1))
    quiet_idx = np.argsort(frame_energy)[:n_quiet]
    noise_mag = mag[:, quiet_idx].mean(axis=1, keepdims=True)
    mag_dn = np.maximum(mag - alpha * noise_mag, 0.0)
    D_dn = mag_dn * np.exp(1j * np.angle(D))
    out = librosa.istft(D_dn, length=len(y))
    return out.astype(np.float32)


def separate_2stem(y: np.ndarray, sr: int, denoise: bool = False,
                   report=None, check=None) -> dict:
    """引擎 A：中置声道提取 + HPSS 谱掩码细化。

    mid = (L+R)/2 估计中置人声；对 mid 的 STFT 做谐波/打击分解，
    人声 ≈ 谐波掩码加权的 mid；伴奏 = 原立体声 − 人声（保留 side 伴奏基底）。
    返回 {"vocals": (2,N), "accompaniment": (2,N)}。
    """
    report = report or _noop_report
    check = check or _noop_check

    report("中置声道提取", 0.15)
    L = y[0].astype(np.float64)
    R = y[1].astype(np.float64)
    mid = (L + R) / 2.0
    check()

    report("STFT 频谱分析", 0.30)
    D = librosa.stft(mid)
    check()

    report("HPSS 谐波/打击分解", 0.50)
    H, P = librosa.decompose.hpss(D)
    check()

    report("合成人声轨", 0.75)
    mag_h2 = np.abs(H) ** 2
    mag_p2 = np.abs(P) ** 2
    mask = mag_h2 / (mag_h2 + mag_p2 + 1e-10)   # 谐波成分为主的软掩码
    vocals_mono = librosa.istft(D * mask, length=len(mid))

    if denoise:
        report("人声谱减降噪", 0.88)
        vocals_mono = spectral_denoise(vocals_mono, sr)

    vocals_mono = vocals_mono.astype(np.float32)
    vocals = np.stack([vocals_mono, vocals_mono])
    accompaniment = (y - vocals).astype(np.float32)
    return {"vocals": vocals, "accompaniment": accompaniment}


# ---------------------------------------------------------------- 引擎 B 核心
def _get_demucs_model(report=None):
    """获取 demucs htdemucs 模型（模块级缓存 + 锁，避免每次 4stem 重复加载）。"""
    report = report or _noop_report
    try:
        import torch
        from demucs.pretrained import get_model
    except ImportError as e:
        raise RuntimeError(
            "4stem 模式需要 demucs 引擎（当前未安装）。可选安装: pip install demucs"
        ) from e

    with _DEMUCS_LOCK:
        if _DEMUCS_CACHE["model"] is None:
            report("加载 demucs 模型（首次较慢）", 0.10)
            model = get_model("htdemucs")
            device = "cuda" if torch.cuda.is_available() else "cpu"
            model.to(device).eval()
            _DEMUCS_CACHE["model"] = model
            _DEMUCS_CACHE["device"] = device
        return _DEMUCS_CACHE["model"], _DEMUCS_CACHE["device"]


def separate_4stem(y: np.ndarray, sr: int, report=None, check=None) -> dict:
    """引擎 B：demucs htdemucs 四轨（vocals/drums/bass/other）。未安装则抛错。"""
    report = report or _noop_report
    check = check or _noop_check

    import torch
    from demucs.apply import apply_model

    model, device = _get_demucs_model(report)

    wav = torch.from_numpy(y.astype(np.float32))          # (2, N)
    ref = wav.mean(0)
    wav = (wav - ref.mean()) / (ref.std() + 1e-8)         # demucs 内部归一化
    total = max(1, int(wav.shape[-1]))

    def _on_segment(info: dict) -> None:
        """demucs 每个分段回调：既是进度来源，也是取消检查点。"""
        check()
        if info.get("state") == "end":
            done = min(1.0, float(info.get("segment_offset", 0)) / total)
            report("demucs 四轨推理", 0.15 + 0.75 * done)

    report("demucs 四轨推理", 0.15)
    with torch.no_grad():
        sources = apply_model(model, wav[None], device=device,
                              split=True, overlap=0.25, callback=_on_segment)[0]  # (4, 2, N)
    check()
    sources = sources * ref.std() + ref.mean()
    return {name: src.numpy() for name, src in zip(model.sources, sources)}


# ---------------------------------------------------------------- 引擎 C：MDX-Net（子进程 worker）
def run_mdx_worker(input_audio: Path, out_dir: Path, report=None, check=None,
                   model_name: str | None = None) -> dict:
    """调用 mdx_worker.py 子进程分离 vocals/instrumental，返回 worker JSON 结果。

    worker 内部自行清理 sys.path 并探测 GPU/CPU provider，任何失败都以 JSON 上报，
    不会拖垮本服务。超时 MDX_TIMEOUT_S 秒；等待期间每秒检查一次取消标志，
    取消或超时会终止子进程。
    """
    report = report or _noop_report
    check = check or _noop_check

    out_dir.mkdir(parents=True, exist_ok=True)
    cmd = [sys.executable, str(MDX_WORKER), str(input_audio), str(out_dir)]
    if model_name:
        cmd.append(model_name)

    report("MDX 模型加载与推理（子进程，无法精确给出进度）", 0.20)
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True, cwd=str(MDX_WORKER.parent))
    deadline = time.time() + MDX_TIMEOUT_S
    try:
        while True:
            try:
                stdout, stderr = proc.communicate(timeout=1.0)
                break
            except subprocess.TimeoutExpired:
                check()
                if time.time() > deadline:
                    raise RuntimeError(f"[mdx] worker 超时（>{MDX_TIMEOUT_S}s），已终止")
    except BaseException:
        proc.kill()
        proc.communicate()
        raise

    payload = None
    for line in reversed((stdout or "").splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                payload = json.loads(line)
                break
            except json.JSONDecodeError:
                continue
    if payload is None:
        tail = ((stderr or "") or (stdout or ""))[-500:]
        raise RuntimeError(f"[mdx] worker 无有效输出（exit={proc.returncode}）: {tail}")
    if not payload.get("ok"):
        raise RuntimeError(f"[mdx] {payload.get('error', '未知错误')}")
    return payload


def separate_mdx(task_id: str, input_audio: Path, task_dir: Path,
                 report=None, check=None) -> list:
    """引擎 C：mdx 模式。worker 产物复制为 task_dir 下 vocals.wav / accompaniment.wav。"""
    report = report or _noop_report
    check = check or _noop_check

    tmp_dir = MDX_TMP_DIR / task_id
    shutil.rmtree(tmp_dir, ignore_errors=True)
    try:
        result = run_mdx_worker(input_audio, tmp_dir, report=report, check=check)
        check()
        report("整理输出音轨", 0.90)
        sr = sf.info(result["vocals"]).samplerate
        pairs = [("vocals", result["vocals"]), ("accompaniment", result["instrumental"])]
        info = []
        for name, src in pairs:
            dest = task_dir / f"{name}.wav"
            shutil.copyfile(src, dest)
            info.append({
                "name": name, "path": str(dest),
                "url": f"/output/{task_id}/{name}.wav",
                "duration": round(sf.info(str(dest)).frames / sr, 3),
            })
        return info
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


# ---------------------------------------------------------------- 引擎 D：ensemble（demucs + mdx 融合）
def soft_limit(x: np.ndarray, drive: float = 0.5) -> np.ndarray:
    """0.5x 软限幅：小信号增益≈1，峰值 1 处约压到 0.92，防止融合后削波。"""
    return np.tanh(drive * x) / drive


def separate_ensemble(task_id: str, input_audio: Path, task_dir: Path,
                      report=None, check=None) -> tuple:
    """引擎 D：demucs 人声 与 mdx 人声 逐帧中值融合，伴奏 = 原曲 − 融合人声。"""
    report = report or _noop_report
    check = check or _noop_check

    report("加载音频", 0.03)
    y, sr = load_audio_stereo(input_audio, report=report, check=check)

    tmp_dir = MDX_TMP_DIR / task_id
    shutil.rmtree(tmp_dir, ignore_errors=True)
    try:
        mdx = run_mdx_worker(input_audio, tmp_dir, report=report, check=check)
        check()
        report("读取 MDX 人声", 0.45)
        voc_mdx, _ = load_audio_stereo(Path(mdx["vocals"]), check=check)  # 44100 stereo (2,N)
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)

    def _demucs_report(stage: str, progress: float) -> None:
        report(stage, 0.45 + 0.45 * progress)

    tracks = separate_4stem(y, sr, report=_demucs_report, check=check)
    voc_demucs = tracks["vocals"].astype(np.float32)     # (2, N)

    check()
    report("双引擎中值融合", 0.92)
    # 重采样/长度对齐后逐帧中值融合
    n = min(voc_demucs.shape[-1], voc_mdx.shape[-1])
    fused = np.median(np.stack([voc_demucs[:, :n], voc_mdx[:, :n]]), axis=0)
    fused = soft_limit(fused.astype(np.float32))

    accompaniment = (y[:, :n] - fused).astype(np.float32)
    return {"vocals": fused, "accompaniment": accompaniment}, sr


# ---------------------------------------------------------------- 导出
def save_track_wavs(tracks: dict, task_id: str, sr: int) -> list:
    """各轨导出为 16bit wav 到 output/{task_id}/（写前清空旧 wav），返回轨道信息列表。"""
    out_dir = OUTPUT_DIR / task_id
    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.glob("*.wav"):   # 清理上次分离留下的旧产物
        old.unlink(missing_ok=True)
    info = []
    for name, data in tracks.items():
        data = np.clip(data, -1.0, 1.0)
        path = out_dir / f"{name}.wav"
        sf.write(str(path), data.T, sr, subtype="PCM_16")
        info.append({
            "name": name,
            "path": str(path),
            "url": f"/output/{task_id}/{name}.wav",
            "duration": round(data.shape[-1] / sr, 3),
        })
    return info


def default_mdx_model_path() -> Path:
    """默认 MDX 模型文件路径（仅用于存在性检查）。"""
    return MODELS_DIR / DEFAULT_MDX_MODEL
