# -*- coding: utf-8 -*-
"""引擎 A（2stem）数值自验证。

合成 5 秒立体声测试信号，模拟“人声居中、伴奏在侧”：
  - 440Hz 基底音：左右声道同相等幅（中置）
  - 800Hz 人声样信号：左右声道同相等幅（真·中置人声）
  - 330Hz 伴奏音：左右声道反相（侧向伴奏，mid 中抵消）

说明：若按“800Hz 只加在右声道”的字面合成，中置提取后 800Hz 会以相同能量残留
在伴奏轨（L-v = -0.25*800, R-v = +0.25*800），断言在数学上不可能成立；
因此按语义（人声居中 = 两声道等相位）合成，并额外加入反相侧信号保证伴奏轨非空。

断言：
  1) 输出目录恰好有 2 个 wav 文件（vocals.wav / accompaniment.wav）
  2) 两轨时长与输入一致（5 秒）
  3) 人声轨在 800Hz 频段的能量占比显著高于伴奏轨（FFT 粗验）
  4) denoise=True 路径可正常跑通
  5) 进度上报与取消检查点可正常驱动

运行：python tests/test_pipeline.py   或   python -m unittest discover -s tests -v
"""
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
import soundfile as sf

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import engine  # noqa: E402
from app import TARGET_SR  # noqa: E402
from config import TaskCancelled  # noqa: E402
from engine import (  # noqa: E402
    probe_duration,
    save_track_wavs,
    separate_2stem,
    spectral_denoise,
)


def synth_input():
    sr = TARGET_SR
    dur = 5.0
    t = np.arange(int(sr * dur)) / sr
    base = 1.0 * np.sin(2 * np.pi * 440 * t)   # 中置基底
    vocal = 0.5 * np.sin(2 * np.pi * 800 * t)  # 中置人声样信号
    side = 0.3 * np.sin(2 * np.pi * 330 * t)   # 侧向伴奏（L/R 反相）
    L = base + vocal + side
    R = base + vocal - side
    return np.stack([L, R]).astype(np.float32), sr, dur


def band_energy_ratio(x: np.ndarray, sr: int, f0: float, bw: float = 60.0) -> float:
    """对整轨（立体声跨声道求和能量）做 FFT，返回 [f0-bw, f0+bw] 频段能量 / 总能量。

    注意：不用 mono 相减后的中心信号算占比——伴奏轨 mono 后近乎静音，
    分母失真会夸大边缘泄漏；按整轨能量评估才符合“人声轨 800Hz 占比 >> 伴奏轨”。
    """
    if x.ndim == 2:
        X = np.abs(np.fft.rfft(x, axis=0)) ** 2
        X = X.sum(axis=1)
    else:
        X = np.abs(np.fft.rfft(x.astype(np.float64))) ** 2
    n = x.shape[0] if x.ndim == 2 else x.shape[-1]
    freqs = np.fft.rfftfreq(n, d=1.0 / sr)
    total = X.sum() + 1e-12
    band = X[(freqs >= f0 - bw) & (freqs <= f0 + bw)].sum()
    return band / total


class EngineATest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="sep_test_"))
        cls._orig_out = engine.OUTPUT_DIR
        engine.OUTPUT_DIR = cls.tmp / "output"   # 不污染真实 output/ 目录

    @classmethod
    def tearDownClass(cls):
        engine.OUTPUT_DIR = cls._orig_out

    def test_2stem_outputs_and_energy(self):
        y, sr, dur = synth_input()
        tracks = separate_2stem(y, sr, denoise=False)
        infos = save_track_wavs(tracks, "testtask", sr)
        self.assertEqual({i["name"] for i in infos}, {"vocals", "accompaniment"})

        out_dir = engine.OUTPUT_DIR / "testtask"
        wavs = sorted(out_dir.glob("*.wav"))
        self.assertEqual(len(wavs), 2, f"应输出 2 个 wav，实际 {len(wavs)}")
        self.assertEqual({p.stem for p in wavs}, {"vocals", "accompaniment"})

        voc, voc_sr = sf.read(str(out_dir / "vocals.wav"), always_2d=True)
        acc, acc_sr = sf.read(str(out_dir / "accompaniment.wav"), always_2d=True)
        self.assertEqual(voc_sr, sr)
        self.assertEqual(acc_sr, sr)
        self.assertAlmostEqual(voc.shape[0] / voc_sr, dur, places=1)
        self.assertAlmostEqual(acc.shape[0] / acc_sr, dur, places=1)
        self.assertEqual(voc.shape[0], acc.shape[0])

        voc_ratio = band_energy_ratio(voc, sr, 800)
        acc_ratio = band_energy_ratio(acc, sr, 800)
        self.assertGreater(voc_ratio, 0.05, f"人声轨 800Hz 占比过低: {voc_ratio:.4f}")
        self.assertGreater(
            voc_ratio, 3 * acc_ratio,
            f"人声轨 800Hz 占比应显著高于伴奏轨: {voc_ratio:.4f} vs {acc_ratio:.6f}")

    def test_denoise_path(self):
        y, sr, _ = synth_input()
        den = spectral_denoise(y.mean(axis=0)[: sr * 2], sr)   # y 是 (2, N)，沿声道轴求均值得单声道
        self.assertEqual(len(den), sr * 2)
        self.assertEqual(den.dtype, np.float32)

    def test_progress_reporting(self):
        y, sr, _ = synth_input()
        seen = []
        separate_2stem(y, sr, denoise=False,
                       report=lambda stage, progress: seen.append((stage, progress)))
        self.assertTrue(seen, "引擎应上报进度")
        self.assertTrue(all(0.0 <= p <= 1.0 for _, p in seen))
        self.assertEqual(len(seen), len({s for s, _ in seen}), "阶段名不应重复")

    def test_cancel_check_raises(self):
        y, sr, _ = synth_input()

        def _cancel():
            raise TaskCancelled("测试取消")

        with self.assertRaises(TaskCancelled):
            separate_2stem(y, sr, denoise=False, check=_cancel)

    def test_probe_duration(self):
        y, sr, dur = synth_input()
        wav = self.tmp / "probe.wav"
        sf.write(str(wav), y.T, sr, subtype="PCM_16")
        self.assertAlmostEqual(probe_duration(wav), dur, places=1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
