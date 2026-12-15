# -*- coding: utf-8 -*-
"""API 契约测试（FastAPI TestClient，不需要真实启动服务）。

覆盖：健康检查与引擎探测、上传、异步分离 + 轮询、ZIP 打包、取消、删除、过期清理。
只跑 2stem 引擎（纯 CPU、无模型），不会触发 demucs / MDX。

运行：python tests/test_api.py   或   python -m unittest discover -s tests -v
"""
import sys
import tempfile
import time
import unittest
from pathlib import Path

import numpy as np
import soundfile as sf

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import app  # noqa: E402
import engine  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402


def synth_wav(path: Path, seconds: float = 1.0, sr: int = 44100) -> Path:
    t = np.arange(int(sr * seconds)) / sr
    base = np.sin(2 * np.pi * 440 * t)
    side = 0.3 * np.sin(2 * np.pi * 330 * t)
    stereo = np.stack([base + side, base - side]).astype(np.float32)
    sf.write(str(path), stereo.T, sr, subtype="PCM_16")
    return path


class ApiTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="sep_api_"))
        cls._orig = (app.UPLOAD_DIR, app.OUTPUT_DIR, app.MDX_TMP_DIR,
                     engine.OUTPUT_DIR, engine.MDX_TMP_DIR)
        # 全部指向临时目录，绝不碰真实的 uploads/ 与 output/
        app.UPLOAD_DIR = cls.tmp / "uploads"
        app.OUTPUT_DIR = engine.OUTPUT_DIR = cls.tmp / "output"
        app.MDX_TMP_DIR = engine.MDX_TMP_DIR = cls.tmp / "output" / ".mdx_tmp"
        app.UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
        app.OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
        cls.client = TestClient(app.app)
        cls.client.__enter__()   # 触发 lifespan（启动清理线程）

    @classmethod
    def tearDownClass(cls):
        cls.client.__exit__(None, None, None)
        (app.UPLOAD_DIR, app.OUTPUT_DIR, app.MDX_TMP_DIR,
         engine.OUTPUT_DIR, engine.MDX_TMP_DIR) = cls._orig

    # ------------------------------------------------------------ 工具
    def _upload(self, name="in.wav", seconds=1.0) -> str:
        wav = synth_wav(self.tmp / name, seconds=seconds)
        with open(wav, "rb") as f:
            r = self.client.post("/api/upload", files={"file": (name, f, "audio/wav")})
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()["task_id"]

    def _wait(self, task_id: str, timeout: float = 900.0) -> dict:
        deadline = time.time() + timeout
        while time.time() < deadline:
            r = self.client.get(f"/api/tasks/{task_id}")
            self.assertEqual(r.status_code, 200, r.text)
            data = r.json()
            if data["status"] in ("done", "failed", "cancelled"):
                return data
            time.sleep(0.2)
        self.fail(f"任务 {task_id} 超时未结束")

    # ------------------------------------------------------------ 用例
    def test_health_reports_engines(self):
        r = self.client.get("/api/health")
        self.assertEqual(r.status_code, 200)
        data = r.json()
        self.assertEqual(data["status"], "ok")
        for mode in ("2stem", "4stem", "mdx", "ensemble"):
            self.assertIn(mode, data["engines"])
            self.assertIn("available", data["engines"][mode])
            self.assertIn("detail", data["engines"][mode])
        self.assertTrue(data["engines"]["2stem"]["available"])
        self.assertIn("max_upload_mb", data["limits"])

    def test_upload_rejects_unknown_extension(self):
        r = self.client.post("/api/upload", files={"file": ("a.txt", b"hello", "text/plain")})
        self.assertEqual(r.status_code, 400)

    def test_upload_rejects_broken_audio(self):
        r = self.client.post("/api/upload", files={"file": ("bad.wav", b"not-audio", "audio/wav")})
        self.assertEqual(r.status_code, 400)

    def test_unknown_task_returns_404(self):
        self.assertEqual(self.client.get("/api/tasks/nosuchtask").status_code, 404)
        self.assertEqual(self.client.post("/api/separate/nosuchtask",
                                          json={"mode": "2stem"}).status_code, 404)

    def test_separate_rejects_unknown_mode(self):
        task_id = self._upload("mode.wav")
        r = self.client.post(f"/api/separate/{task_id}", json={"mode": "8stem"})
        self.assertEqual(r.status_code, 400)

    def test_full_2stem_flow_with_zip_and_delete(self):
        task_id = self._upload("flow.wav", seconds=1.0)

        r = self.client.post(f"/api/separate/{task_id}", json={"mode": "2stem", "denoise": False})
        self.assertEqual(r.status_code, 202, r.text)
        self.assertIn(r.json()["status"], ("queued", "processing"))

        final = self._wait(task_id)
        self.assertEqual(final["status"], "done", final.get("error"))
        self.assertEqual({t["name"] for t in final["tracks"]}, {"vocals", "accompaniment"})
        self.assertEqual(final["progress"], 1.0)
        for track in final["tracks"]:
            self.assertTrue(Path(track["path"]).is_file())

        # ZIP 打包
        z = self.client.get(f"/api/tasks/{task_id}/zip")
        self.assertEqual(z.status_code, 200)
        self.assertEqual(z.headers["content-type"], "application/zip")
        self.assertGreater(len(z.content), 0)

        # 已完成任务不能再取消
        self.assertEqual(self.client.post(f"/api/tasks/{task_id}/cancel").status_code, 409)

        # 删除后文件与任务一起消失
        self.assertEqual(self.client.delete(f"/api/tasks/{task_id}").status_code, 200)
        self.assertEqual(self.client.get(f"/api/tasks/{task_id}").status_code, 404)
        self.assertFalse((app.OUTPUT_DIR / task_id).exists())

    def test_cancel_marks_running_task(self):
        task = app.Task(task_id="canceltest01", file=app.UPLOAD_DIR / "canceltest01.wav",
                        filename="x.wav", duration=1.0, status="processing")
        with app.TASKS_LOCK:
            app.TASKS[task.task_id] = task
        try:
            r = self.client.post(f"/api/tasks/{task.task_id}/cancel")
            self.assertEqual(r.status_code, 200, r.text)
            self.assertTrue(task.cancel_event.is_set())
            # 处理中的任务不允许直接删除
            self.assertEqual(self.client.delete(f"/api/tasks/{task.task_id}").status_code, 409)
        finally:
            with app.TASKS_LOCK:
                app.TASKS.pop(task.task_id, None)

    def test_cleanup_removes_expired_only(self):
        expired = app.Task(task_id="expired00001", file=app.UPLOAD_DIR / "expired00001.wav",
                           filename="old.wav", duration=1.0, status="done")
        expired.file.write_bytes(b"0")
        out_dir = app.OUTPUT_DIR / expired.task_id
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "vocals.wav").write_bytes(b"0")
        expired.updated_at = time.time() - 3600 * 48

        running = app.Task(task_id="running00001", file=app.UPLOAD_DIR / "running00001.wav",
                           filename="run.wav", duration=1.0, status="processing")
        running.file.write_bytes(b"0")
        running.updated_at = time.time() - 3600 * 48   # 同样很老，但仍在处理

        with app.TASKS_LOCK:
            app.TASKS[expired.task_id] = expired
            app.TASKS[running.task_id] = running
        try:
            result = app.cleanup_expired(ttl_hours=1)
            self.assertIn(expired.task_id, result["removed"])
            self.assertNotIn(running.task_id, result["removed"])
            self.assertFalse(expired.file.exists())
            self.assertFalse(out_dir.exists())
            self.assertTrue(running.file.exists())
        finally:
            with app.TASKS_LOCK:
                app.TASKS.pop(expired.task_id, None)
                app.TASKS.pop(running.task_id, None)
            running.file.unlink(missing_ok=True)

    def test_task_list_endpoint(self):
        task_id = self._upload("list.wav")
        r = self.client.get("/api/tasks")
        self.assertEqual(r.status_code, 200)
        ids = [t["task_id"] for t in r.json()["tasks"]]
        self.assertIn(task_id, ids)
        self.client.delete(f"/api/tasks/{task_id}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
