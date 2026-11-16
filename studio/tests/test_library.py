"""Local regression checks; all synthesis is fake, and no network leaves loopback."""
import copy
import errno
import http.client
import json
from pathlib import Path
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from studio.library import Book, segment
from studio import engine, server
from studio.tests.approved_cast import approve_cast
from studio.server import APIError, Server, Studio


def role(role_id, name):
    return {"id": role_id, "name": name, "gender": "", "voice": "", "traits": "",
            "speed": 1, "gain": 0, "pause": 200, "seed": 42, "color": "#aaa"}


class LibraryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.roles = [role("narrator", "旁白"), role("zhang", "张三"), role("li", "李四")]
        self.manifest = {"id": "test-book", "title": "测试书", "roles": self.roles, "model": "zipvoice",
            "chapters": [{"id": "c1", "name": "第一回", "text": "张三道：“走吧。”",
                          "lines": [{"id": "first", "role": "zhang", "text": "走吧。", "direction": "平静"}]},
                         {"id": "c2", "name": "第二回", "text": "李四问道：“去哪里？”\n无人回答。"}]}
        self.write_manifest()
        self.studio = Studio(self.root, self.root, start_worker=False)
        zip_root = self.root / "studio" / "zipvoice"
        (zip_root / "venv" / "bin").mkdir(parents=True)
        (zip_root / "venv" / "bin" / "python").touch()
        (zip_root / "model").mkdir()
        (zip_root / "model" / "ready").touch()

    def write_manifest(self):
        (self.root / "library-book.json").write_text(json.dumps(self.manifest, ensure_ascii=False), encoding="utf-8")

    def open(self, chapter_id):
        return self.studio.open_chapter({"chapterId": chapter_id, "rev": self.studio.state()["rev"]})

    def render(self, snapshot, kind, line_id, directory, progress):
        progress(1, len(snapshot["lines"]), "fake")
        (directory / "audio.mp3").write_bytes(b"fake audio")
        line = snapshot["lines"][0]
        (directory / "qc.json").write_text(json.dumps({"measurements": {}, "cues": [
            {"lineId": line["id"], "roleId": line["role"], "start": 0, "end": 1,
             "pauseOnly": False, "speechDuration": .8, "text": "private source"},
            {"lineId": line["id"], "roleId": line["role"], "start": 1, "end": 2,
             "pauseOnly": False, "speechDuration": .7}]}), encoding="utf-8")
        return {"duration": 2, "peaks": [.2, .4], "integratedLufs": -18.1,
                "truePeakDbtp": -2.1, "loudnessTargetLufs": -18,
                "cueCount": 2, "cacheHits": 1, "manualGainPreserved": True}

    def test_lazy_persistence_global_cast_and_original_demo(self):
        demo = self.studio.state()
        self.assertIsNone(demo["chapterId"])
        self.assertFalse(any(row["prepared"] for row in self.studio.library()["chapters"]))
        first = self.open("c1")
        self.assertEqual(first["model"], "zipvoice")
        self.assertEqual(first["lines"][0]["direction"], "平静")
        first["lines"][0]["text"] = "修改后。"
        first["roles"][1]["voice"] = "温润男声"
        self.studio.put_state(first)
        self.open("c2")
        self.assertEqual(self.studio.state()["roles"][1]["voice"], "温润男声")
        restored = self.open("c1")
        self.assertEqual(restored["lines"][0]["text"], "修改后。")
        self.assertEqual(self.studio.store["library"]["previousState"]["lines"], demo["lines"])
        restarted = Studio(self.root, self.root, start_worker=False)
        self.assertEqual(restarted.state()["lines"], restored["lines"])
        self.assertEqual(restarted.state()["rev"], restored["rev"])

    def test_qwen_model_availability_and_persistence(self):
        self.assertFalse(next(item for item in self.studio.models() if item["id"] == "qwen3")["available"])
        for name in ("build/qwen-tts", "models/qwen-talker-1.7b-base-Q4_K_M.gguf", "models/qwen-tokenizer-12hz-Q8_0.gguf"):
            path = self.root / "studio/qwen-cpu" / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("test")
        self.assertTrue(next(item for item in self.studio.models() if item["id"] == "qwen3")["available"])
        (self.root / "studio/zipvoice/model/ready").unlink()
        self.assertFalse(next(item for item in self.studio.models() if item["id"] == "zipvoice")["available"])
        self.assertTrue(next(item for item in self.studio.models() if item["id"] == "qwen3")["available"])
        first = self.open("c1")
        first["model"] = "qwen3"
        self.studio.put_state(first)
        restarted = Studio(self.root, self.root, start_worker=False)
        self.assertEqual(restarted.state()["model"], "qwen3")

    def test_job_completing_after_switch_restores_current_preview(self):
        first = self.open("c1")
        approve_cast(self.studio)
        ticket = self.studio.create_job({"kind": "chapter", "rev": first["rev"]})
        self.open("c2")
        self.studio.renderer = self.render
        self.studio._render(ticket["id"])
        self.assertIsNone(self.studio.state()["preview"])
        returned = self.open("c1")
        self.assertEqual(returned["preview"]["rev"], returned["rev"])
        self.assertIn(ticket["id"], returned["preview"]["url"])
        self.assertEqual(self.studio.jobs()["jobs"][0]["chapterId"], "c1")
        restarted = Studio(self.root, self.root, start_worker=False)
        self.assertEqual(restarted.state()["preview"], returned["preview"])

    def test_changed_chapter_exposes_old_job_as_historical_preview(self):
        first = self.open("c1")
        approve_cast(self.studio)
        ticket = self.studio.create_job({"kind": "chapter", "rev": first["rev"]})
        first["lines"][0]["text"] = "新台词"
        self.studio.put_state(first)
        self.open("c2")
        self.studio.renderer = self.render
        self.studio._render(ticket["id"])
        self.assertIsNone(self.studio.store["library"]["chapters"]["c1"]["preview"])
        preview = self.open("c1")["preview"]
        self.assertEqual(preview["jobId"], ticket["id"])
        self.assertTrue(preview["stale"])
        self.assertNotEqual(preview["rev"], self.studio.state()["rev"])
        self.assertEqual(self.studio.jobs()["jobs"][0]["status"], "done")

    def test_render_in_flight_during_switch_keeps_immutable_source(self):
        first = self.open("c1")
        approve_cast(self.studio)
        ticket = self.studio.create_job({"kind": "chapter", "rev": first["rev"]})
        started, release = threading.Event(), threading.Event()
        observed = []

        def blocked_render(snapshot, kind, line_id, directory, progress):
            observed.append(copy.deepcopy(snapshot))
            started.set()
            if not release.wait(5):
                raise RuntimeError("Test render timed out")
            return self.render(snapshot, kind, line_id, directory, progress)

        self.studio.renderer = blocked_render
        worker = threading.Thread(target=self.studio._render, args=(ticket["id"],), daemon=True)
        worker.start()
        try:
            self.assertTrue(started.wait(5))
            second = self.open("c2")
            second["lines"][0]["text"] = "第二章的编辑"
            self.studio.put_state(second)
        finally:
            release.set()
            worker.join(5)
        self.assertFalse(worker.is_alive())
        self.assertEqual(observed[0]["lines"], first["lines"])
        self.assertEqual(self.studio.state()["lines"][0]["text"], "第二章的编辑")
        self.assertIsNone(self.studio.state()["preview"])
        self.assertIsNotNone(self.open("c1")["preview"])

    def test_render_waits_for_offline_recording_without_blocking_editor(self):
        started = threading.Event()
        blocking_lock = threading.Event()
        release_recording = threading.Event()
        lock_calls = []

        class Fcntl:
            LOCK_EX, LOCK_NB, LOCK_UN = 1, 2, 4

            @staticmethod
            def flock(_fd, operation):
                lock_calls.append(operation)
                if operation == Fcntl.LOCK_EX | Fcntl.LOCK_NB:
                    raise BlockingIOError(errno.EAGAIN, "recording holds the resource")
                if operation == Fcntl.LOCK_EX:
                    blocking_lock.set()
                    if not release_recording.wait(5):
                        raise TimeoutError("test recording lock was not released")

        first = self.open("c1")
        approve_cast(self.studio)
        ticket = self.studio.create_job({"kind": "chapter", "rev": first["rev"]})

        def renderer(snapshot, kind, line_id, directory, progress):
            started.set()
            (directory / "audio.mp3").write_bytes(b"fake audio")
            progress(1, 1, "合成中")
            return {"duration": 1}

        self.studio.renderer = renderer
        worker = threading.Thread(target=self.studio._render, args=(ticket["id"],), daemon=True)
        with patch.object(server, "_WINDOWS", False), patch.dict(sys.modules, {"fcntl": Fcntl}):
            worker.start()
            try:
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    job = self.studio.jobs()["jobs"][0]
                    if job["label"] == "等待章节录制释放CPU":
                        break
                    if job["status"] == "failed":
                        self.fail("render failed before waiting: %s" % job)
                    time.sleep(0.005)
                else:
                    self.fail("render did not publish its recording-wait state")
                self.assertTrue(blocking_lock.wait(1), "first lock attempt must be non-blocking")
                self.assertEqual(lock_calls[:2], [Fcntl.LOCK_EX | Fcntl.LOCK_NB, Fcntl.LOCK_EX])
                self.assertFalse(started.is_set(), "renderer must wait until the resource lock is released")

                # Read, switch, edit and persist another chapter while the
                # render worker is blocked in flock.
                second = self.open("c2")
                second["lines"][0]["text"] = "等待期间仍可保存。"
                saved = self.studio.put_state(second)
                current = self.studio.state()
                self.assertEqual(current["lines"][0]["text"], "等待期间仍可保存。")
                self.assertEqual(self.studio.jobs()["jobs"][0]["label"], "等待章节录制释放CPU")
                approve_cast(self.studio)
                queued = self.studio.create_job({"kind": "chapter", "rev": saved["rev"]})
                self.assertEqual(next(job for job in self.studio.jobs()["jobs"]
                                      if job["id"] == queued["id"])["status"], "queued")
            finally:
                release_recording.set()
                worker.join(5)
        self.assertFalse(worker.is_alive(), "render should continue after the recording releases the lock")
        self.assertTrue(started.is_set())
        jobs = {job["id"]: job for job in self.studio.jobs()["jobs"]}
        self.assertEqual(jobs[ticket["id"]]["status"], "done")
        self.assertEqual(jobs[queued["id"]]["status"], "queued")
        self.assertEqual(self.studio.state()["lines"][0]["text"], "等待期间仍可保存。")

    def test_simultaneous_open_uses_one_revision_winner(self):
        revision = self.studio.state()["rev"]
        barrier = threading.Barrier(2)
        outcomes = []

        def attempt(chapter_id):
            barrier.wait(timeout=5)
            try:
                self.studio.open_chapter({"chapterId": chapter_id, "rev": revision})
                outcomes.append(200)
            except APIError as error:
                outcomes.append(error.status)

        workers = [threading.Thread(target=attempt, args=(chapter_id,), daemon=True) for chapter_id in ("c1", "c2")]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(5)
            self.assertFalse(worker.is_alive())
        self.assertEqual(sorted(outcomes), [200, 409])
        self.assertEqual(self.studio.state()["rev"], revision + 1)

    def test_stale_revision_and_cross_chapter_save_are_rejected(self):
        first = self.open("c1")
        self.open("c2")
        with self.assertRaises(APIError) as caught:
            self.studio.put_state(first)
        self.assertEqual(caught.exception.status, 409)
        current = self.studio.state()
        current["chapterId"] = "c1"
        with self.assertRaises(APIError) as caught:
            self.studio.put_state(current)
        self.assertEqual(caught.exception.status, 409)
        with self.assertRaises(APIError):
            self.studio.open_chapter({"chapterId": "c1", "rev": first["rev"]})

    def test_save_failure_rolls_back_without_replacing_job_references(self):
        first = self.open("c1")
        approve_cast(self.studio)
        self.studio.create_job({"kind": "chapter", "rev": first["rev"]})
        job = self.studio.store["jobs"][0]
        before = copy.deepcopy(self.studio.store)
        with patch.object(self.studio, "_save", side_effect=OSError("full")):
            with self.assertRaises(OSError):
                self.open("c2")
        self.assertEqual(self.studio.store, before)
        self.assertIs(self.studio.store["jobs"][0], job)
        first["lines"][0]["text"] = "未落盘"
        with patch.object(self.studio, "_save", side_effect=OSError("full")):
            with self.assertRaises(OSError):
                self.studio.put_state(first)
        self.assertEqual(self.studio.store, before)
        self.assertIs(self.studio.store["jobs"][0], job)

    def test_failed_stale_render_publication_preserves_previous_preview(self):
        first = self.open("c1")
        self.studio.renderer = self.render
        approve_cast(self.studio)
        original = self.studio.create_job({"kind": "chapter", "rev": first["rev"]})
        self.studio._render(original["id"])
        previous_preview = copy.deepcopy(self.studio.state()["preview"])
        previous_saved = copy.deepcopy(self.studio.store["library"]["chapters"]["c1"]["preview"])
        stale = self.studio.create_job({"kind": "chapter", "rev": first["rev"]})
        first["lines"][0]["text"] = "已改稿"
        self.studio.put_state(first)
        save = self.studio._save
        calls = []

        def fail_publication_once():
            calls.append(None)
            if len(calls) == 3:
                raise OSError("full")
            save()

        with patch.object(self.studio, "_save", side_effect=fail_publication_once):
            self.studio._render(stale["id"])
        current_preview = self.studio.state()["preview"]
        self.assertEqual(current_preview["url"], previous_preview["url"])
        self.assertTrue(current_preview["stale"])
        self.assertEqual(self.studio.store["library"]["chapters"]["c1"]["preview"], previous_saved)

    def test_cast_used_in_other_chapter_cannot_be_removed(self):
        self.open("c1")
        current = self.open("c2")
        current["roles"] = [item for item in current["roles"] if item["id"] != "zhang"]
        with self.assertRaises(APIError):
            self.studio.put_state(current)

    def test_large_chapter_and_single_line_limits(self):
        current = self.open("c1")
        current["lines"] = [{"id": "line%d" % i, "text": "测试。", "role": "narrator", "direction": ""}
                            for i in range(275)]
        current = self.studio.put_state(current)
        approve_cast(self.studio)
        ticket = self.studio.create_job({"kind": "chapter", "rev": current["rev"]})
        self.assertEqual(self.studio.jobs()["jobs"][0]["total"], 275)
        current["lines"][0]["text"] = "字" * 2401
        current = self.studio.put_state(current)
        with self.assertRaises(APIError) as caught:
            self.studio.create_job({"kind": "line", "lineId": "line0", "rev": current["rev"]})
        self.assertEqual(caught.exception.status, 422)

    def test_dialogue_attribution_and_text_preservation(self):
        body = "张三对李四说道：“别急。”\n“好。”李四答道。\n张三曰：「可矣。」\n“是谁？”\n张三丰说道：“未知角色。”"
        lines, unassigned = segment(body, self.roles, "chapter-a")
        self.assertEqual([line["role"] for line in lines if line["text"].startswith(("“", "「"))],
                         ["zhang", "li", "zhang", "narrator", "narrator"])
        self.assertEqual("".join(line["text"] for line in lines), body.replace("\n", ""))
        self.assertEqual(unassigned, 2)
        other, _ = segment(body, self.roles, "chapter-b")
        self.assertNotEqual(lines[0]["id"], other[0]["id"])
        long, _ = segment("长" * 2500, self.roles, "long")
        self.assertEqual(sum(len(line["text"]) for line in long), 2500)
        self.assertLessEqual(max(len(line["text"]) for line in long), 1000)
        multiple, _ = segment("张三说道：“到了。快来！”", self.roles, "more")
        self.assertEqual([(line["role"], line["text"]) for line in multiple],
                         [("narrator", "张三说道："), ("zhang", "“到了。"), ("zhang", "快来！”")])

    def test_duplicate_and_unsafe_chapter_ids_rejected(self):
        for bad_id in ("../escape", "c1"):
            self.manifest["chapters"][1]["id"] = bad_id
            self.write_manifest()
            with self.assertRaises(ValueError):
                Book(self.root / "library-book.json")

    def test_cue_mapping_multiple_chunks_and_measured_metrics(self):
        current = self.open("c1")
        approve_cast(self.studio)
        ticket = self.studio.create_job({"kind": "chapter", "rev": current["rev"]})
        with self.assertRaises(APIError) as caught:
            self.studio.cues(ticket["id"])
        self.assertEqual(caught.exception.status, 404)
        self.studio.renderer = self.render
        self.studio._render(ticket["id"])
        result = self.studio.cues(ticket["id"])
        self.assertEqual([cue["lineId"] for cue in result["cues"]], ["first", "first"])
        self.assertEqual(result["cues"][-1]["end"], 2)
        self.assertNotIn("text", result["cues"][0])
        job = self.studio.jobs()["jobs"][0]
        self.assertEqual(job["integratedLufs"], -18.1)
        self.assertEqual(job["truePeakDbtp"], -2.1)
        self.assertEqual(job["cueCount"], 2)
        self.assertTrue(job["manualGainPreserved"])
        source = self.root / "jobs" / ticket["id"] / "qc.json"
        invalid = json.loads(source.read_text(encoding="utf-8"))
        invalid["cues"][0]["end"] = 100
        source.write_text(json.dumps(invalid), encoding="utf-8")
        with self.assertRaises(APIError) as caught:
            self.studio.cues(ticket["id"])
        self.assertEqual(caught.exception.status, 422)

    def test_registered_voice_auditions_follow_profile_and_authorized_media(self):
        current = self.open("c1")
        (self.root / "qwen-cast.json").write_text(json.dumps({"version": 1, "roles": {
            "zhang": {"name": "张三", "sample": "这是参考句。"}}}), encoding="utf-8")
        legacy = self.root / "voice-samples"
        legacy.mkdir()
        (legacy / "zhang.mp3").write_bytes(b"stale voice")
        character = next(role for role in current["roles"] if role["id"] == "zhang")
        identity = engine._identity(character)[0]
        sample = self.root / "voice-anchors" / identity / "sample.mp3"
        sample.parent.mkdir(parents=True)
        sample.write_bytes(b"current profile voice")
        original_url = "/audio/voices/zhang/" + identity + ".mp3"
        self.assertEqual(self.studio.state()["roleSamples"], {"zhang": original_url})
        server = Server(("127.0.0.1", 0), self.studio)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
        self.addCleanup(connection.close)
        connection.request("GET", original_url, headers={"Range": "bytes=0-6"})
        response = connection.getresponse()
        self.assertEqual(response.status, 206)
        self.assertEqual(response.read(), b"current")
        character["voice"] = "修改后的新声线"
        self.studio.put_state(current)
        self.assertNotIn("zhang", self.studio.state()["roleSamples"])
        for url in (original_url, "/audio/voices/zhang.mp3"):
            connection.request("GET", url)
            response = connection.getresponse()
            self.assertEqual(response.status, 404)
            response.read()
        new_identity = engine._identity(character)[0]
        new_sample = self.root / "voice-anchors" / new_identity / "sample.mp3"
        new_sample.parent.mkdir(parents=True)
        new_sample.write_bytes(b"new profile voice")
        new_url = self.studio.state()["roleSamples"]["zhang"]
        self.assertEqual(new_url, "/audio/voices/zhang/" + new_identity + ".mp3")
        connection.request("GET", new_url)
        response = connection.getresponse()
        self.assertEqual(response.status, 200)
        self.assertEqual(response.read(), b"new profile voice")

    def test_unregistered_qwen_audition_is_bound_to_current_profile(self):
        current = self.open("c1")
        legacy = self.root / "voice-samples"
        legacy.mkdir()
        (legacy / "zhang.mp3").write_bytes(b"legacy voice")
        self.assertIn("zhang", self.studio.state()["roleSamples"])
        current["model"] = "qwen3"
        current = self.studio.put_state(current)
        self.assertNotIn("zhang", current["roleSamples"])
        character = next(role for role in current["roles"] if role["id"] == "zhang")
        identity = engine._identity(character)[0]
        sample = self.root / "voice-anchors" / identity / "sample.mp3"
        sample.parent.mkdir(parents=True)
        sample.write_bytes(b"current Qwen voice")
        self.assertEqual(self.studio.state()["roleSamples"]["zhang"],
                         "/audio/voices/zhang/" + identity + ".mp3")
        character["voice"] = "新的青年男声"
        self.assertNotIn("zhang", self.studio.put_state(current)["roleSamples"])

    def test_http_routes_and_allowlisted_voice_samples(self):
        samples = self.root / "voice-samples"
        samples.mkdir()
        (samples / "zhang.mp3").write_bytes(b"voice")
        (samples / "unknown.mp3").write_bytes(b"private")
        server = Server(("127.0.0.1", 0), self.studio)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
        self.addCleanup(connection.close)
        connection.request("GET", "/api/library")
        response = connection.getresponse()
        self.assertEqual(response.status, 200)
        self.assertEqual(len(json.loads(response.read())["chapters"]), 2)
        connection.request("POST", "/api/library/open", json.dumps({"chapterId": "c1", "rev": self.studio.state()["rev"]}),
                           {"Content-Type": "application/json"})
        response = connection.getresponse()
        self.assertEqual(response.status, 200)
        opened = json.loads(response.read())
        self.assertEqual(opened["chapterId"], "c1")
        self.assertEqual(opened["roleSamples"], {"zhang": "/audio/voices/zhang.mp3"})
        approve_cast(self.studio)
        ticket = self.studio.create_job({"kind": "chapter", "rev": opened["rev"]})
        self.studio.renderer = self.render
        self.studio._render(ticket["id"])
        connection.request("GET", "/api/jobs/" + ticket["id"] + "/cues")
        response = connection.getresponse()
        self.assertEqual(response.status, 200)
        self.assertEqual(len(json.loads(response.read())["cues"]), 2)
        for name, status in (("zhang", 200), ("unknown", 404), ("..%2Fstudio", 404)):
            connection.request("GET", "/audio/voices/" + name + ".mp3")
            response = connection.getresponse()
            self.assertEqual(response.status, status)
            response.read()

    def test_mobile_reads_preserve_active_editor_and_lazy_chapters(self):
        active = self.open("c1")
        active["lines"][0]["text"] = "已保存的修改。"
        self.studio.put_state(active)
        before = copy.deepcopy(self.studio.store)
        persisted = self.studio.store_path.read_bytes()
        catalog = self.studio.chapter_catalog({"limit": "1", "offset": "1"})
        self.assertEqual(catalog["chapters"][0]["id"], "c2")
        self.assertEqual(catalog["chapters"][0]["number"], 2)
        self.assertEqual(catalog["total"], 2)
        self.assertFalse(catalog["hasMore"])
        detail = self.studio.chapter_detail("c2", {})
        repeated = self.studio.chapter_detail("c2", {})
        self.assertEqual(detail, repeated)
        self.assertFalse(detail["chapter"]["prepared"])
        self.assertEqual(self.studio.store, before)
        self.assertEqual(self.studio.store_path.read_bytes(), persisted)
        opened = self.open("c2")
        self.assertEqual([line["id"] for line in detail["lines"]], [line["id"] for line in opened["lines"]])

    def test_mobile_speaker_filter_preserves_original_line_numbers(self):
        current = self.open("c1")
        current["lines"] = [
            {"id": "a", "role": "narrator", "text": "张三走来。", "direction": ""},
            {"id": "b", "role": "zhang", "text": "等一等。", "direction": "低声"},
            {"id": "c", "role": "li", "text": "怎么了？", "direction": ""},
            {"id": "d", "role": "zhang", "text": "等我回来。", "direction": ""}]
        self.studio.put_state(current)
        self.open("c2")
        detail = self.studio.chapter_detail("c1", {"roleId": "zhang", "q": "等", "limit": "1", "offset": "1"})
        self.assertEqual(detail["total"], 2)
        self.assertEqual(detail["lines"][0]["number"], 4)
        self.assertEqual(detail["lines"][0]["id"], "d")
        self.assertEqual(next(role for role in detail["roles"] if role["id"] == "zhang")["lineCount"], 2)
        self.assertEqual(self.studio.chapter_detail("c1", {"roleId": "zhang", "q": "无匹配"})["lines"], [])
        with self.assertRaises(APIError) as caught:
            self.studio.chapter_detail("c1", {"roleId": "unknown"})
        self.assertEqual(caught.exception.status, 400)

    def test_generated_filter_uses_available_chapter_audio_across_failed_retries(self):
        current = self.open("c1")
        self.studio.renderer = self.render
        approve_cast(self.studio)
        line = self.studio.create_job({"kind": "line", "lineId": "first", "rev": current["rev"]})
        self.studio._render(line["id"])
        self.assertEqual(self.studio.library()["counts"], {"all": 2, "generated": 0, "ungenerated": 2})
        chapter = self.studio.create_job({"kind": "chapter", "rev": current["rev"]})
        self.studio._render(chapter["id"])
        retry = self.studio.create_job({"kind": "chapter", "rev": current["rev"]})
        self.studio.store["jobs"][-1].update(status="failed", error="test failure")
        catalog = self.studio.chapter_catalog({"audioStatus": "generated"})
        self.assertEqual(catalog["total"], 1)
        published = catalog["chapters"][0]
        self.assertEqual(published["status"], "failed")
        self.assertEqual(published["preview"]["jobId"], chapter["id"])
        self.assertFalse(published["preview"]["stale"])
        self.assertEqual(self.studio.chapter_catalog({"audioStatus": "ungenerated"})["chapters"][0]["id"], "c2")
        (self.root / "jobs" / chapter["id"] / "audio.mp3").unlink()
        self.assertEqual(self.studio.chapter_catalog({"audioStatus": "generated"})["chapters"], [])
        self.assertEqual(self.studio.library()["counts"]["generated"], 0)

    def test_historical_chapter_audio_marks_changed_content_and_legacy_hash(self):
        current = self.open("c1")
        self.studio.renderer = self.render
        approve_cast(self.studio)
        ticket = self.studio.create_job({"kind": "chapter", "rev": current["rev"]})
        self.studio._render(ticket["id"])
        current["lines"][0]["text"] = "修改后的台词。"
        self.studio.put_state(current)
        row = self.studio.chapter_detail("c1", {})["chapter"]
        self.assertEqual(row["audioStatus"], "generated")
        self.assertTrue(row["preview"]["stale"])
        job = self.studio.store["jobs"][-1]
        job.pop("contentHash")
        self.assertTrue(self.studio.library()["chapters"][0]["preview"]["stale"])
        job.pop("snapshot")
        self.assertIsNone(self.studio.library()["chapters"][0]["preview"]["stale"])

    def test_mobile_pagination_validation_and_unconfigured_library(self):
        for query in ({"limit": "0"}, {"limit": "201"}, {"offset": "-1"},
                      {"offset": "1.0"}, {"audioStatus": "done"}):
            with self.assertRaises(APIError) as caught:
                self.studio.chapter_catalog(query)
            self.assertEqual(caught.exception.status, 400)
        with self.assertRaises(APIError):
            self.studio.chapter_detail("unknown", {})
        self.assertEqual(self.studio.chapter_catalog({"offset": "100"})["chapters"], [])
        self.studio.book = None
        catalog = self.studio.chapter_catalog({})
        self.assertEqual(catalog["total"], 0)
        self.assertIsNone(catalog["libraryId"])
        self.assertEqual(catalog["counts"]["all"], 0)

    def test_all_chapter_views_choose_same_available_audio_and_cues(self):
        current = self.open("c1")
        self.studio.renderer = self.render
        approve_cast(self.studio)
        first = self.studio.create_job({"kind": "chapter", "rev": current["rev"]})
        self.studio._render(first["id"])
        second = self.studio.create_job({"kind": "chapter", "rev": current["rev"]})
        self.studio._render(second["id"])
        (self.root / "jobs" / second["id"] / "audio.mp3").unlink()
        with self.assertRaises(APIError) as caught:
            self.studio.cues(second["id"])
        self.assertEqual(caught.exception.status, 404)
        self.assertIn(second["id"], self.studio.store["preview"]["url"])
        for preview in (self.studio.state()["preview"], self.studio.library()["chapters"][0]["preview"],
                        self.studio.chapter_detail("c1", {})["chapter"]["preview"], self.open("c1")["preview"]):
            self.assertEqual(preview["jobId"], first["id"])
            self.assertFalse(preview["stale"])
            self.assertEqual(self.studio.cues(preview["jobId"])["url"], preview["url"])
        self.open("c2")
        restored = self.open("c1")
        self.assertEqual(restored["preview"]["jobId"], first["id"])
        self.assertEqual(restored["preview"]["rev"], restored["rev"])
        (self.root / "jobs" / first["id"] / "audio.mp3").write_bytes(b"")
        self.assertIsNone(self.studio.state()["preview"])
        self.assertIsNone(self.open("c1")["preview"])
        self.assertEqual(self.studio.library()["chapters"][0]["audioStatus"], "ungenerated")

    def test_legacy_snapshot_detects_shared_cast_changes_across_chapters(self):
        current = self.open("c1")
        self.studio.renderer = self.render
        approve_cast(self.studio)
        ticket = self.studio.create_job({"kind": "chapter", "rev": current["rev"]})
        self.studio._render(ticket["id"])
        self.studio.store["jobs"][-1].pop("contentHash")
        self.assertFalse(self.studio.state()["preview"]["stale"])
        other = self.open("c2")
        other["roles"][1]["voice"] = "全新的声音"
        self.studio.put_state(other)
        self.assertTrue(self.studio.chapter_detail("c1", {})["chapter"]["preview"]["stale"])
        restored = self.open("c1")
        self.assertTrue(restored["preview"]["stale"])
        self.assertNotEqual(restored["preview"]["rev"], restored["rev"])
        self.studio.store["jobs"][-1].pop("snapshot")
        self.assertIsNone(self.studio.state()["preview"]["stale"])
        with self.assertRaises(APIError) as caught:
            self.studio.cues(ticket["id"])
        self.assertEqual(caught.exception.status, 404)

    def test_paged_catalog_and_detail_only_fingerprint_returned_chapters(self):
        current = self.open("c1")
        self.studio.renderer = self.render
        approve_cast(self.studio)
        ticket = self.studio.create_job({"kind": "chapter", "rev": current["rev"]})
        self.studio._render(ticket["id"])
        original = self.studio.store["jobs"][-1]
        for index in range(3, 25):
            chapter_id = "c%d" % index
            self.studio.book.chapters[chapter_id] = copy.deepcopy(self.studio.book.chapters["c1"])
            self.studio.book.chapters[chapter_id]["id"] = chapter_id
            job = dict(original, chapterId=chapter_id)
            self.studio.store["jobs"].append(job)
        with patch.object(self.studio, "_read_chapter", wraps=self.studio._read_chapter) as read_chapter:
            with patch.object(server, "fingerprint", wraps=server.fingerprint) as content_fingerprint:
                page = self.studio.chapter_catalog({"limit": "1", "offset": "2"})
                self.assertEqual(page["chapters"][0]["id"], "c3")
                self.assertEqual(read_chapter.call_count, 1)
                self.assertEqual(read_chapter.call_args.args, ("c3",))
                self.assertEqual(content_fingerprint.call_count, 1)
        with patch.object(self.studio, "library", side_effect=AssertionError("full library must not be read")):
            with patch.object(self.studio, "_read_chapter", wraps=self.studio._read_chapter) as read_chapter:
                self.studio.chapter_detail("c1", {"limit": "1"})
                self.assertEqual(read_chapter.call_count, 1)
                self.assertEqual(read_chapter.call_args.args, ("c1",))
        with patch.object(self.studio, "_read_chapter", side_effect=AssertionError("summary must not load manuscripts")):
            summary = self.studio.library(summary=True)
            self.assertEqual(summary["counts"], {"all": 24, "generated": 23, "ungenerated": 1})
            self.assertEqual([row["id"] for row in summary["chapters"] if row["audioStatus"] == "ungenerated"], ["c2"])

    def test_numeric_chapter_search_prioritizes_book_chapter_number(self):
        self.studio.book.chapters = {
            "ls-preface": {"id": "ls-preface", "name": "前言", "text": "序。"},
            "ls-0001": {"id": "ls-0001", "name": "第一章", "text": "一。"},
            "ls-0002": {"id": "ls-0002", "name": "第二章", "text": "二。"},
            "ls-0208": {"id": "ls-0208", "name": "第208章 正文", "text": "正文。"},
            "ls-1208": {"id": "ls-1208", "name": "第1208章", "text": "正文。"}}
        page = self.studio.chapter_catalog({"q": "208"})
        self.assertEqual([row["id"] for row in page["chapters"]], ["ls-0208"])
        self.assertEqual(page["chapters"][0]["number"], 4)
        self.assertEqual(page["chapters"][0]["chapterNumber"], 208)
        self.assertEqual(self.studio.chapter_catalog({"q": "1"})["chapters"][0]["id"], "ls-0001")
        self.assertEqual(self.studio.chapter_catalog({"q": "3"})["chapters"][0]["id"], "ls-0002")
        self.assertEqual(self.studio.chapter_catalog({"q": "正文"})["chapters"][0]["id"], "ls-0208")

    def test_imported_range_uses_printed_numbers_even_with_a_preface(self):
        titles = ["前言", "第五十章", "第８０章 归途", "Chapter 390", "第二卷 第两百零八章"]
        self.studio.book.chapters = {
            f"ch-{index}": {"id": f"ch-{index}", "name": title, "text": "正文。"}
            for index, title in enumerate(titles, 1)
        }
        self.studio.book.chapters["ch-1"]["text"] = "……"
        rows = self.studio.library(summary=True)["chapters"]
        self.assertEqual([row["chapterNumber"] for row in rows], [None, 50, 80, 390, 208])
        self.assertEqual([row["hasSpeech"] for row in rows], [False, True, True, True, True])
        self.assertEqual(self.studio.chapter_catalog({"q": "50"})["chapters"][0]["id"], "ch-2")

    def test_mobile_http_routes_queries_and_head(self):
        server = Server(("127.0.0.1", 0), self.studio)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
        self.addCleanup(connection.close)
        for path, status in (("/api/v1/library/chapters?limit=1", 200),
                             ("/api/v1/library/chapters/c2?roleId=li&limit=1", 200),
                             ("/api/v1/library/chapters?limit=1&limit=2", 400),
                             ("/api/v1/library/chapters?unexpected=x", 400),
                             ("/api/v1/library/chapters/c1?roleId=unknown", 400),
                             ("/api/v1/library/chapters/missing", 404),
                             ("/api/v1/library/chapters/..%2Fstudio", 404)):
            connection.request("GET", path)
            response = connection.getresponse()
            self.assertEqual(response.status, status, path)
            json.loads(response.read())
        connection.request("HEAD", "/api/v1/library/chapters/c1")
        response = connection.getresponse()
        self.assertEqual(response.status, 200)
        self.assertEqual(response.read(), b"")
        connection.request("POST", "/api/v1/library/chapters", "{}", {"Content-Type": "application/json"})
        response = connection.getresponse()
        self.assertEqual(response.status, 405)
        response.read()


if __name__ == "__main__":
    unittest.main()
