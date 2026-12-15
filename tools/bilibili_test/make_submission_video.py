# -*- coding: utf-8 -*-
"""生成 B 站投稿视频：matplotlib 画 1280x720 封面 -> ffmpeg 合成 60s mp4。

输入: output/_bilibili_test/submission_vocals.wav
输出: output/_bilibili_test/cover.png + output/_bilibili_test/submission.mp4
ffmpeg 不支持 libx264/aac 时自动降级为 mpeg4/mp2，保证产出可播放 mp4。
"""
import subprocess
import sys
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib import font_manager


def _cjk_font():
    """Windows 优先微软雅黑/黑体，避免中文显示为方框。"""
    for name in ("Microsoft YaHei", "SimHei", "SimSun", "Noto Sans CJK SC", "WenQuanYi Zen Hei"):
        try:
            return font_manager.FontProperties(family=name)
        except Exception:
            continue
    return font_manager.FontProperties()


BASE = Path(__file__).resolve().parents[2]   # 项目根目录（脚本已移到 tools/bilibili_test/）
OUT = BASE / "output" / "_bilibili_test"
COVER = OUT / "cover.png"
VOCALS = OUT / "submission_vocals.wav"
MP4 = OUT / "submission.mp4"


def ffmpeg_exe() -> str:
    """优先用 imageio_ffmpeg 自带的现代 ffmpeg（PATH 里的可能是 2013 老版本）。"""
    try:
        import imageio_ffmpeg

        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if exe and Path(exe).exists():
            return exe
    except Exception:
        pass
    import shutil

    return shutil.which("ffmpeg") or "ffmpeg"


def make_cover():
    fig = plt.figure(figsize=(12.8, 7.2), dpi=100)
    ax = fig.add_axes([0, 0, 1, 1])
    ax.set_facecolor("#141824")
    ax.set_xlim(0, 1); ax.set_ylim(0, 1); ax.axis("off")
    fig.patch.set_facecolor("#141824")

    # 装饰：几条半透明波形线
    import numpy as np
    x = np.linspace(0, 1, 800)
    for i, (amp, alpha) in enumerate([(0.16, 0.35), (0.10, 0.25), (0.06, 0.18)]):
        y = 0.42 + amp * np.sin(x * 18 + i * 1.7) * np.sin(x * 3 + i)
        ax.plot(x, y, color="#4fa3ff", alpha=alpha, lw=1.5)
        ax.plot(x, 0.42 - (y - 0.42), color="#4fa3ff", alpha=alpha * 0.7, lw=1.0)

    fp = _cjk_font()

    ax.text(0.5, 0.60, "AI 分轨测试 · 原创合成音频", ha="center", va="center",
            fontsize=34, color="#e8ecf4", fontweight="bold", fontproperties=fp)
    ax.text(0.5, 0.44, "本音频由程序合成，无版权来源", ha="center", va="center",
            fontsize=19, color="#9aa7bd", fontproperties=fp)
    fig.savefig(COVER, dpi=100)
    plt.close(fig)
    print(f"封面已保存: {COVER}")


def pick_encoder():
    """探测 ffmpeg 可用编码：优先 libx264+aac，失败降级 mpeg4+mp2。"""
    def has(enc):
        r = subprocess.run([ffmpeg_exe(), "-hide_banner", "-encoders"], capture_output=True, text=True)
        return enc in r.stdout
    if has("libx264"):
        return ["-c:v", "libx264", "-tune", "stillimage", "-pix_fmt", "yuv420p", "-c:a", "aac"]
    print("libx264/aac 不可用，降级为 mpeg4/mp2")
    return ["-c:v", "mpeg4", "-q:v", "5", "-c:a", "mp2"]


def make_video():
    vcodec = pick_encoder()
    cmd = [ffmpeg_exe(), "-y", "-loop", "1", "-i", str(COVER), "-i", str(VOCALS),
           *vcodec, "-shortest", str(MP4)]
    print("ffmpeg:", " ".join(cmd))
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        print("ffmpeg 失败：", r.stderr[-2000:])
        sys.exit(1)
    print(f"视频已生成: {MP4} ({MP4.stat().st_size} bytes)")


def probe():
    r = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries",
         "format=duration:stream=index,codec_type,codec_name,width,height,duration",
         "-of", "default=noprint_wrappers=1", str(MP4)],
        capture_output=True, text=True)
    print("ffprobe 验证：\n" + r.stdout.strip())
    if r.returncode != 0:
        print(r.stderr)
        sys.exit(1)


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    make_cover()
    make_video()
    probe()
