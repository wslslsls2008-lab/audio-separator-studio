# -*- coding: utf-8 -*-
"""构建 Audio Separator Studio 的 Windows 轻量发行包。

只收录源码与脚本，不含 uploads/、output/、models/、缓存与日志，
保证发行包体积在 200KB 以内，可直接分发或随仓库发布。

用法：
    python build_release.py
"""
from __future__ import annotations

import hashlib
import json
import re
import zipfile
from datetime import datetime
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent
WORKSPACE_DIR = PROJECT_DIR.parent
RELEASE_DIR = WORKSPACE_DIR / "audio_separator_release"
RELEASE_PREFIX = "AudioSeparatorStudio"

ROOT_FILES = [
    "app.py",
    "engine.py",
    "config.py",
    "mdx_worker.py",
    "demo_example.py",
    "build_release.py",
    "requirements.txt",
    "README.md",
    "使用教程.md",
    "LICENSE",
    ".gitignore",
    "启动分轨工具.bat",
    "停止分轨工具.bat",
    "安装依赖.bat",
]

DIR_GLOBS = [
    ("static", "*.html"),
    ("tests", "*.py"),
    ("tools/bilibili_test", "*.py"),
]

MODEL_NOTICE = """模型文件未包含在发行包中。

MDX-Net 权重（约 64MB）需自行下载后放到本目录：
    models/UVR-MDX-NET-Inst_HQ_3.onnx

下载地址与许可说明见 README.md 的「模型下载说明」与「许可证与权重声明」。
未放置模型时，2stem 与 4stem 模式仍可正常使用，仅 mdx / ensemble 不可用。
"""


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def package_version() -> str:
    source = (PROJECT_DIR / "config.py").read_text(encoding="utf-8")
    match = re.search(r'APP_VERSION\s*=\s*"([^"]+)"', source)
    if not match:
        raise ValueError("无法从 config.py 读取 APP_VERSION")
    return match.group(1)


def collect_files() -> list[tuple[Path, str]]:
    files: list[tuple[Path, str]] = []
    for name in ROOT_FILES:
        files.append((PROJECT_DIR / name, name))
    for sub, pattern in DIR_GLOBS:
        for path in sorted((PROJECT_DIR / sub).glob(pattern)):
            if path.is_file():
                files.append((path, f"{sub}/{path.name}"))
    return files


def build() -> Path:
    version = package_version()
    release_name = f"{RELEASE_PREFIX}-v{version}-win64"
    archive_path = RELEASE_DIR / f"{release_name}.zip"
    RELEASE_DIR.mkdir(parents=True, exist_ok=True)

    files = collect_files()
    missing = [str(path) for path, _ in files if not path.is_file()]
    if missing:
        raise FileNotFoundError("发行包缺少文件：" + "、".join(missing))

    manifest = {
        "name": "Audio Separator Studio",
        "version": version,
        "platform": "Windows x64",
        "python": "3.11",
        "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "models_included": False,
        "user_audio_included": False,
        "files": [
            {"path": archive_name, "size": path.stat().st_size, "sha256": sha256(path)}
            for path, archive_name in files
        ],
    }
    manifest_text = json.dumps(manifest, ensure_ascii=False, indent=2)

    with zipfile.ZipFile(archive_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for path, archive_name in files:
            archive.write(path, f"{release_name}/{archive_name}")
        archive.writestr(f"{release_name}/RELEASE_MANIFEST.json", manifest_text)
        archive.writestr(f"{release_name}/models/README.txt", MODEL_NOTICE)

    with zipfile.ZipFile(archive_path) as archive:
        broken = archive.testzip()
        if broken:
            raise RuntimeError(f"发行包损坏：{broken}")
        names = set(archive.namelist())
        for _, archive_name in files:
            if f"{release_name}/{archive_name}" not in names:
                raise RuntimeError(f"发行包缺少条目：{archive_name}")

    archive_hash = sha256(archive_path)
    archive_path.with_suffix(".zip.sha256").write_text(
        f"{archive_hash}  {archive_path.name}\n", encoding="utf-8"
    )
    print(f"发行包：{archive_path}")
    print(f"SHA256：{archive_hash}")
    print(f"文件数：{len(files) + 2}")
    print(f"体积：{archive_path.stat().st_size / 1024:.1f} KB")
    return archive_path


if __name__ == "__main__":
    build()
