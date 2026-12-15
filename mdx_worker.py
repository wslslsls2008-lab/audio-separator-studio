# -*- coding: utf-8 -*-
"""MDX-Net 分离 子进程 worker（引擎 C，UVR5 同源 audio-separator 包）。

为什么用子进程：pip 包 `audio-separator` 的模块名 audio_separator 与本项目目录
code/audio_separator 同名。进程内直接 import 时，本目录会被当作 namespace package
遮蔽 pip 包（或反过来互相干扰），因此所有 audio_separator 包的 import 必须发生在
独立子进程中，且本 worker 启动后第一步就清掉 sys.path 里指向本目录的条目。

GPU：onnxruntime-gpu（CUDA12 系）需要 cublasLt64_12 / cudnn64_9 等 DLL，
torch cu128 的 torch\\lib 目录自带全套；worker 启动时把该目录前置到 PATH
并探测 CUDA session 是否真正可用，失败自动回退 CPUExecutionProvider。

用法:
    python mdx_worker.py <input_audio> <output_dir> [model_filename]

成功时向 stdout 输出一行 JSON：
    {"ok": true, "provider": "cuda|cpu", "time_s": ..., "vocals": ..., "instrumental": ...}
失败时输出 {"ok": false, "error": ...} 并以非 0 退出码结束。
"""
import json
import os
import sys
import time
from pathlib import Path

WORKER_FILE = Path(__file__).resolve()
BASE_DIR = WORKER_FILE.parent            # code/audio_separator（与 pip 包同名，必须从 sys.path 移除）
MODEL_DIR = BASE_DIR / "models"
DEFAULT_MODEL = "UVR-MDX-NET-Inst_HQ_3.onnx"


def _clean_sys_path() -> None:
    """移除 sys.path 中解析后等于本目录（code/audio_separator）的条目。"""
    keep = []
    for entry in sys.path:
        try:
            resolved = Path(entry or ".").resolve()
        except OSError:
            keep.append(entry)
            continue
        if resolved == BASE_DIR:
            continue
        keep.append(entry)
    sys.path[:] = keep


def _probe_onnx_provider() -> str:
    """让 onnxruntime CUDA provider 可用并实测其能否加载；返回 'cuda' 或 'cpu'。

    torch cu128 的 DLL 目录（含 cublasLt64_12.dll / cudnn64_9.dll）前置进 PATH；
    用一个最小 onnx 图实测创建 session。CUDA DLL 缺失时 session 会静默回退 CPU
    （不抛异常），据此判断真实可用性。
    """
    torch_lib = None
    try:
        import torch  # noqa: F401  # 仅用于定位其自带的 CUDA DLL 目录
        candidate = Path(torch.__file__).resolve().parent / "lib"
        if candidate.is_dir() and any(candidate.glob("cublasLt64_*.dll")):
            torch_lib = candidate
    except Exception:
        pass
    if torch_lib is not None:
        os.environ["PATH"] = str(torch_lib) + os.pathsep + os.environ.get("PATH", "")
        os.add_dll_directory(str(torch_lib))

    import numpy as np
    import onnxruntime as ort

    cuda_available = False
    if "CUDAExecutionProvider" in ort.get_available_providers():
        try:  # 构造最小可执行图实测 CUDA（IR 版本取 9，兼容旧 ORT）
            import onnx
            from onnx import TensorProto, helper
            node = helper.make_node("Add", ["a", "b"], ["c"])
            graph = helper.make_graph(
                [node], "probe",
                [helper.make_tensor_value_info("a", TensorProto.FLOAT, [2]),
                 helper.make_tensor_value_info("b", TensorProto.FLOAT, [2])],
                [helper.make_tensor_value_info("c", TensorProto.FLOAT, [2])],
            )
            model = helper.make_model(graph, opset_imports=[helper.make_opsetid("", 13)])
            model.ir_version = 9
            sess = ort.InferenceSession(
                model.SerializeToString(),
                providers=["CUDAExecutionProvider", "CPUExecutionProvider"],
            )
            cuda_available = "CUDAExecutionProvider" in sess.get_providers()
        except Exception:
            cuda_available = False
    return "cuda" if cuda_available else "cpu"


def main() -> int:
    t0 = time.time()
    result = {"ok": False, "provider": None, "time_s": None,
              "vocals": None, "instrumental": None, "model": None, "error": None}
    try:
        if len(sys.argv) < 3:
            raise ValueError("用法: python mdx_worker.py <input_audio> <output_dir> [model_filename]")
        input_audio = Path(sys.argv[1]).resolve()
        out_dir = Path(sys.argv[2]).resolve()
        model_name = sys.argv[3] if len(sys.argv) > 3 else DEFAULT_MODEL
        out_dir.mkdir(parents=True, exist_ok=True)

        _clean_sys_path()
        provider = _probe_onnx_provider()
        result["provider"] = provider
        result["model"] = model_name

        from audio_separator.separator import Separator

        if provider != "cuda":
            # GPU provider 实际不可用：强制 audio-separator 只用 CPU，绝不让其
            # 因 CUDA 加载失败而抛异常挂掉。
            import onnxruntime as ort
            import audio_separator.separator.separator as _sep_mod
            _sep_mod.ort.get_available_providers = lambda: ["CPUExecutionProvider"]

        separator = Separator(
            model_file_dir=str(MODEL_DIR),
            output_dir=str(out_dir),
            output_format="WAV",
            sample_rate=44100,
        )
        separator.load_model(model_name)  # 失败时内部抛异常
        out_files = separator.separate(str(input_audio))

        # audio-separator 输出文件名含 "(Vocals)" / "(Instrumental)" 标记
        vocals_path, inst_path = None, None
        for name in out_files:
            low = name.lower()
            if "instrumental" in low:
                inst_path = out_dir / name
            elif "vocals" in low:
                vocals_path = out_dir / name
        if vocals_path is None or inst_path is None or not vocals_path.exists() or not inst_path.exists():
            raise RuntimeError(f"分离产物缺失，期望 vocals/instrumental wav，实际输出: {out_files}")

        result["ok"] = True
        result["vocals"] = str(vocals_path)
        result["instrumental"] = str(inst_path)
        result["time_s"] = round(time.time() - t0, 1)
    except Exception as e:  # noqa: BLE001  # 任何失败都要以 JSON 上报，绝不让服务挂掉
        result["ok"] = False
        result["error"] = f"{type(e).__name__}: {e}"
        result["time_s"] = round(time.time() - t0, 1)

    print(json.dumps(result, ensure_ascii=False))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
