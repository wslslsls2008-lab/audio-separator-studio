# -*- coding: utf-8 -*-
"""走分轨工具 API：上传 original_song.wav -> ensemble 分离 -> 复制 vocals.wav 为投稿素材。

注意：/api/separate 现在是异步接口（立即返回 202），这里轮询 /api/tasks/{id} 等结果。
"""
import shutil
import sys
import time
from pathlib import Path

import requests

BASE = Path(__file__).resolve().parents[2]   # 项目根目录（脚本已移到 tools/bilibili_test/）
OUT = BASE / "output" / "_bilibili_test"
SRC = OUT / "original_song.wav"
SUBM = OUT / "submission_vocals.wav"
API = "http://127.0.0.1:8765"
POLL_INTERVAL_S = 2.0
TIMEOUT_S = 7200


def wait_task(task_id: str) -> dict:
    """轮询任务直到结束，返回最终状态。"""
    deadline = time.time() + TIMEOUT_S
    last_stage = None
    while time.time() < deadline:
        task = requests.get(f"{API}/api/tasks/{task_id}", timeout=60).json()
        stage = task.get("stage") or task.get("status")
        if stage != last_stage:
            print(f"  [{task.get('status')}] {stage}  {task.get('progress', 0) * 100:.0f}%")
            last_stage = stage
        if task["status"] in ("done", "failed", "cancelled"):
            return task
        time.sleep(POLL_INTERVAL_S)
    raise TimeoutError(f"任务 {task_id} 超过 {TIMEOUT_S}s 未结束")


def main():
    r = requests.post(f"{API}/api/upload", files={"file": (SRC.name, open(SRC, "rb"), "audio/wav")}, timeout=600)
    r.raise_for_status()
    up = r.json()
    task_id = up["task_id"]
    print(f"upload: task_id={task_id} duration={up['duration']}s sr={up['sample_rate']}")

    t0 = time.time()
    r = requests.post(f"{API}/api/separate/{task_id}", json={"mode": "ensemble"}, timeout=60)
    if r.status_code not in (200, 202):
        print(r.text)
        sys.exit(1)
    print(f"separate 已提交（HTTP {r.status_code}），开始轮询…")

    task = wait_task(task_id)
    print(f"任务结束：status={task['status']}  总耗时 {time.time() - t0:.1f}s")
    if task["status"] != "done":
        print("分离未成功：", task.get("error") or task["status"])
        sys.exit(1)

    for tr in task["tracks"]:
        print(f"  {tr['name']}: dur={tr['duration']}s path={tr['path']}")

    tracks = {tr["name"]: Path(tr["path"]) for tr in task["tracks"]}
    for need in ("vocals", "accompaniment"):
        if need not in tracks or not tracks[need].exists():
            print(f"缺少 {need}.wav 产出！")
            sys.exit(1)
        if tracks[need].stat().st_size == 0:
            print(f"{need}.wav 为空文件！")
            sys.exit(1)
    shutil.copyfile(tracks["vocals"], SUBM)
    print(f"已复制 -> {SUBM} ({SUBM.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
