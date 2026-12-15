# Audio Separator Studio · 本地音频分轨工具

[![Python](https://img.shields.io/badge/python-3.11-blue.svg)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.139-009688.svg)](https://fastapi.tiangolo.com/)
[![License](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

参考 UVR5 / Demucs 功能集的本地音频分轨 Web 工具：四种分离引擎、真实进度条、随时取消、一键打包下载。
**所有处理均在本地完成，音频不会上传到任何服务器。**

> 仓库：<https://github.com/wslslsls2008-lab/audio-separator-studio>（私有）
> 版本 v0.2.0 ｜ Windows x64 ｜ Python 3.11 ｜ 许可 MIT

## 获取代码

```bash
git clone https://github.com/wslslsls2008-lab/audio-separator-studio.git
cd audio-separator-studio
```

不想用 git 的话，在 GitHub 页面点 **Code → Download ZIP**，解压后双击 `启动分轨工具.bat` 即可。

仓库**不含模型权重，也不含任何音频文件**：`uploads/`、`output/`、`models/` 均被 `.gitignore` 忽略，
MDX 模型需按下文「模型下载说明」自行放置（不放也能用 2stem 与 4stem）。

## 快速开始（一键启动）

**日常使用无需命令行，双击即可：**

1. 双击 **`启动分轨工具.bat`** —— 自动检测服务：
   - 服务未运行：在后台隐藏启动 `app.py`（工作目录为本目录，`uploads/`、`output/` 等相对路径正确），轮询等待就绪（最多 180 秒），然后自动打开默认浏览器；
   - 服务已在运行：直接打开浏览器，不重复启动。
2. 浏览器自动打开 `http://127.0.0.1:8765`；
3. 把音频**拖入上传框**（mp3/wav/flac/m4a/ogg，单文件 ≤200MB）；
4. **选模式**（怎么选见下表）→ 点「开始分离」；
5. 页面显示**真实进度条与当前阶段**，可随时**取消**；
6. 完成后**在线试听每条音轨、单独下载，或一键打包 ZIP**（结果同时保存在 `output/{任务ID}/`）。

停止服务：双击 **`停止分轨工具.bat`**（按 8765 端口找到进程并结束，随后确认端口释放）。

换新电脑部署：装好 Python 3.11（加入 PATH）→ 双击 **`安装依赖.bat`**（`pip install -r requirements.txt`）→ 双击 `启动分轨工具.bat`。可选引擎（demucs / audio-separator / onnxruntime-gpu / MDX 模型）见下文。所有 bat 均用 `%~dp0` 相对定位，整个目录拷走即可用。

**四种模式怎么选：**

| 你想要 | 选这个 |
|--------|--------|
| 最快出结果、没显卡、先听个大概 | **2stem**（默认，纯 CPU 几秒出 2 轨） |
| 伴奏/人声质量明显更好（做伴奏、扒带） | **mdx**（首次加载模型稍慢） |
| 想单独拿到鼓、贝斯（remix、练乐器） | **4stem**（demucs，4 轨） |
| 追求最佳人声质量、愿意等 2 倍时间 | **ensemble**（demucs+MDX 融合） |

> 页面上不可用的模式会自动**置灰禁用**，并在下方写明缺什么（未装 demucs、缺模型文件等），
> 不用再靠"点了才报错"来猜。

面向小白的逐步教程见 **[使用教程.md](使用教程.md)**。

## 启动（命令行方式）

```bash
cd audio-separator-studio

# 方式一
python app.py

# 方式二
uvicorn app:app --host 127.0.0.1 --port 8765
```

## 为什么不打包成 PyInstaller 单文件 exe？

本工具**刻意不采用** PyInstaller 打包方案，理由：

1. **体积巨大**：torch（CUDA 版数 GB）+ demucs + librosa/scipy 全套科学计算依赖，
   打出的 exe 及 `_internal` 目录可达数 GB，远超本目录现有体积；
2. **易碎、兼容性差**：torch/demucs/onnxruntime 对 CUDA、cuDNN DLL 有严格版本对应，
   PyInstaller 冻结后动态库加载路径、GPU 探测、子进程 worker（`mdx_worker.py`）经常出问题，
   且单文件模式每次启动要先解压到临时目录、杀软误报率高；
3. **启动器方案已足够**：目标机器只需装一次 Python 3.11 + 依赖（`安装依赖.bat`），
   之后 `启动分轨工具.bat` 双击即用，体验与 exe 无差别，且模型/依赖可随时 pip 升级，
   出错时日志（`server_err.log`）可直接查看，排障远比冻结后的 exe 容易。

浏览器打开 http://127.0.0.1:8765 即可使用。

## 依赖

```bash
pip install -r requirements.txt
```

必需依赖只覆盖 **Web 服务 + 2stem 引擎**，装完就能用。三个引擎是可选增强：

```bash
pip install demucs                 # 4stem / ensemble
pip install audio-separator        # mdx / ensemble（还需模型文件，见下）
pip install onnxruntime-gpu        # 可选 GPU 加速（CUDA 12 系对应 1.22.x）
                                   # 与 CPU 版 onnxruntime 冲突，二选一
```

环境已验证组合：Python 3.11.9 / fastapi 0.139.0 / uvicorn 0.51.0 / librosa 0.11.0 /
numpy 2.4.6 / scipy 1.17.1 / soundfile 0.14.0 / torch 2.11.0+cu128 / demucs 4.1.0 /
audio-separator 0.48.0 / onnxruntime-gpu 1.22.0。

**ffmpeg**：仅作解码兜底（soundfile / librosa 都读不了的格式，如部分 m4a）。
代码优先使用 `imageio_ffmpeg` 自带的现代 ffmpeg，其次才是 PATH 里的 `ffmpeg`
——本机 PATH 中的 ffmpeg 是 2013 年的老版本，直接用会缺编码器与现代选项。

## 功能

| 模式 | 引擎 | 说明 |
|------|------|------|
| 2stem（默认） | 引擎 A | 中置声道提取（mid/side）+ librosa HPSS 谱掩码细化，输出 人声/伴奏 两轨；可选谱减降噪。免费、CPU 即可 |
| mdx | 引擎 C | MDX-Net 模式（UVR5 同源 `audio-separator` 包，子进程 worker 调用），输出 人声/伴奏 两轨，质量显著优于引擎 A；优先用 onnxruntime CUDA GPU，加载失败自动回退 CPU |
| 4stem（可选） | 引擎 B | demucs `htdemucs` 四轨（vocals/drums/bass/other），cuda 可用时自动用 GPU；模型进程内全局缓存，重复调用免重复加载 |
| ensemble | 引擎 D | 集成模式：demucs 人声 与 MDX 人声 逐帧中值融合（0.5x 软限幅），伴奏 = 原曲 − 融合人声；耗时约为单引擎 2 倍 |

**任务管理（v0.2 新增）**

- **异步分离**：`POST /api/separate/{id}` 立即返回 202，重计算在后台线程/子进程执行，页面不再卡在"分离中…"。
- **真实进度**：各引擎在关键阶段上报阶段名与 0~1 进度（demucs 按分段回调，MDX 子进程无法细分，会如实标注）。
- **随时取消**：引擎在检查点轮询取消标志；demucs 通过分段回调中断，MDX 通过终止子进程中断，取消后自动丢弃半成品。
- **一键打包**：`GET /api/tasks/{id}/zip` 把全部音轨打成 zip。
- **自动清理**：后台线程每 10 分钟回收超过 TTL（默认 24 小时）且已结束的任务，连同 `uploads/`、`output/` 下的对应文件一起删；也可手动 `POST /api/cleanup` 或在页面上逐个删除。
  **只清理本服务登记过的任务**，服务重启前留下的历史文件一律不动。
- **引擎探测**：`GET /api/health` 毫秒级返回四种模式是否可用及原因（只读包元数据与模型文件，不导入重依赖）。

**可调参数（环境变量）**

| 变量 | 默认 | 含义 |
|------|------|------|
| `SEP_TASK_TTL_HOURS` | `24` | 任务过期回收时间（小时） |
| `SEP_CLEANUP_INTERVAL_S` | `600` | 清理线程轮询间隔（秒） |
| `SEP_MAX_TASKS` | `60` | 内存中保留的任务数上限，超出时淘汰最老的已结束任务 |

## 模型下载说明

引擎 C（MDX）使用 UVR5 的 MDX-Net ONNX 权重，需放置于 `models/` 目录
（默认 `UVR-MDX-NET-Inst_HQ_3.onnx`，约 64MB）：

```
models/UVR-MDX-NET-Inst_HQ_3.onnx
```

如缺失可手动下载（任选其一）：

```bash
# HuggingFace 镜像（国内可达）
curl -L -o models/UVR-MDX-NET-Inst_HQ_3.onnx \
  https://hf-mirror.com/Tha456/uvr5-models/resolve/main/UVR-MDX-NET-Inst_HQ_3.onnx

# UVR 官方仓库（GitHub Releases；原始地址：
# https://github.com/TRvlvr/model_repo/releases/download/all_public_uvr_models/UVR-MDX-NET-Inst_HQ.onnx）
```

若文件未就位，worker 启动时 `audio-separator` 也会尝试自行联网下载（需可访问 GitHub）。
MDX 在 GPU（CUDA provider）加载失败时会自动回退 CPU 推理，服务不会中断，仅速度变慢。

## API

| 方法 | 路径 | 说明 |
|------|------|------|
| `GET` | `/api/health` | 服务状态、四种模式可用性与原因、任务计数、上传/回收限制 |
| `POST` | `/api/upload` | multipart 上传音频（mp3/wav/flac/m4a/ogg），返回 `task_id`、`duration`；只读文件头取时长，不解码整首；单文件上限 200MB（超限返回 413） |
| `POST` | `/api/separate/{task_id}` | body `{"mode": "2stem"\|"mdx"\|"4stem"\|"ensemble", "denoise": bool}`，**立即返回 202**；模式不可用返回 400，重复提交返回 409 |
| `GET` | `/api/tasks` | 最近任务列表（不含音轨明细） |
| `GET` | `/api/tasks/{task_id}` | 任务状态：`status`（uploaded/queued/processing/done/failed/cancelled）、`progress`、`stage`、`tracks`、`error` |
| `GET` | `/api/tracks/{task_id}` | 旧接口兼容，等价于上一条 |
| `POST` | `/api/tasks/{task_id}/cancel` | 取消排队或处理中的任务 |
| `DELETE` | `/api/tasks/{task_id}` | 删除任务及其上传文件、分离产物（处理中需先取消） |
| `GET` | `/api/tasks/{task_id}/zip` | 打包下载该任务全部音轨 |
| `POST` | `/api/cleanup` | 手动触发一次过期任务回收 |
| `GET` | `/output/{task_id}/*.wav`、`GET /static/*` | 静态资源；`GET /` 返回前端页面 |

**调用示例**

```bash
# 1) 上传
curl -F "file=@song.mp3" http://127.0.0.1:8765/api/upload
# -> {"task_id":"ab12cd34ef56","filename":"song.mp3","duration":213.4,"sample_rate":44100}

# 2) 提交分离（立即返回）
curl -X POST http://127.0.0.1:8765/api/separate/ab12cd34ef56 \
     -H "Content-Type: application/json" -d '{"mode":"2stem","denoise":false}'

# 3) 轮询进度
curl http://127.0.0.1:8765/api/tasks/ab12cd34ef56
# -> {"status":"processing","progress":0.5,"stage":"HPSS 谐波/打击分解",...}
```

## 测试

```bash
python -m unittest discover -s tests -v     # 全部
python tests/test_pipeline.py               # 仅引擎 A 数值验证
python tests/test_api.py                    # 仅 API 契约
```

- `tests/test_pipeline.py`：numpy 合成 5 秒立体声（440Hz 基底居中、800Hz 人声居中、330Hz 伴奏分置左右侧），
  断言输出 2 个 wav、时长一致、人声轨 800Hz 频段能量占比显著高于伴奏轨；另覆盖降噪、进度上报、取消检查点、时长探测。
- `tests/test_api.py`：用 FastAPI TestClient 覆盖健康检查、上传校验、异步分离 + 轮询、ZIP 打包、取消、删除、过期清理。
  只跑 2stem，不触发 demucs / MDX；上传与输出目录全部重定向到临时目录，**不会碰真实的 `uploads/` 与 `output/`**。

> 首次运行会触发 librosa/numba 的冷启动 JIT 编译，本机实测首帧 `librosa.stft` 约 66 秒，
> 之后同样调用只要 0.01 秒。这是环境冷启动开销，不是代码卡死。

## 目录结构

```
audio_separator/
├── app.py               # FastAPI 服务：任务模型、异步分离、进度/取消、清理、ZIP、健康检查
├── engine.py            # 分离引擎实现（numpy/librosa/torch/demucs/audio-separator 重依赖）
├── config.py            # 路径与运行参数（无重依赖，app/engine 共用）
├── mdx_worker.py        # 引擎 C 子进程 worker（audio-separator 包，隔离包名冲突 + GPU 探测回退）
├── models/              # MDX-Net ONNX 权重（约 64MB，缺失时见上文下载说明）
├── requirements.txt     # 依赖清单（demucs / audio-separator / onnxruntime-gpu 为可选增强）
├── build_release.py     # 打包脚本：生成轻量发行包 zip + SHA256 + 文件清单
├── README.md
├── 使用教程.md
├── LICENSE              # MIT（仅覆盖本仓库代码，不含第三方权重）
├── static/
│   └── index.html       # 深色系前端（拖拽上传/四模式/进度条/取消/每轨播放器/打包下载/任务列表）
├── tests/
│   ├── test_pipeline.py # 引擎 A 数值自验证
│   └── test_api.py      # API 契约测试
├── tools/
│   └── bilibili_test/   # B 站投稿过审测试脚本（与分轨本体解耦，见使用教程第七节）
├── uploads/             # 运行时生成：上传的原始音频（已 gitignore，不入库）
└── output/              # 运行时生成：output/{task_id}/ 各轨 16bit wav；.mdx_tmp/ 为 worker 临时目录（已 gitignore）
```

## 发行包

```bash
python build_release.py
```

在项目同级目录生成 `audio_separator_release/AudioSeparatorStudio-v0.2.0-win64.zip`
及其 `.sha256` 校验文件，内含 `RELEASE_MANIFEST.json`（逐文件大小与 SHA256）。
发行包只收录源码与脚本，**不含模型、不含用户音频**，体积不到 100KB，可直接分发。

## 许可证与权重声明

- **本仓库代码**：MIT，见 [LICENSE](LICENSE)。
- **demucs**：代码为 MIT，但官方预训练权重（`htdemucs` 等）由上游作者声明**仅供科研用途**，
  商业分发需自行训练权重或取得授权。4stem / ensemble 模式会用到该权重。
- **audio-separator / MDX-Net（UVR5）**：上游仓库的许可与权重用途限制以各自项目为准，
  本仓库仅以子进程方式调用，不分发其权重。
- **本仓库不分发任何模型权重与音频文件**；`models/` 目录被 `.gitignore` 忽略，
  权重需使用者自行下载并自行承担相应许可责任。

## 安全与隐私

- 服务默认只监听 `127.0.0.1:8765`，局域网内其他设备无法访问；
- 上传与分离结果只写入本机 `uploads/` 与 `output/`，页面上的删除按钮与自动清理只作用于本服务登记过的任务；
- 不联网、不上传音频；仅在缺少 MDX 模型且选择了 mdx 模式时，`audio-separator` 才会尝试自行下载权重。
