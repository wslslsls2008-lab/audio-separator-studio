# -*- coding: utf-8 -*-
"""分轨效果示例验证：合成已知来源的迷你歌曲 -> 走 API 分离 -> 与真值定量对比。

运行: python demo_example.py  （需先启动 app.py，端口 8765）
"""
import json
import time
import urllib.parse
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import librosa
import numpy as np
import requests
import soundfile as sf

BASE = Path(__file__).resolve().parent
DEMO = BASE / "output" / "_demo"
DEMO.mkdir(parents=True, exist_ok=True)
API = "http://127.0.0.1:8765"
SR = 44100
DUR = 12.0

rng = np.random.default_rng(0)


def make_song():
    """合成 4 个已知来源：vocals(居中旋律)/bass/drums/other(和弦铺底)。"""
    n = int(SR * DUR)
    t = np.arange(n) / SR
    # vocals: 居中旋律，440/494/523/587 各 3 秒，带颤音与包络
    notes = [440, 494, 523, 587]
    seg = DUR / len(notes)
    voc = np.zeros(n)
    for i, f in enumerate(notes):
        m = (t >= i * seg) & (t < (i + 1) * seg)
        vib = 1 + 0.01 * np.sin(2 * np.pi * 5.5 * t[m])
        env = np.minimum(1, np.minimum((t[m] - i * seg) / 0.05,
                                       ((i + 1) * seg - t[m]) / 0.15))
        ph = 2 * np.pi * f * np.cumsum(vib) / SR
        voc[m] = env * (np.sin(ph) + 0.4 * np.sin(2 * ph) + 0.2 * np.sin(3 * ph))
    voc = 0.25 * voc
    # bass: 80/65/96/55 Hz 慢音符
    bass_notes = [80, 65, 96, 55]
    bass = np.zeros(n)
    for i, f in enumerate(bass_notes):
        m = (t >= i * seg) & (t < (i + 1) * seg)
        env = np.minimum(1, np.minimum((t[m] - i * seg) / 0.1,
                                       ((i + 1) * seg - t[m]) / 0.3))
        bass[m] = env * np.sin(2 * np.pi * f * t[m])
    bass = 0.3 * bass
    # drums: 每 0.5s 底鼓(60Hz 衰减正弦) + 每 0.25s 军鼓/镲(噪声爆发)
    drums = np.zeros(n)
    for k in np.arange(0, DUR, 0.5):
        i0 = int(k * SR); L = int(0.12 * SR)
        idx = np.arange(min(L, n - i0))
        drums[i0:i0 + len(idx)] += 0.5 * np.exp(-idx / (0.04 * SR)) * np.sin(
            2 * np.pi * 60 * idx / SR)
    for k in np.arange(0, DUR, 0.25):
        i0 = int(k * SR); L = int(0.06 * SR)
        idx = np.arange(min(L, n - i0))
        noise = rng.standard_normal(len(idx))
        noise = librosa.effects.preemphasis(noise)  # 简单高通感
        drums[i0:i0 + len(idx)] += 0.15 * np.exp(-idx / (0.02 * SR)) * noise / np.max(np.abs(noise) + 1e-9)
    # other: 和弦铺底（C-E-G），略偏左
    chord = sum(np.sin(2 * np.pi * f * t) for f in (261.6, 329.6, 392.0))
    other = 0.12 * chord * (0.5 + 0.5 * np.sin(2 * np.pi * 0.25 * t))
    # 组成立体声
    sources = {
        "vocals": np.stack([voc, voc]),
        "bass": np.stack([bass, bass]),
        "drums": np.stack([drums, drums]),
        "other": np.stack([other, 0.7 * other]),
    }
    mix = sum(sources.values())
    mix = 0.9 * mix / np.max(np.abs(mix))
    for k in sources:
        sources[k] = sources[k] / np.max(np.abs(sources[k])) * np.max(np.abs(mix)) * 0.9
    return mix, sources


def sdr(est: np.ndarray, ref: np.ndarray) -> float:
    """scale-invariant-ish SDR（最佳缩放投影）。"""
    ref = ref - ref.mean(); est = est - est.mean()
    a = np.dot(est, ref) / (np.dot(ref, ref) + 1e-12)
    err = est - a * ref
    return 10 * np.log10(np.dot(a * ref, a * ref) / (np.dot(err, err) + 1e-12))


def api_flow(file: Path, mode: str, denoise: bool):
    files = {"file": (file.name, open(file, "rb"))}
    r = requests.post(f"{API}/api/upload", files=files, timeout=300)
    r.raise_for_status()
    tid = r.json()["task_id"]

    # /api/separate 是异步接口：提交后轮询 /api/tasks/{id} 直到结束
    r = requests.post(f"{API}/api/separate/{tid}",
                      json={"mode": mode, "denoise": denoise}, timeout=60)
    r.raise_for_status()
    deadline = time.time() + 3600
    while True:
        task = requests.get(f"{API}/api/tasks/{tid}", timeout=60).json()
        if task["status"] in ("done", "failed", "cancelled"):
            break
        if time.time() > deadline:
            raise TimeoutError(f"任务 {tid} 超过 3600s 未结束")
        time.sleep(1.0)
    if task["status"] != "done":
        raise RuntimeError(f"分离未成功：{task.get('error') or task['status']}")

    tracks = task["tracks"]
    out = {}
    for tr in tracks:
        p = DEMO / f"{tid}_{tr['name']}.wav"
        p.write_bytes(requests.get(API + tr["url"], timeout=300).content)
        out[tr["name"]] = p
    return tid, out


def spec(ax, y, title):
    S = np.abs(librosa.stft(y.mean(axis=0), n_fft=2048))
    librosa.display.specshow(librosa.amplitude_to_db(S, ref=np.max),
                             sr=SR, ax=ax, y_axis="log", x_axis="time")
    ax.set_title(title, fontsize=9)


def main():
    mix, gt = make_song()
    mix_path = DEMO / "demo_mix.wav"
    sf.write(mix_path, mix.T, SR, subtype="PCM_16")
    print(f"[1] 合成迷你歌曲 12s -> {mix_path}")

    # --- 引擎 A: 2stem ---
    tid_a, tracks_a = api_flow(mix_path, "2stem", denoise=True)
    print(f"[2] 2stem task={tid_a} -> {list(tracks_a)}")

    # --- 引擎 B: 4stem (demucs, GPU) ---
    tid_b, tracks_b = api_flow(mix_path, "4stem", denoise=False)
    print(f"[3] 4stem task={tid_b} -> {list(tracks_b)}")

    # --- 真实文件示例 ---
    real = BASE.parent / "miaoyuanzhang" / "bgm.wav"
    tid_r, tracks_r = api_flow(real, "4stem", denoise=False)
    print(f"[4] 真实文件 4stem task={tid_r} -> {list(tracks_r)}")

    # --- 定量验证 ---
    print("\n===== 验证 1: 各轨求和应还原混音（demucs 特性）=====")
    est_sum = sum(sf.read(str(p), dtype="float32", always_2d=True)[0].T
                  for p in tracks_b.values())
    est_sum /= np.max(np.abs(est_sum))
    print(f"sum(4stems) vs mix SDR = {sdr(est_sum.flatten(), mix.flatten()):.1f} dB")

    print("\n===== 验证 2: 4 轨与真值逐轨匹配（相关系数最高者配对）=====")
    report = {}
    for name_est, p_est in tracks_b.items():
        y_est = sf.read(str(p_est), dtype="float32", always_2d=True)[0].T.mean(axis=0)
        best, best_sdr, best_corr = None, -99, 0
        for name_gt, y_gt in gt.items():
            ref = y_gt.mean(axis=0)
            c = np.corrcoef(y_est, ref)[0, 1]
            if c > best_corr:
                best, best_sdr, best_corr = name_gt, sdr(y_est, ref), c
        report[name_est] = (best, best_corr, best_sdr)
        print(f"  {name_est:<6s} -> 匹配真值 {best:<6s} corr={best_corr:.3f}  SDR={best_sdr:.1f} dB")

    print("\n===== 验证 3: 引擎 A 2 轨 =====")
    voc_est = sf.read(str(tracks_a["vocals"]), dtype="float32", always_2d=True)[0].T
    acc_est = sf.read(str(tracks_a["accompaniment"]), dtype="float32", always_2d=True)[0].T
    rest = (gt["bass"] + gt["drums"] + gt["other"])
    print(f"  vocals  vs 真值vocals: corr={np.corrcoef(voc_est.mean(0), gt['vocals'].mean(0))[0,1]:.3f} "
          f"SDR={sdr(voc_est.mean(0), gt['vocals'].mean(0)):.1f} dB")
    print(f"  accomp  vs 真值伴奏 : corr={np.corrcoef(acc_est.mean(0), rest.mean(0))[0,1]:.3f} "
          f"SDR={sdr(acc_est.mean(0), rest.mean(0)):.1f} dB")

    print("\n===== 验证 4: 真实文件轨间差异（互相关应远低于自相关）=====")
    names = list(tracks_r)
    mats = {nm: sf.read(str(p), dtype="float32", always_2d=True)[0].T.mean(0) for nm, p in tracks_r.items()}
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            c = np.corrcoef(mats[a], mats[b])[0, 1]
            print(f"  corr({a}, {b}) = {c:.3f}")

    # --- 出图 ---
    fig, axes = plt.subplots(7, 1, figsize=(9, 13))
    spec(axes[0], mix, "Mix (demo_mix.wav)")
    spec(axes[1], sf.read(str(tracks_b['vocals']), dtype='float32', always_2d=True)[0].T, "Demucs vocals")
    spec(axes[2], sf.read(str(tracks_b['drums']), dtype='float32', always_2d=True)[0].T, "Demucs drums")
    spec(axes[3], sf.read(str(tracks_b['bass']), dtype='float32', always_2d=True)[0].T, "Demucs bass")
    spec(axes[4], sf.read(str(tracks_b['other']), dtype='float32', always_2d=True)[0].T, "Demucs other")
    spec(axes[5], voc_est, "Engine A vocals (mid+HPSS)")
    spec(axes[6], acc_est, "Engine A accompaniment")
    fig.tight_layout()
    fig_path = DEMO / "demo_result.png"
    fig.savefig(fig_path, dpi=110)
    print(f"\n[5] 频谱对比图 -> {fig_path}")

    result = {
        "2stem_task": tid_a, "4stem_task": tid_b, "real_task": tid_r,
        "stem_match": {k: {"matched": v[0], "corr": round(v[1], 3), "sdr_db": round(v[2], 1)}
                       for k, v in report.items()},
        "tracks_real": {k: str(v) for k, v in tracks_r.items()},
    }
    (DEMO / "demo_result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2))
    print("[6] 汇总 -> ", DEMO / "demo_result.json")


if __name__ == "__main__":
    main()
