"""Desktop API regressions and fake-TTS/real-FFmpeg pipeline integration."""
import array
import copy
import http.client
import io
import json
import math
import os
from pathlib import Path
import shutil
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
import wave
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from studio import engine, server
from studio.desktop_render import DesktopRenderer


def ffmpeg():
    binary = shutil.which("ffmpeg")
    if binary:
        return binary
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except ImportError:
        return None


class FakeTTS:
    def __init__(self):
        self.calls = []
        self.error = None
        self.synth_error = None

    def ensure_ready(self, model):
        if self.error:
            raise RuntimeError(self.error)

    def fingerprint(self, model):
        return {"model": model, "weights": "test-model-v1"}

    def synthesize(self, text, output, **kwargs):
        self.calls.append((text, kwargs))
        if self.synth_error:
            raise RuntimeError(self.synth_error)
        values = array.array("h", (int(5000 * math.sin(2 * math.pi * 230 * i / 24000))
                                    for i in range(24000)))
        if sys.byteorder != "little":
            values.byteswap()
        with wave.open(str(output), "wb") as audio:
            audio.setnchannels(1)
            audio.setsampwidth(2)
            audio.setframerate(24000)
            audio.writeframes(values.tobytes())
        return Path(output)


class DesktopTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        self.data = self.root / "data"
        self.env = patch.dict(os.environ, {"AIREAD_ROOT": str(self.root),
            "AIREAD_DATA": str(self.data), "AIREAD_MODELS": str(self.root / "weights"),
            "AIREAD_DESKTOP": "1"})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.tts = FakeTTS()
        self.renderer = DesktopRenderer(self.root, self.data, tts=self.tts)
        self.role = {"id": "narrator", "name": "旁白", "voice": "温和男声", "traits": "平静",
                     "gender": "男", "seed": 42, "gain": 0, "speed": 1, "pause": 100,
                     "color": "#aaa"}
        self.state = {"rev": 0, "title": "测试", "chapter": "第一章", "model": "qwen3",
                      "roles": [self.role], "lines": [{"id": "l1", "role": "narrator",
                      "text": "这是完整的一句话。", "direction": "平静"}]}

    def studio(self):
        studio = server.Studio(self.data, self.root, start_worker=False, desktop_mode=True)
        studio.desktop_renderer = self.renderer
        studio.renderer = self.renderer
        return studio

    def test_desktop_opt_in_and_readiness_do_not_run_synthesis(self):
        studio = self.studio()
        self.assertEqual(studio.state()["model"], "qwen3")
        self.assertEqual(studio.state()["lines"], [])
        self.assertIsNone(studio.state()["preview"])
        with patch.object(engine, "ffmpeg_binary", return_value="packaged-ffmpeg"):
            self.assertTrue(studio.models()[-1]["available"])
            self.assertFalse(any(row["available"] for row in studio.models()[:-1]))
            self.tts.error = "缺少本地模型"
            result = studio.models()[-1]
            self.assertFalse(result["available"])
            self.assertEqual(result["reason"], "缺少本地模型")
        self.assertEqual(self.tts.calls, [])
        self.assertEqual(self.renderer.model_dir, self.root / "weights")
        studio.store["state"]["model"] = "q8"
        studio._save()
        self.assertEqual(self.studio().state()["model"], "q8")
        plain = server.Studio(self.root / "plain", self.root, start_worker=False, desktop_mode=False)
        self.assertIsNone(plain.desktop_renderer)

    def test_custom_handler_and_package_txt_import(self):
        studio = self.studio()
        class DesktopHandler(server.Handler):
            pass
        httpd = server.Server(("127.0.0.1", 0), studio, handler_class=DesktopHandler)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            connection = http.client.HTTPConnection("127.0.0.1", httpd.server_port, timeout=5)
            body = "第一章 起点\n你好，世界。".encode("utf-8")
            connection.request("POST", "/api/import?name=test.txt", body,
                               {"Content-Type": "application/octet-stream"})
            response = connection.getresponse()
            result = json.loads(response.read())
            self.assertEqual(response.status, 200)
            self.assertEqual(result["chapters"][0]["text"], "你好，世界。")
            book = io.BytesIO()
            with zipfile.ZipFile(book, "w") as archive:
                archive.writestr("META-INF/container.xml", '<container><rootfiles><rootfile full-path="book.opf"/></rootfiles></container>')
                archive.writestr("book.opf", '<package xmlns="http://www.idpf.org/2007/opf"><metadata><title>测试书</title></metadata><manifest><item id="c1" href="chapter.xhtml" media-type="application/xhtml+xml"/></manifest><spine><itemref idref="c1"/></spine></package>')
                archive.writestr("chapter.xhtml", '<html><body><h1>第一章</h1><p>这是电子书正文。</p></body></html>')
            connection.request("POST", "/api/import?name=test.epub", book.getvalue(),
                               {"Content-Type": "application/epub+zip"})
            response = connection.getresponse()
            result = json.loads(response.read())
            self.assertEqual(response.status, 200)
            self.assertEqual(result["chapters"][0]["text"], "这是电子书正文。")
            connection.close()
        finally:
            httpd.shutdown()
            httpd.server_close()
            thread.join(timeout=3)

    def test_idle_worker_exits_and_active_worker_cannot_close(self):
        studio = server.Studio(self.data, self.root, desktop_mode=True)
        worker = studio.worker
        with studio.lock:
            studio.store["jobs"].append({"status": "queued"})
        with self.assertRaisesRegex(RuntimeError, "生成任务"):
            studio.close_worker()
        self.assertFalse(studio.closed)
        with studio.lock:
            studio.store["jobs"].clear()
        studio.close_worker()
        studio.close_worker()
        self.assertFalse(worker.is_alive())
        self.assertEqual(studio.queue.unfinished_tasks, 0)
        with self.assertRaises(server.APIError) as error:
            studio.create_job({"kind": "chapter", "rev": studio.store["state"]["rev"]})
        self.assertEqual(error.exception.status, 409)

    def test_paths_must_match_before_render_or_model_load(self):
        with patch.dict(os.environ, {"AIREAD_DATA": str(self.root / "other")}):
            with self.assertRaisesRegex(RuntimeError, "不一致"):
                self.renderer(self.state, "chapter", None, self.data / "job", lambda *args: None)
        self.assertEqual(self.tts.calls, [])

    @unittest.skipUnless(ffmpeg(), "FFmpeg is unavailable")
    def test_real_mix_reference_and_cue_cache_reuse(self):
        with patch.dict(os.environ, {"AIREAD_FFMPEG": ffmpeg()}):
            first = self.renderer(self.state, "chapter", None, self.data / "first", lambda *args: None)
            second = self.renderer(self.state, "chapter", None, self.data / "second", lambda *args: None)
            self.assertEqual(len(self.tts.calls), 2)  # One voice design and one cloned cue.
            self.assertEqual(second["cacheHits"], 1)
            self.assertLessEqual(abs(first["integratedLufs"] + 18), .5)
            self.assertLessEqual(first["truePeakDbtp"], -1.45)
            self.assertTrue(self.tts.calls[1][1]["reference"].is_file())
            self.assertEqual(self.tts.calls[1][1]["reference_text"], self.tts.calls[0][0])
            self.assertIn("温和男声", self.tts.calls[0][1]["direction"])
            identity = engine._identity(self.role)[0]
            self.assertTrue((self.data / "voice-anchors" / identity / "sample.mp3").is_file())
            cues = json.loads((self.data / "second/qc.json").read_text(encoding="utf-8"))["cues"]
            self.assertEqual(cues[0]["renderer"], "qwen3")
            self.assertEqual(cues[0]["lineId"], "l1")
            self.assertGreater(cues[0]["end"], cues[0]["start"])
            changed = copy.deepcopy(self.state)
            changed["roles"][0]["voice"] = "沉稳老年男声"
            self.renderer(changed, "chapter", None, self.data / "changed", lambda *args: None)
            self.assertEqual(len(self.tts.calls), 4)

    @unittest.skipUnless(ffmpeg(), "FFmpeg is unavailable")
    def test_synthesis_failure_is_a_failed_job_without_published_mp3(self):
        studio = self.studio()
        studio.store["state"] = copy.deepcopy(self.state)
        self.tts.error = None
        with patch.dict(os.environ, {"AIREAD_FFMPEG": ffmpeg()}):
            voice_job = studio.prepare_voices({"rev": 0})
            studio._render(voice_job["id"])
            ready = studio.voice_review()["roles"][0]
            studio.confirm_voice({"rev": 0, "roleId": ready["roleId"], "sampleToken": ready["sampleToken"]})
            job_id = studio.create_job({"kind": "chapter", "rev": 0})["id"]
            self.tts.synth_error = "本地合成失败"
            studio._render(job_id)
        job = studio.store["jobs"][-1]
        self.assertEqual(job["status"], "failed")
        self.assertIn("本地合成失败", job["error"])
        self.assertFalse((self.data / "jobs" / job_id / "audio.mp3").exists())


if __name__ == "__main__":
    unittest.main()
