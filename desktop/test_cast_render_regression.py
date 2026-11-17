"""Book-local casting through fake inference and real FFmpeg publication."""
import base64
import copy
import hashlib
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from desktop.batch import DesktopBatch
from desktop.cast_reference import get_reference, prepare_reference
from desktop.test_batch import ReadyModels
from desktop.voice_cast import VoiceCast, role_bindings
from desktop.workspace import Workspace, write_json
from studio import engine
from studio.desktop_render import DesktopRenderer
from studio.server import APIError
from studio.tests.approved_cast import approve_cast
from studio.tests.test_desktop_render import FakeTTS, ffmpeg


@unittest.skipUnless(ffmpeg(), "FFmpeg is unavailable")
class CastRenderRegressionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        env = patch.dict(os.environ, {"AIREAD_DESKTOP": "1", "AIREAD_FFMPEG": ffmpeg()})
        env.start()
        self.addCleanup(env.stop)
        self.work = Workspace(self.root / "home", self.root)
        self.key = "b" * 32
        data = self.work.directory(self.key)
        data.mkdir(parents=True)
        # Same synthesis identity is intentional: only the stable role IDs differ.
        profile = {"name": "演员", "voice": "温和男声", "gender": "男", "traits": "自然",
                   "speed": 1, "gain": 0, "pause": 100, "seed": 42, "color": "#aaaaaa"}
        self.roles = [dict(profile, id="actor-a"), dict(profile, id="actor-b")]
        chapters = []
        for number, speakers in enumerate(("ab", "a", "b", "a", "a"), 1):
            lines = [{"id": f"c{number}-{speaker}", "role": f"actor-{speaker}",
                      "text": f"第{number}章角色{speaker}平静地说了一句话。", "direction": "平静"}
                     for speaker in speakers]
            chapters.append({"id": f"c{number}", "name": f"第{number}章", "text": "章正文。", "lines": lines})
        write_json(data / "library-book.json", {"id": self.key, "title": "角色隔离回归",
                   "model": "qwen3", "roles": self.roles, "chapters": chapters})
        self.work.activate(self.key, "角色隔离回归")
        self.studio = self.work.studio
        self.tts, self.native = FakeTTS(), FakeTTS()
        self.model_patches = []
        self.attach_renderer()
        self.batch = DesktopBatch(self.work, ReadyModels(), model_ready=lambda model: True)
        self.cast = VoiceCast(self.work, lambda model: True)
        self.addCleanup(self.cleanup)
        self.open("c1")
        approve_cast(self.studio)

    def attach_renderer(self):
        renderer = DesktopRenderer(self.root, self.studio.data_dir, tts=self.tts, native=self.native)
        self.studio.renderer = self.studio.desktop_renderer = renderer
        models = patch.object(self.studio, "models", return_value=[
            {"id": model, "available": True} for model in ("qwen3", *engine.NATIVE_CLONE_MODELS)])
        models.start()
        self.model_patches.append(models)

    def cleanup(self):
        self.batch.stop()
        if self.batch._thread:
            self.batch._thread.join(30)
        if self.cast._thread:
            self.cast._thread.join(30)
        self.studio.queue.join()
        if not self.studio.closed:
            self.studio.close_worker()
        for model_patch in self.model_patches:
            model_patch.stop()

    def open(self, chapter):
        return self.studio.open_chapter({"chapterId": chapter, "rev": self.studio.store["state"]["rev"]})

    def wait_batch(self):
        self.wait_thread(self.batch._thread)
        self.assertFalse(self.batch.active, self.batch.status())
        status = self.batch.status()
        self.assertEqual(status["phase"], "done", status)
        return status

    def wait_thread(self, thread):
        # Windows process startup can dominate real-FFmpeg tests under build load.
        deadline = time.monotonic() + 300
        while thread.is_alive() and time.monotonic() < deadline:
            thread.join(.1)
        self.assertFalse(thread.is_alive(), "local audio worker exceeded five minutes")

    def publish(self, chapter, line=None):
        request = {"kind": "line" if line else "chapter", "rev": self.studio.store["state"]["rev"]}
        if line:
            self.open(chapter)
            request.update(rev=self.studio.store["state"]["rev"], lineId=line)
        ticket = self.studio.create_job(request, **({} if line else {"target_chapter_id": chapter}))
        self.studio.queue.join()
        job = next(j for j in self.studio.store["jobs"] if j["id"] == ticket["id"])
        self.assertEqual(job["status"], "done", job)
        output = self.studio.data_dir / "jobs" / job["id"] / "audio.mp3"
        self.assertGreater(output.stat().st_size, 1000)
        return job

    def reference(self, role):
        source = self.root / (role + ".wav")
        FakeTTS().synthesize("参考录音。", source)
        prepared = prepare_reference(self.work, {"bookId": self.key, "roleId": role,
            "audio": base64.b64encode(source.read_bytes()).decode("ascii"), "text": role + "的准确参考原文。"})
        return prepared["referenceId"]

    def adopt(self, role, model):
        reference = self.reference(role)
        self.cast.start(self.key, model, role_ids=[role], only_missing=False,
                        reference_ids={role: reference})
        self.wait_thread(self.cast._thread)
        status = self.cast.status()
        self.assertFalse(self.cast.active, status)
        self.assertEqual(status["phase"], "done", status)
        row = next(row for row in reversed(status["candidates"]) if row["roleId"] == role)
        self.cast.adopt(self.key, [row["id"]])
        return reference

    def clear_calls(self):
        self.tts.calls.clear()
        self.native.calls.clear()

    def test_same_profile_roles_keep_independent_references_and_per_line_engines(self):
        self.assertEqual(engine._identity(self.roles[0]), engine._identity(self.roles[1]))
        references = {"actor-a": self.adopt("actor-a", "indextts25"),
                      "actor-b": self.adopt("actor-b", "cosyvoice3")}
        self.assertNotEqual(references["actor-a"], references["actor-b"])
        with self.assertRaises(APIError):
            get_reference(self.studio.data_dir, "actor-a", references["actor-b"])
        self.clear_calls()
        chapter = self.publish("c1")
        bindings = chapter["snapshot"]["roleBindings"]
        self.assertEqual({r: b["model"] for r, b in bindings.items()},
                         {"actor-a": "indextts25", "actor-b": "cosyvoice3"})
        self.assertEqual(len(self.native.calls), 2)
        self.assertFalse(self.tts.calls)
        for _, arguments in self.native.calls:
            role = arguments["role"]["id"]
            wav, transcript, _ = get_reference(self.studio.data_dir, role, references[role])
            self.assertEqual(arguments["reference"], wav)
            self.assertEqual(arguments["reference_text"], transcript)
            self.assertEqual(arguments["model"], bindings[role]["model"])
        # A fresh sentence bypasses the chapter cache and still selects its role's engine.
        state = self.studio.state()
        state["lines"][1]["text"] = "另一句用于单句重录的新台词。"
        self.studio.put_state(state)
        self.clear_calls()
        self.publish("c1", "c1-b")
        self.assertEqual(len(self.native.calls), 1)
        self.assertEqual(self.native.calls[0][1]["model"], "cosyvoice3")
        self.assertEqual(self.native.calls[0][1]["reference_text"], "actor-b的准确参考原文。")

    def test_rollback_and_restart_do_not_reuse_saved_bindings_for_first_batch(self):
        self.adopt("actor-a", "indextts25")
        stale = role_bindings(self.studio.data_dir)
        self.open("c2")
        # Emulate an old saved manuscript that persisted its then-current adoption.
        self.studio.store["state"]["roleBindings"] = copy.deepcopy(stale)
        self.studio.store["library"]["chapters"]["c2"]["state"]["roleBindings"] = copy.deepcopy(stale)
        self.studio._save()
        self.cast.rollback(self.key, "actor-a")
        self.assertEqual(role_bindings(self.studio.data_dir), {})
        self.studio.close_worker()
        self.work = Workspace(self.work.home, self.root)
        self.studio = self.work.studio
        self.attach_renderer()
        self.batch = DesktopBatch(self.work, ReadyModels(), model_ready=lambda model: True)
        self.cast = VoiceCast(self.work, lambda model: True)
        approve_cast(self.studio, "c2")
        self.clear_calls()
        self.batch.start(self.key, {"startChapterId": "c2", "endChapterId": "c2"})
        status = self.wait_batch()
        self.assertEqual((status["completed"], status["skippedGenerated"]), (1, 0))
        job = next(j for j in reversed(self.studio.store["jobs"]) if j.get("chapterId") == "c2")
        self.assertFalse(job["snapshot"].get("roleBindings"))
        self.assertFalse(self.native.calls)
        self.assertTrue(self.tts.calls)
        self.assertTrue(all(arguments["model"] == "qwen3" for _, arguments in self.tts.calls))
        self.assertNotIn("roleBindings", self.studio._chapter_state("c2"))

    def test_recast_filters_range_publication_and_selected_role_binding_changes(self):
        previous = {chapter: self.publish(chapter) for chapter in ("c1", "c2", "c3", "c5")}
        self.adopt("actor-a", "indextts25")
        self.adopt("actor-b", "cosyvoice3")
        self.publish("c2")  # Already uses actor-a's current adoption.
        old_outputs = {job["id"]: hashlib.sha256((self.studio.data_dir / "jobs" / job["id"] /
                       "audio.mp3").read_bytes()).hexdigest() for job in previous.values()}
        before = len(self.studio.store["jobs"])
        self.clear_calls()
        self.batch.recast(self.key, ["actor-a"], {"startChapterId": "c1", "endChapterId": "c4"})
        status = self.wait_batch()
        self.assertEqual((status["total"], status["completed"]), (1, 1))
        jobs = self.studio.store["jobs"][before:]
        self.assertEqual([j["chapterId"] for j in jobs], ["c1"])
        self.assertEqual(set(jobs[0]["snapshot"]["roleBindings"]), {"actor-a"})
        self.assertEqual(jobs[0]["snapshot"]["lines"], previous["c1"]["snapshot"]["lines"])
        self.assertTrue(self.native.calls)
        self.assertTrue(all(arguments["model"] == "indextts25" for _, arguments in self.native.calls))
        for job_id, digest in old_outputs.items():
            self.assertEqual(hashlib.sha256((self.studio.data_dir / "jobs" / job_id /
                             "audio.mp3").read_bytes()).hexdigest(), digest)
        with self.assertRaises(APIError):
            self.batch.recast(self.key, ["actor-a"], {"startChapterId": "c1", "endChapterId": "c4"})

    def test_explicit_chapter_model_overrides_adopted_engines_and_preserves_references(self):
        reference = self.adopt("actor-a", "indextts25")
        before = copy.deepcopy(self.studio.store["state"])
        self.clear_calls()
        ticket = self.studio.create_job({"kind": "chapter", "rev": before["rev"],
                                        "generationModel": "qwen3"})
        self.studio.queue.join()
        job = next(job for job in self.studio.store["jobs"] if job["id"] == ticket["id"])
        self.assertEqual(job["status"], "done", job)
        self.assertFalse(job.get("comparison"))
        self.assertEqual(job["generationModel"], "qwen3")
        self.assertEqual(job["snapshot"]["roleBindings"]["actor-a"]["referenceId"], reference)
        self.assertTrue(self.tts.calls)
        self.assertFalse(self.native.calls)
        self.assertTrue(all(args["model"] == "qwen3" for _, args in self.tts.calls))
        self.assertEqual(self.studio.store["state"], before)
        self.assertEqual(role_bindings(self.studio.data_dir)["actor-a"]["model"], "indextts25")

    def test_recast_selected_model_changes_only_selected_role_and_reuses_others(self):
        previous = self.publish("c1")
        self.clear_calls()
        selection = {"startChapterId": "c1", "endChapterId": "c1"}
        self.batch.recast(self.key, ["actor-a"], selection, generation_model="cosyvoice3")
        self.assertEqual(self.wait_batch()["completed"], 1)
        job = self.studio.store["jobs"][-1]
        self.assertEqual(job["snapshot"]["model"], "qwen3")
        self.assertEqual(job["snapshot"]["roleBindings"]["actor-a"]["model"], "cosyvoice3")
        self.assertNotIn("actor-b", job["snapshot"]["roleBindings"])
        self.assertEqual(job["snapshot"]["lines"], previous["snapshot"]["lines"])
        self.assertFalse(self.tts.calls)
        self.assertTrue(self.native.calls)
        self.assertTrue(all(args["role"]["id"] == "actor-a" and args["model"] == "cosyvoice3"
                            for _, args in self.native.calls))
        with self.assertRaises(APIError):
            self.batch.recast(self.key, ["actor-a"], selection, generation_model="cosyvoice3")
        self.assertEqual(role_bindings(self.studio.data_dir), {})


if __name__ == "__main__":
    unittest.main()
