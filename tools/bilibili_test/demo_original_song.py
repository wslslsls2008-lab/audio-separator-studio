# -*- coding: utf-8 -*-
"""生成 60 秒原创合成测试歌曲（纯 numpy 合成，不采样任何现有音频）。

用途：B 站分轨投稿过审测试素材。人声感主旋律严格居中（L=R），和弦铺底略偏左，
便于分轨引擎检验中置声道提取效果。

输出: output/_bilibili_test/original_song.wav (PCM_16, 44100Hz 立体声, 60s)
各 stem（人声/贝斯/鼓/铺底）仅保留在内存并打印统计，不落盘。
"""
import numpy as np
import soundfile as sf
from pathlib import Path

SR = 44100
DUR = 60.0
N = int(SR * DUR)
BASE_DIR = Path(__file__).resolve().parents[2]   # 项目根目录（脚本已移到 tools/bilibili_test/）
OUT_DIR = BASE_DIR / "output" / "_bilibili_test"


def env_ad(n, attack, decay_tau):
    """attack 线性起音 + 指数衰减包络。"""
    t = np.arange(n) / SR
    a = int(attack * SR)
    env = np.exp(-t / decay_tau)
    if a > 0:
        env[:a] *= np.linspace(0.0, 1.0, a)
    return env


def synth_vocals():
    """人声感主旋律：音符序列 + 颤音 + 二三次谐波，严格居中（L=R）。

    453/510/587/659Hz 组成小调色彩乐句，BPM=120（每拍 0.5s，每音 1 拍），
    每 8 拍循环一次乐句，intro 4s 只有它（和铺底）。
    """
    notes = [453.0, 510.0, 587.0, 659.0]
    # 8 拍乐句：音符索引（None=休止）
    phrase = [0, None, 1, 2, 3, None, 2, 1]
    beat = 0.5
    vocals = np.zeros(N, dtype=np.float64)
    for i, idx in enumerate(phrase * 100):
        if idx is None:
            continue
        f = notes[idx]
        start = int(i * beat * SR)
        if start >= N:
            break
        dur = beat * 0.92
        n = min(int(dur * SR), N - start)
        t = np.arange(n) / SR
        vib = 1.0 + 0.012 * np.sin(2 * np.pi * 5.2 * t)          # 5.2Hz 颤音
        w = (np.sin(2 * np.pi * f * vib * t)
             + 0.35 * np.sin(2 * np.pi * 2 * f * vib * t)        # 二次谐波
             + 0.15 * np.sin(2 * np.pi * 3 * f * vib * t))       # 三次谐波
        vocals[start:start + n] += 0.30 * w * env_ad(n, 0.02, 0.22)
    return vocals  # 严格居中：L = R


def synth_bass():
    """贝斯：82/98/65Hz 慢音符（每音 2s），循环 C-A-F-G 低音根音。"""
    seq = [82.0, 98.0, 65.0, 82.0]  # C2 近似 / G2 / C2 低 / C2
    bass = np.zeros(N, dtype=np.float64)
    note_len = 2.0
    for i, f in enumerate(seq * 10):
        start = int(i * note_len * SR)
        if start >= N:
            break
        n = min(int(note_len * 0.9 * SR), N - start)
        t = np.arange(n) / SR
        w = np.sin(2 * np.pi * f * t) + 0.25 * np.sin(2 * np.pi * 2 * f * t)
        bass[start:start + n] += 0.35 * w * env_ad(n, 0.01, 0.7)
    return bass


def synth_drums():
    """鼓：每 0.5s 底鼓（60Hz 衰减正弦）+ 每 0.25s 噪声军鼓（第 50s 起停止，配合 fade out）。"""
    rng = np.random.default_rng(20240601)  # 固定种子，结果可复现
    drums = np.zeros(N, dtype=np.float64)
    for i in range(int(DUR / 0.5)):
        start = int(i * 0.5 * SR)
        n = min(int(0.3 * SR), N - start)
        t = np.arange(n) / SR
        # 底鼓：60Hz + 音高下滑
        f = 60.0 * (1.0 + 0.5 * np.exp(-t * 30))
        kick = np.sin(2 * np.pi * np.cumsum(f) / SR) * np.exp(-t / 0.09)
        drums[start:start + n] += 0.55 * kick
    for i in range(int(DUR / 0.25)):
        start = int(i * 0.25 * SR)
        n = min(int(0.12 * SR), N - start)
        noise = rng.standard_normal(n)
        # 简单高通：差分去低频
        noise = np.diff(noise, prepend=0.0)
        snare = noise * np.exp(-np.arange(n) / SR / 0.03)
        drums[start:start + n] += 0.20 * snare / (np.abs(snare).max() + 1e-9)
    # 第 50s 起随 fade out 静音鼓（50s 后无新音符写入，剩余部分清零）
    drums[int(50 * SR):] = 0.0
    return drums


def synth_chords():
    """和弦铺底：C-Am-F-G 循环（每和弦 2s），略偏左（L=1.0, R=0.6）。"""
    chords = [
        [261.63, 329.63, 392.00],  # C:  C4 E4 G4
        [220.00, 261.63, 329.63],  # Am: A3 C4 E4
        [174.61, 220.00, 261.63],  # F:  F3 A3 C4
        [196.00, 246.94, 293.66],  # G:  G3 B3 D4
    ]
    chords_len = 2.0
    pad = np.zeros(N, dtype=np.float64)
    for i in range(int(np.ceil(DUR / chords_len))):
        freqs = chords[i % 4]
        start = int(i * chords_len * SR)
        if start >= N:
            break
        n = min(int(chords_len * SR), N - start)
        t = np.arange(n) / SR
        seg = np.zeros(n, dtype=np.float64)
        for f in freqs:
            seg += np.sin(2 * np.pi * f * t)
            seg += 0.20 * np.sin(2 * np.pi * 2 * f * t)
        seg *= env_ad(n, 0.15, chords_len) * 0.10
        pad[start:start + n] += seg
    return pad


def main():
    print("合成原创测试歌曲（60s / 44100Hz / 立体声）…")
    stems = {
        "vocals": synth_vocals(),
        "bass": synth_bass(),
        "drums": synth_drums(),
        "chords": synth_chords(),
    }

    # 声像：人声严格居中 L=R；贝斯/鼓近居中；和弦铺底略偏左
    panning = {"vocals": (1.0, 1.0), "bass": (0.95, 0.95),
               "drums": (1.0, 1.0), "chords": (1.0, 0.6)}

    mix = np.zeros((2, N), dtype=np.float64)
    for name, mono in stems.items():
        gl, gr = panning[name]
        mix[0] += mono * gl
        mix[1] += mono * gr
        peak = np.abs(mono).max()
        print(f"  stem [{name:7s}] 峰值 {peak:.3f}  RMS {np.sqrt((mono**2).mean()):.4f}  "
              f"声像 L={gl} R={gr}")

    # 动态：intro 0-4s 只有人声+铺底（贝斯/鼓静音）；第 50s 起 10s 线性 fade out
    t_axis = np.arange(N) / SR
    bass_drums_mask = np.where(t_axis < 4.0, 0.0, 1.0)
    mix = np.zeros((2, N), dtype=np.float64)
    for name, mono in stems.items():
        gl, gr = panning[name]
        sig = mono.copy()
        if name in ("bass", "drums"):
            sig = sig * bass_drums_mask      # intro 无贝斯/鼓
        mix[0] += sig * gl
        mix[1] += sig * gr

    fade = np.ones(N)
    fade_start = int(50 * SR)
    fade[fade_start:] = np.linspace(1.0, 0.0, N - fade_start)
    mix *= fade

    # 归一化防削波（留 0.5dB 余量）
    peak = np.abs(mix).max()
    if peak > 0:
        mix *= min(1.0, 0.94 / peak)
    print(f"混音峰值 {np.abs(mix).max():.3f}")

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    out_path = OUT_DIR / "original_song.wav"
    sf.write(str(out_path), mix.T.astype(np.float32), SR, subtype="PCM_16")
    info = sf.info(str(out_path))
    print(f"已写入 {out_path}")
    print(f"  {info.duration:.2f}s  {info.samplerate}Hz  {info.channels}ch  {info.subtype}")


if __name__ == "__main__":
    main()
