"""Opt-in real Windows/CPU HTTP smoke, with retained artifacts on D:.

Run: $env:AIREAD_RUN_NATIVE_E2E='1'; python -m unittest desktop.test_desktop_e2e -v
No synthesis mocks, model downloads, user libraries, or remote servers are used.
"""
import array
import copy
from datetime import datetime
import hashlib
import http.client
from http.cookies import SimpleCookie
import json
import os
from pathlib import Path
import shutil
import subprocess
import threading
import time
import unittest
from unittest.mock import patch
from urllib.parse import quote
import uuid
import wave

from desktop.launcher import DesktopServer, RESOURCES
from desktop.model_manager import Models
from desktop.workspace import Workspace


def find_ffmpeg(qa):
    configured = os.environ.get("AIREAD_FFMPEG") or shutil.which("ffmpeg")
    candidates = [Path(configured)] if configured else []
    candidates += [RESOURCES / "desktop/media/ffmpeg.exe"]
    candidates += list((qa / "buildenv/Lib/site-packages/imageio_ffmpeg/binaries").glob("ffmpeg*.exe"))
    try:
        import imageio_ffmpeg
        candidates.append(Path(imageio_ffmpeg.get_ffmpeg_exe()))
    except (ImportError, RuntimeError):
        pass
    return next((path.resolve() for path in candidates if path.is_file()), None)


@unittest.skipUnless(os.name == "nt" and os.environ.get("AIREAD_RUN_NATIVE_E2E") == "1",
                     "set AIREAD_RUN_NATIVE_E2E=1 on Windows to run real CPU synthesis")
class NativeDesktopHTTPTests(unittest.TestCase):
    def setUp(self):
        self.qa = Path("D:/A_GPT/AIRead-Desktop-QA")
        self.model_dir = self.qa / "models"
        self.runtime = Path(os.environ.get("AIREAD_RUNTIME", str(RESOURCES / "desktop/runtime/payload/qwen")))
        self.ffmpeg = find_ffmpeg(self.qa)
        if not self.ffmpeg or not (self.runtime / "qwen-tts.exe").is_file():
            self.skipTest("real FFmpeg/native Qwen runtime is not installed")
        if not self.model_dir.is_dir():
            self.skipTest("verified D: model directory is unavailable; this test never downloads weights")
        self.run_dir = self.qa / "http-e2e" / (datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:8])
        self.run_dir.mkdir(parents=True)
        self.report = {"purpose": "real DesktopServer HTTP + native CPU Qwen + FFmpeg",
                       "success": False, "run_dir": str(self.run_dir), "requests": [], "checks": []}
        self.env = patch.dict(os.environ, {"AIREAD_DESKTOP": "1", "AIREAD_DEVICE": "cpu",
            "AIREAD_MODELS": str(self.model_dir), "AIREAD_RUNTIME": str(self.runtime),
            "AIREAD_FFMPEG": str(self.ffmpeg)})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.cancel = threading.Event()
        self.models = Models(self.model_dir)
        self.work = Workspace(self.run_dir / "workspace", RESOURCES)
        self.work.studio.desktop_renderer.tts.cancel = self.cancel
        self.service = DesktopServer(self.work, self.models)
        self.worker = threading.Thread(target=self.service.serve_forever, daemon=True)
        self.worker.start()
        self.cookie = None
        self.addCleanup(self.cleanup_server)
        print("Native desktop HTTP artifacts: " + str(self.run_dir), flush=True)

    def cleanup_server(self):
        self.cancel.set()
        if self.work.busy():
            self.work.studio.desktop_renderer.tts.cancel = self.cancel
            deadline = time.monotonic() + 20
            while self.work.busy() and time.monotonic() < deadline:
                time.sleep(.2)
        self.models.cancel()
        self.service.shutdown()
        self.service.server_close()
        self.worker.join(3)
        if not self.work.busy():
            self.work.studio.close_worker()
        (self.run_dir / "report.json").write_text(json.dumps(self.report, ensure_ascii=False, indent=2), encoding="utf-8")

    def request(self, method, path, payload=None, raw=None, headers=None, expected=200, authenticated=True):
        body = raw
        request_headers = {"Origin": "http://" + self.service.netloc}
        if authenticated and self.cookie:
            request_headers["Cookie"] = self.cookie
        if payload is not None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            request_headers["Content-Type"] = "application/json"
        elif raw is not None:
            request_headers["Content-Type"] = "application/octet-stream"
        request_headers.update(headers or {})
        connection = http.client.HTTPConnection("127.0.0.1", self.service.server_port, timeout=30)
        try:
            connection.request(method, path, body, request_headers)
            response = connection.getresponse()
            content = response.read()
            response_headers = dict(response.getheaders())
            safe_path = "/session/[redacted]" if path.startswith("/session/") else path
            self.report["requests"].append({"method": method, "path": safe_path, "status": response.status})
            self.assertEqual(response.status, expected, (method, safe_path, content[:1000]))
            if response_headers.get("Content-Type", "").startswith("application/json") and content:
                content = json.loads(content)
            return content, response_headers
        finally:
            connection.close()

    def state(self):
        return self.request("GET", "/api/state")[0]

    def activate_chapter(self, chapter_id):
        state = self.state()
        return self.request("POST", "/api/library/open", {"chapterId": chapter_id, "rev": state["rev"]})[0]

    def import_book(self, filename, content):
        manuscript = self.run_dir / filename
        manuscript.write_text(content, encoding="utf-8")
        return self.request("POST", "/desktop/books/import?name=" + quote(filename), raw=manuscript.read_bytes())[0]

    def test_whole_book_render_range_and_workspace_restore(self):
        self.request("GET", "/desktop/status", expected=403, authenticated=False)
        _, headers = self.request("GET", "/session/" + self.service.secret, expected=303, authenticated=False)
        self.assertEqual(headers["Location"], "/")
        self.assertIn("HttpOnly", headers["Set-Cookie"])
        self.assertIn("SameSite=Strict", headers["Set-Cookie"])
        parsed = SimpleCookie()
        parsed.load(headers["Set-Cookie"])
        self.cookie = self.service.cookie + "=" + parsed[self.service.cookie].value
        page, _ = self.request("GET", "/")
        self.assertIn(b"data-desktop", page)
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            status = self.request("GET", "/desktop/status")[0]
            if status["models"]["phase"] not in ("checking", "verifying"):
                break
            time.sleep(.5)
        self.assertTrue(status["models"]["ready"], status)
        self.assertTrue(all(row["verified"] for row in status["models"]["files"]))
        self.request("POST", "/desktop/device", {"device": "cpu"})
        status = self.import_book("端到端甲书.txt", "第一章 灯火\n夜深了，远处还有灯火。\n\n第二章 清晨\n清晨到了，故事还在继续。")
        first_book = status["active"]
        self.assertNotEqual(first_book, "draft")
        self.assertTrue(Path(status["workdir"]).is_relative_to(self.run_dir))
        catalog = self.request("GET", "/api/library")[0]
        self.assertEqual(catalog["counts"], {"all": 2, "generated": 0, "ungenerated": 2})
        self.assertEqual([row["id"] for row in catalog["chapters"]], ["ch-1", "ch-2"])
        state = self.state()
        self.assertEqual(state["chapterId"], "ch-1")
        self.assertEqual("".join(line["text"] for line in state["lines"]), "夜深了，远处还有灯火。")
        second = self.activate_chapter("ch-2")
        self.assertEqual("".join(line["text"] for line in second["lines"]), "清晨到了，故事还在继续。")
        saved = copy.deepcopy(second)
        saved["roles"][0].update(voice="温和清晰的成年男声，普通话自然，语速平稳。", traits="沉稳、亲切")
        state = self.request("PUT", "/api/state", saved)[0]
        self.assertGreater(state["rev"], second["rev"])
        first = self.activate_chapter("ch-1")
        self.assertEqual(first["roles"][0]["voice"], saved["roles"][0]["voice"])
        self.assertEqual(first["roles"][0]["traits"], "沉稳、亲切")
        self.work.studio.desktop_renderer.tts.cancel = self.cancel
        self.report["checks"].append("whole TXT import, both chapters, global role persistence")
        self.request("POST", "/api/jobs", {"kind": "chapter", "rev": first["rev"]}, expected=409)
        self.assertEqual(self.state()["jobs"], [])
        role = first["voiceReview"]["roles"][0]
        self.assertEqual(role["status"], "missing")
        prep = self.request("POST", "/api/voice-review/prepare", {
            "rev": first["rev"], "chapterId": first["chapterId"], "roleIds": [role["roleId"]]}, expected=202)[0]
        deadline = time.monotonic() + 900
        while time.monotonic() < deadline:
            jobs = self.request("GET", "/api/jobs")[0]["jobs"]
            job = next(row for row in jobs if row["id"] == prep["id"])
            if job["status"] in ("failed", "done"):
                break
            time.sleep(1)
        self.assertEqual(job["status"], "done", job)
        ready = self.state()
        self.assertIsNone(ready["preview"])
        role = ready["voiceReview"]["roles"][0]
        self.assertEqual(role["status"], "ready")
        sample, _ = self.request("GET", role["sampleUrl"])
        self.assertGreater(len(sample), 1000)
        self.request("POST", "/api/voice-review/confirm", {
            "rev": ready["rev"], "roleId": role["roleId"], "sampleToken": role["sampleToken"]})
        first = self.state()
        self.assertEqual(first["voiceReview"]["pendingCount"], 0)
        self.report["checks"].append("blocked formal job, real native voice preparation, playable sample and explicit approval")
        started = time.monotonic()
        job_id = self.request("POST", "/api/jobs", {"kind": "chapter", "rev": first["rev"]}, expected=202)[0]["id"]
        self.request("POST", "/desktop/books/open", {"id": "draft"}, expected=409)
        self.request("POST", "/desktop/device", {"device": "auto"}, expected=409)
        last = None
        deadline = time.monotonic() + 900
        while time.monotonic() < deadline:
            jobs = self.request("GET", "/api/jobs")[0]["jobs"]
            job = next(row for row in jobs if row["id"] == job_id)
            current = (job["status"], job["label"])
            if current != last:
                print("Native desktop job: " + repr(current), flush=True)
                last = current
            if job["status"] in ("done", "failed"):
                break
            time.sleep(1)
        self.assertEqual(job["status"], "done", job)
        self.report.update(job=job, render_wall_seconds=round(time.monotonic() - started, 3))
        status = self.request("GET", "/desktop/status")[0]
        self.assertEqual(str(status["lastDevice"]).upper(), "CPU")
        self.assertFalse(status["busy"])
        audio, headers = self.request("GET", job["url"])
        self.assertEqual(headers["Content-Type"], "audio/mpeg")
        self.assertGreater(len(audio), 1000)
        mp3 = self.run_dir / "http-result.mp3"
        mp3.write_bytes(audio)
        on_disk = Path(status["workdir"]) / "jobs" / job_id / "audio.mp3"
        self.assertEqual(audio, on_disk.read_bytes())
        ranged, headers = self.request("GET", job["url"], headers={"Range": "bytes=64-191"}, expected=206)
        self.assertEqual(ranged, audio[64:192])
        self.assertEqual(headers["Content-Range"], f"bytes 64-191/{len(audio)}")
        self.request("GET", job["url"], headers={"Range": f"bytes={len(audio)}-"}, expected=416)
        empty, headers = self.request("HEAD", job["url"])
        self.assertEqual(empty, b"")
        self.assertEqual(int(headers["Content-Length"]), len(audio))
        self.request("GET", job["url"], expected=403, authenticated=False)
        cues = self.request("GET", "/api/jobs/" + job_id + "/cues")[0]
        self.assertEqual(cues["chapterId"], "ch-1")
        self.assertEqual(len(cues["cues"]), len(first["lines"]))
        decoded = self.run_dir / "http-result.wav"
        result = subprocess.run([str(self.ffmpeg), "-hide_banner", "-nostdin", "-v", "error", "-i", str(mp3),
            "-ac", "1", "-ar", "24000", "-c:a", "pcm_s16le", str(decoded)], capture_output=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr.decode(errors="replace"))
        with wave.open(str(decoded), "rb") as stream:
            self.assertEqual((stream.getframerate(), stream.getnchannels(), stream.getsampwidth()), (24000, 1, 2))
            duration = stream.getnframes() / stream.getframerate()
            samples = array.array("h", stream.readframes(stream.getnframes()))
        self.assertGreater(duration, .5)
        self.assertGreater(max(abs(sample) for sample in samples), 500)
        self.report.update(mp3_bytes=len(audio), mp3_sha256=hashlib.sha256(audio).hexdigest(), decoded_duration=duration)
        state = self.state()
        self.assertEqual(state["preview"]["url"], job["url"])
        self.assertFalse(state["preview"]["stale"])
        catalog = self.request("GET", "/api/library")[0]
        self.assertEqual(catalog["counts"]["generated"], 1)
        self.assertEqual(catalog["chapters"][0]["audioStatus"], "generated")
        self.report["checks"].append("real CPU design+clone, FFmpeg MP3, audio GET/HEAD/206/416, authentication and cues")
        second_status = self.import_book("端到端乙书.txt", "第一章 新故事\n这是一部独立的新作品。")
        second_book = second_status["active"]
        self.assertNotEqual(second_book, first_book)
        second_state = self.state()
        self.assertGreater(second_state["voiceReview"]["pendingCount"], 0)
        self.assertEqual(second_state["jobs"], [])
        self.assertIsNone(second_state["preview"])
        self.assertEqual("".join(row["text"] for row in second_state["lines"]), "这是一部独立的新作品。")
        self.request("GET", job["url"], expected=404)
        self.request("POST", "/desktop/books/open", {"id": first_book})
        restored = self.state()
        self.assertEqual(restored["preview"]["url"], job["url"])
        self.assertEqual(restored["roles"][0]["traits"], "沉稳、亲切")
        self.assertEqual(self.request("GET", job["url"])[0], audio)
        self.activate_chapter("ch-2")
        self.assertIsNone(self.state()["preview"])
        self.assertEqual(self.state()["voiceReview"]["pendingCount"], 0)
        self.activate_chapter("ch-1")
        self.assertEqual(self.state()["preview"]["url"], job["url"])
        # Reconstructing the Workspace proves persisted book, chapter, role and
        # playable output recovery, rather than retaining only Python objects.
        self.work.studio.close_worker()
        reopened = Workspace(self.work.home, RESOURCES)
        self.work = reopened
        self.service.workspace, self.service.studio = reopened, reopened.studio
        restored = self.state()
        self.assertEqual(restored["chapterId"], "ch-1")
        self.assertEqual(restored["voiceReview"]["pendingCount"], 0)
        self.assertEqual(restored["roles"][0]["traits"], "沉稳、亲切")
        self.assertEqual(restored["preview"]["url"], job["url"])
        self.assertEqual(len(self.request("GET", "/desktop/status")[0]["books"]), 3)
        self.assertEqual(self.request("GET", job["url"])[0], audio)
        self.report["checks"].append("second book isolation, book/chapter restore, persisted Workspace reopen")
        self.report["success"] = True


if __name__ == "__main__":
    unittest.main()
