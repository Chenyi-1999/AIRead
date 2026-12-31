"""Bounded batch scheduling with real Studio persistence/publication, fake audio."""
import copy
import http.client
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from desktop.batch import DesktopBatch
from desktop.workspace import Workspace
from desktop.launcher import DesktopServer, RESOURCES
from studio.server import APIError, Studio
from studio.tests.approved_cast import approve_cast


class ReadyModels:
    ready = True

    def status(self):
        return {"ready": self.ready}


class BatchTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.env = patch.dict("os.environ", {"AIREAD_DESKTOP": "1"})
        self.env.start()
        self.work = Workspace(self.root / "home", self.root)
        self.key = "a" * 32
        dest = self.work.directory(self.key)
        dest.mkdir(parents=True)
        self.role = {"id": "narrator", "name": "旁白", "gender": "男", "voice": "温和男声",
                     "traits": "自然", "speed": 1, "gain": 0, "pause": 200, "seed": 42, "color": "#aaa"}
        manifest = {"id": self.key, "title": "连续生成测试", "roles": [self.role], "model": "qwen3",
            "chapters": [{"id": "empty", "name": "序", "text": "……", "lines": [
                             {"id": "pause", "role": "narrator", "text": "……", "direction": ""}]},
                         {"id": "c1", "name": "第一章", "text": "已经生成的第一章。"},
                         {"id": "c2", "name": "第二章", "text": "第二章，尚未生成。"},
                         {"id": "c3", "name": "第三章", "text": "第三章，故事继续。"}]}
        (dest / "library-book.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
        self.work.activate(self.key, manifest["title"])
        self.studio = self.work.studio
        self.model_patch = patch.object(self.studio, "models", return_value=[{"id": "qwen3", "available": True}])
        self.model_patch.start()
        self.calls = []
        self.entered, self.release = threading.Event(), threading.Event()
        self.block_chapter = None
        self.fail_chapter = None
        self.studio.renderer = self.render
        self.open("c3")
        approve_cast(self.studio)
        self.models = ReadyModels()
        self.batch = DesktopBatch(self.work, self.models)
        self.addCleanup(self.cleanup)

    def cleanup(self):
        self.release.set()
        self.batch.stop()
        if self.batch._thread:
            self.batch._thread.join(5)
        self.studio.queue.join()
        if not self.studio.closed:
            self.studio.close_worker()
        self.model_patch.stop()
        self.env.stop()
        self.temp.cleanup()

    def open(self, chapter_id):
        return self.studio.open_chapter({"chapterId": chapter_id, "rev": self.studio.store["state"]["rev"]})

    def render(self, snapshot, kind, line_id, directory, progress):
        self.calls.append(copy.deepcopy(snapshot))
        self.assertEqual(kind, "chapter")
        self.assertLessEqual(sum(job["status"] in ("queued", "running") for job in self.studio.store["jobs"]), 1)
        if snapshot["chapter"] == self.block_chapter:
            self.entered.set()
            if not self.release.wait(5):
                raise RuntimeError("test renderer wait expired")
        if snapshot["chapter"] == self.fail_chapter:
            raise RuntimeError("原生模型测试故障")
        (directory / "audio.mp3").write_bytes(b"verified test publication")
        progress(len(snapshot["lines"]), len(snapshot["lines"]), "测试完成")
        return {"duration": 1}

    def wait_batch(self, timeout=5):
        self.batch._thread.join(timeout)
        self.assertFalse(self.batch._thread.is_alive(), self.batch.status())
        return self.batch.status()

    def publish(self, chapter_id):
        ticket = self.studio.create_job({"kind": "chapter", "rev": self.studio.store["state"]["rev"]},
                                        target_chapter_id=chapter_id)
        self.studio.queue.join()
        job = next(job for job in self.studio.store["jobs"] if job["id"] == ticket["id"])
        self.assertEqual(job["status"], "done", job)
        return job

    def test_export_failure_does_not_lose_chapter_and_can_be_retried_without_inference(self):
        path = self.work.storage.output_directory()
        with patch("desktop.workspace.publish_chapter", side_effect=OSError("full")):
            job = self.publish("c3")
        self.assertIn("成品另存失败", job["outputError"])
        self.assertTrue((self.studio.data_dir / "jobs" / job["id"] / "audio.mp3").is_file())
        self.assertEqual(self.work.export_finished(), {"saved": 1, "unchanged": 0})
        self.assertNotIn("outputError", job)
        self.assertEqual(self.work.export_finished(), {"saved": 0, "unchanged": 1})
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(len(list(path.rglob("*.mp3"))), 1)
        again = self.publish("c3")
        self.assertEqual(again["outputName"], next(path.rglob("*.mp3")).name)
        self.assertEqual(len(list(path.rglob("*.mp3"))), 1)

    def restart(self):
        self.studio.close_worker()
        self.model_patch.stop()
        self.work = Workspace(self.work.home, self.root)
        self.studio = self.work.studio
        self.studio.renderer = self.render
        self.model_patch = patch.object(self.studio, "models", return_value=[{"id": "qwen3", "available": True}])
        self.model_patch.start()
        self.batch = DesktopBatch(self.work, self.models)

    def test_internal_target_uses_saved_edits_and_cast_without_selecting_editor(self):
        chapter = self.open("c2")
        chapter["lines"][0]["text"] = "第二章已保存的改稿。"
        self.studio.put_state(chapter)
        current = self.open("c3")
        current["roles"][0]["voice"] = "全书共享的新声线"
        current = self.studio.put_state(current)
        approve_cast(self.studio)
        job = self.publish("c2")
        self.assertEqual(job["chapterId"], "c2")
        self.assertEqual(job["snapshot"]["lines"][0]["text"], "第二章已保存的改稿。")
        self.assertEqual(job["snapshot"]["roles"][0]["voice"], "全书共享的新声线")
        self.assertEqual(self.studio.store["state"], {key: current[key] for key in self.studio.store["state"]})
        self.assertEqual(self.studio.store["library"]["activeChapterId"], "c3")
        self.assertIsNone(self.studio.state()["preview"])
        self.assertEqual(self.studio.chapter_detail("c2", {})["chapter"]["preview"]["jobId"], job["id"])
        self.assertFalse(self.studio.chapter_detail("c2", {})["chapter"]["preview"]["stale"])

    def test_selected_generation_model_is_snapshot_only_and_survives_resume(self):
        self.model_patch.stop()
        self.model_patch = patch.object(self.studio, "models", return_value=[
            {"id": model, "available": True} for model in ("qwen3", "cosyvoice3")])
        self.model_patch.start()
        selection = {"startChapterId": "c2", "endChapterId": "c3"}
        self.fail_chapter = "第二章"
        self.batch.start(self.key, selection, generation_model="cosyvoice3")
        self.assertEqual(self.wait_batch()["phase"], "paused")
        self.assertEqual(self.batch.status()["generationModel"], "cosyvoice3")
        self.fail_chapter = None
        self.batch = DesktopBatch(self.work, self.models)
        self.batch.start(self.key)
        self.assertEqual(self.wait_batch()["phase"], "done")
        self.assertTrue(all(state["model"] == "cosyvoice3" for state in self.calls))
        self.assertEqual(self.studio.store["state"]["model"], "qwen3")
        self.assertEqual(self.studio._read_chapter("c2")[0]["model"], "qwen3")
        self.assertTrue(all(job["generationModel"] == "cosyvoice3" for job in self.studio.store["jobs"]))
        self.assertFalse(self.studio.chapter_detail("c2", {})["chapter"]["preview"]["stale"])
        current = self.studio.state()
        current["lines"][0]["text"] = "第三章修改后的台词。"
        self.studio.put_state(current)
        self.assertTrue(self.studio.chapter_detail("c3", {})["chapter"]["preview"]["stale"])

    def test_generation_model_rejects_invalid_unready_and_active_change(self):
        for model in (None, {}, "unknown"):
            with self.assertRaises(APIError):
                self.batch.start(self.key, generation_model=model)
        self.batch.model_ready = lambda model: model == "qwen3"
        with self.assertRaises(APIError):
            self.batch.start(self.key, generation_model="cosyvoice3")
        self.block_chapter = "第二章"
        self.batch.start(self.key, {"startChapterId": "c2", "endChapterId": "c3"}, generation_model="qwen3")
        self.assertTrue(self.entered.wait(5))
        with self.assertRaises(APIError) as error:
            self.batch.start(self.key, generation_model="script")
        self.assertEqual(error.exception.status, 409)
        self.release.set()
        self.assertEqual(self.wait_batch()["phase"], "done")

    def test_generation_model_cannot_be_combined_with_comparison(self):
        with self.assertRaises(APIError):
            self.studio.create_job({"kind": "line", "lineId": self.studio.store["state"]["lines"][0]["id"],
                "rev": self.studio.store["state"]["rev"], "modelOverride": "qwen3", "generationModel": "qwen3"})
        self.assertFalse(self.studio.store["jobs"])

    def test_script_model_readiness_uses_speaking_role_engines(self):
        details = self.studio._voice_details(self.role, "qwen3")
        binding = {"model": "cosyvoice3", "referenceSha256": details["referenceSha256"], "versionId": "adopted"}
        self.batch.model_ready = lambda model: model == "cosyvoice3"
        self.model_patch.stop()
        self.model_patch = patch.object(self.studio, "models", return_value=[{"id": "cosyvoice3", "available": True}])
        self.model_patch.start()
        with patch.object(self.studio, "_cast_for", return_value={"narrator": binding}):
            self.batch.start(self.key, {"startChapterId": "c2", "endChapterId": "c2"}, generation_model="script")
            self.assertEqual(self.wait_batch()["phase"], "done")
        self.assertEqual(self.calls[0]["roleBindings"]["narrator"]["model"], "cosyvoice3")
        self.assertEqual(self.studio.store["state"]["model"], "qwen3")

    def test_script_readiness_checks_unbound_speakers_even_when_other_roles_are_bound(self):
        current = self.studio.state()
        second = dict(self.role, id="second", name="另一角色")
        current["roles"].append(second)
        current["lines"].append({"id": "second-line", "role": "second", "text": "另一角色的台词。", "direction": ""})
        self.studio.put_state(current)
        self.batch.model_ready = lambda model: model == "cosyvoice3"
        with patch.object(self.studio, "_cast_for", return_value={"narrator": {"model": "cosyvoice3"}}):
            with self.assertRaises(APIError):
                self.batch.start(self.key, {"startChapterId": "c3", "endChapterId": "c3"}, generation_model="script")
        self.assertFalse(self.batch.active)
        self.assertFalse(self.studio.store["jobs"])

    def test_desktop_voice_preparation_reuses_imported_reference_without_qwen_model(self):
        self.studio.store["state"]["model"] = "cosyvoice3"
        self.model_patch.stop()
        self.model_patch = patch.object(self.studio, "models", return_value=[{"id": "cosyvoice3", "available": True}])
        self.model_patch.start()
        result = self.studio.prepare_voices({"rev": self.studio.store["state"]["rev"]})
        self.assertIsNone(result["id"])
        self.assertEqual(result["voiceReview"]["pendingCount"], 0)
        self.assertFalse(self.studio.store["jobs"])

    def test_desktop_missing_voice_uses_qwen_designer_for_native_dialogue_model(self):
        current = self.studio.state()
        current["model"] = "cosyvoice3"
        current["roles"][0]["voice"] = "尚未建立参考音的新声线"
        self.studio.put_state(current)
        request = {"rev": self.studio.store["state"]["rev"]}
        self.model_patch.stop()
        self.model_patch = patch.object(self.studio, "models", return_value=[{"id": "cosyvoice3", "available": True}])
        self.model_patch.start()
        with self.assertRaises(APIError) as error:
            self.studio.prepare_voices(request)
        self.assertIn("Qwen3", str(error.exception))
        self.model_patch.stop()
        self.model_patch = patch.object(self.studio, "models", return_value=[{"id": "qwen3", "available": True}])
        self.model_patch.start()
        with patch.object(self.studio.queue, "put"):
            ticket = self.studio.prepare_voices(request)
        job = next(job for job in self.studio.store["jobs"] if job["id"] == ticket["id"])
        self.addCleanup(job.update, status="failed")
        self.assertEqual(job["kind"], "voices")
        self.assertEqual(job["snapshot"]["model"], "qwen3")
        self.assertEqual(self.studio.store["state"]["model"], "cosyvoice3")

    def test_recast_after_forced_chapter_model_preserves_source_identity(self):
        self.model_patch.stop()
        self.model_patch = patch.object(self.studio, "models", return_value=[
            {"id": model, "available": True} for model in ("qwen3", "cosyvoice3", "indextts25")])
        self.model_patch.start()
        self.batch.model_ready = lambda model: True
        ticket = self.studio.create_job({"kind": "chapter", "rev": self.studio.store["state"]["rev"],
                                        "generationModel": "cosyvoice3"}, target_chapter_id="c1")
        self.studio.queue.join()
        self.batch.recast(self.key, ["narrator"], {"startChapterId": "c1", "endChapterId": "c1"},
                          generation_model="indextts25")
        self.assertEqual(self.wait_batch()["phase"], "done")
        current = self.studio.store["jobs"][-1]
        self.assertNotEqual(current["id"], ticket["id"])
        self.assertEqual(current["snapshot"]["model"], "cosyvoice3")
        self.assertEqual(current["snapshot"]["generationSource"]["model"], "qwen3")
        self.assertFalse(self.studio.chapter_detail("c1", {})["chapter"]["preview"]["stale"])

    def test_explicit_generation_model_starts_normal_batch_after_failed_recast(self):
        self.publish("c1")
        self.fail_chapter = "第一章"
        self.model_patch.stop()
        self.model_patch = patch.object(self.studio, "models", return_value=[
            {"id": model, "available": True} for model in ("qwen3", "cosyvoice3")])
        self.model_patch.start()
        self.batch.model_ready = lambda model: True
        self.batch.recast(self.key, ["narrator"], {"startChapterId": "c1", "endChapterId": "c1"},
                          generation_model="cosyvoice3")
        self.assertEqual(self.wait_batch()["phase"], "paused")
        before = len(self.studio.store["jobs"])
        self.batch.start(self.key, generation_model="qwen3")
        current = self.wait_batch()
        self.assertEqual(current["phase"], "done")
        self.assertEqual(current["recastRoleIds"], [])
        self.assertEqual(current["skippedGenerated"], 1)
        self.assertEqual(len(self.studio.store["jobs"]), before)

    def test_partial_recast_after_full_override_keeps_unselected_source_bindings(self):
        current = self.open("c1")
        current["roles"].append(dict(self.role, id="second", name="另一角色"))
        current["lines"].append({"id": "second-line", "role": "second", "text": "另一角色的台词。", "direction": ""})
        self.studio.put_state(current)
        approve_cast(self.studio)
        self.model_patch.stop()
        self.model_patch = patch.object(self.studio, "models", return_value=[
            {"id": model, "available": True} for model in ("qwen3", "cosyvoice3", "indextts25", "voxcpm1")])
        self.model_patch.start()
        self.batch.model_ready = lambda model: True
        self.studio.create_job({"kind": "chapter", "rev": self.studio.store["state"]["rev"],
                               "generationModel": "cosyvoice3"})
        self.studio.queue.join()
        self.batch.recast(self.key, ["narrator"], {"startChapterId": "c1", "endChapterId": "c1"},
                          generation_model="indextts25")
        self.assertEqual(self.wait_batch()["phase"], "done")
        job = self.studio.store["jobs"][-1]
        self.assertEqual(job["snapshot"]["model"], "cosyvoice3")
        self.assertEqual(job["snapshot"]["roleBindings"]["narrator"]["model"], "indextts25")
        self.assertNotIn("second", job["snapshot"]["roleBindings"])
        self.assertEqual(job["snapshot"]["generationSource"]["roleBindings"], {})
        self.assertFalse(self.studio.chapter_detail("c1", {})["chapter"]["preview"]["stale"])
        with patch.object(self.studio, "_cast_for", return_value={"second": {"model": "voxcpm1"}}):
            self.assertTrue(self.studio.chapter_detail("c1", {})["chapter"]["preview"]["stale"])
        current = self.studio.state()
        current["model"] = "voxcpm1"
        self.studio.put_state(current)
        self.batch.recast(self.key, ["narrator"], {"startChapterId": "c1", "endChapterId": "c1"},
                          generation_model="cosyvoice3")
        self.assertEqual(self.wait_batch()["phase"], "done")
        self.assertTrue(self.studio.chapter_detail("c1", {})["chapter"]["preview"]["stale"])

    def test_unprepared_target_is_published_and_persisted_without_editor_switch(self):
        self.assertNotIn("c2", self.studio.store["library"]["chapters"])
        current_id = self.studio.store["library"]["activeChapterId"]
        job = self.publish("c2")
        self.assertEqual(self.studio.store["library"]["activeChapterId"], current_id)
        restarted = Studio(self.studio.data_dir, self.root, start_worker=False, desktop_mode=True)
        detail = restarted.chapter_detail("c2", {})
        self.assertEqual(detail["chapter"]["audioStatus"], "generated")
        self.assertEqual(detail["chapter"]["preview"]["jobId"], job["id"])
        self.assertFalse(detail["chapter"]["preview"]["stale"])

    def test_internal_target_never_comes_from_public_payload(self):
        ticket = self.studio.create_job({"kind": "chapter", "rev": self.studio.store["state"]["rev"],
                                        "target_chapter_id": "c2", "chapterId": "c2"})
        self.studio.queue.join()
        job = next(job for job in self.studio.store["jobs"] if job["id"] == ticket["id"])
        self.assertEqual(job["chapterId"], "c3")
        with self.assertRaises(APIError):
            self.studio.create_job({"kind": "line", "rev": self.studio.store["state"]["rev"]}, target_chapter_id="c2")
        self.studio.desktop_mode = False
        with self.assertRaises(APIError):
            self.studio.create_job({"kind": "chapter", "rev": self.studio.store["state"]["rev"]}, target_chapter_id="c2")

    def test_internal_target_reuses_limits_and_rolls_back_failed_save(self):
        self.studio.book.chapters["c2"]["lines"] = [{"id": "too-long", "role": "narrator", "text": "长" * 2401, "direction": ""}]
        with self.assertRaises(APIError) as error:
            self.studio.create_job({"kind": "chapter", "rev": self.studio.store["state"]["rev"]}, target_chapter_id="c2")
        self.assertEqual(error.exception.status, 422)
        self.assertNotIn("c2", self.studio.store["library"]["chapters"])
        self.studio.book.chapters["c2"].pop("lines")
        self.studio.book.chapters["c2"]["text"] = "恢复正常的短句。"
        with patch.object(self.studio, "_save", side_effect=OSError("disk full")), self.assertRaises(OSError):
            self.studio.create_job({"kind": "chapter", "rev": self.studio.store["state"]["rev"]}, target_chapter_id="c2")
        self.assertEqual(self.studio.store["jobs"], [])
        self.assertTrue(self.studio.queue.empty())
        self.assertNotIn("c2", self.studio.store["library"]["chapters"])

    def test_desktop_large_chapter_keeps_bounded_limit_and_web_retains_800(self):
        chapter = self.open("c2")
        chapter["lines"] = [{"id": f"line-{index}", "role": "narrator", "text": "一句话。", "direction": ""}
                            for index in range(1097)]
        self.studio.put_state(chapter)
        self.open("c3")
        job = self.publish("c2")
        self.assertEqual(len(job["snapshot"]["lines"]), 1097)
        self.open("c2")
        self.studio.desktop_mode = False
        with self.assertRaises(APIError) as error:
            self.studio.create_job({"kind": "chapter", "rev": self.studio.store["state"]["rev"]})
        self.assertEqual(error.exception.status, 422)
        self.assertIn("800", str(error.exception))
        self.studio.desktop_mode = True
        edited = self.studio.state()
        edited["lines"] = [{"id": f"over-{index}", "role": "narrator", "text": "一句话。", "direction": ""}
                           for index in range(2001)]
        self.studio.put_state(edited)
        with self.assertRaises(APIError) as error:
            self.studio.create_job({"kind": "chapter", "rev": self.studio.store["state"]["rev"]})
        self.assertIn("2000", str(error.exception))

    def test_skip_empty_and_valid_publication_without_repeated_book_indexes(self):
        self.publish("c1")
        self.calls.clear()
        selected = copy.deepcopy(self.studio.store["state"])
        with patch.object(self.studio, "_chapter_jobs", wraps=self.studio._chapter_jobs) as index:
            self.batch.start()
            status = self.wait_batch()
            for _ in range(50): self.batch.status()
            self.assertEqual(index.call_count, 1)
        self.assertEqual(status["phase"], "done", status)
        self.assertEqual(status["bookId"], self.key)
        self.assertFalse(self.batch.active)
        self.assertEqual((status["total"], status["processed"], status["completed"]), (4, 4, 2))
        self.assertEqual((status["skippedGenerated"], status["skippedEmpty"]), (1, 1))
        self.assertEqual(status["progress"], 1)
        self.assertEqual([call["chapter"] for call in self.calls], ["第二章", "第三章"])
        self.assertEqual(self.studio.store["state"], selected)

    def test_continue_preserves_existing_audio_and_regenerates_missing_audio(self):
        existing = self.publish("c1")
        edited = self.open("c1")
        edited["lines"][0]["text"] = "第一章改过，旧音频已过期。"
        self.studio.put_state(edited)
        self.open("c3")
        self.calls.clear()
        self.batch.start()
        self.assertEqual(self.wait_batch()["completed"], 2)
        self.assertEqual([call["chapter"] for call in self.calls], ["第二章", "第三章"])
        self.assertEqual(self.studio.chapter_detail("c1", {})["chapter"]["preview"]["jobId"], existing["id"])
        self.assertTrue(self.studio.chapter_detail("c1", {})["chapter"]["preview"]["stale"])
        latest = self.studio.store["jobs"][-1]
        (self.studio.data_dir / "jobs" / latest["id"] / "audio.mp3").unlink()
        self.calls.clear()
        self.batch.start()
        status = self.wait_batch()
        self.assertEqual((status["completed"], status["skippedGenerated"]), (1, 2))
        self.assertEqual(self.calls[0]["chapter"], "第三章")

    def test_failure_pauses_and_manual_retry_skips_completed_chapters(self):
        self.publish("c1")
        self.calls.clear()
        self.fail_chapter = "第二章"
        self.batch.start()
        status = self.wait_batch()
        self.assertEqual(status["phase"], "paused")
        self.assertEqual(status["currentChapterId"], "c2")
        self.assertIn("原生模型测试故障", status["error"])
        self.assertFalse(self.batch.active)
        self.assertEqual([call["chapter"] for call in self.calls], ["第二章"])
        self.fail_chapter = None
        self.batch.start()
        status = self.wait_batch()
        self.assertEqual(status["phase"], "done", status)
        self.assertEqual((status["completed"], status["skippedGenerated"]), (2, 1))

    def test_new_speaker_pauses_batch_at_target_chapter_before_rendering(self):
        self.publish("c1")
        target = self.open("c2")
        target["roles"].append(dict(self.role, id="guest", name="访客", seed=73))
        target["lines"][0]["role"] = "guest"
        self.studio.put_state(target)
        self.open("c3")
        self.assertFalse(self.studio.chapter_detail("c1", {})["chapter"]["preview"]["stale"])
        self.batch.start()
        paused = self.wait_batch()
        self.assertEqual((paused["phase"], paused["currentChapterId"]), ("voiceReview", "c2"))
        self.assertIn("访客", paused["error"])
        self.assertEqual(paused["skippedGenerated"], 1)
        self.assertEqual([call["chapter"] for call in self.calls], ["第一章"])
        self.assertEqual(self.studio.state()["chapterId"], "c3")
        self.restart()
        restored = self.batch.status()
        self.assertEqual((restored["phase"], restored["nextChapterId"]), ("voiceReview", "c2"))
        self.assertIn("访客", restored["error"])
        self.open("c2")
        approve_cast(self.studio)
        self.batch.start()
        finished = self.wait_batch()
        self.assertEqual((finished["phase"], finished["skippedGenerated"]), ("done", 1))
        self.assertEqual([call["chapter"] for call in self.calls], ["第一章", "第二章", "第三章"])

    def test_stop_finishes_current_and_manual_resume_skips_new_publication(self):
        self.publish("c1")
        self.calls.clear()
        self.block_chapter = "第二章"
        self.batch.start()
        self.assertTrue(self.entered.wait(3))
        self.assertTrue(self.batch.active)
        self.assertEqual(self.batch.start()["phase"], "running")
        self.assertEqual(self.batch.stop()["phase"], "stopping")
        self.assertTrue(self.batch.active)
        self.assertEqual(sum(job["status"] in ("queued", "running") for job in self.studio.store["jobs"]), 1)
        self.release.set()
        status = self.wait_batch()
        self.assertEqual(status["phase"], "stopped")
        self.assertEqual(status["completed"], 1)
        self.assertEqual([call["chapter"] for call in self.calls], ["第二章"])
        # The checkpoint survives a restart and remains stopped until the user
        # continues. Existing completed outputs are discovered without rendering.
        self.restart()
        self.assertFalse(self.batch.active)
        self.assertEqual(self.batch.status()["phase"], "stopped")
        self.assertEqual(self.batch.status()["nextChapterId"], "c3")
        self.batch.start()
        status = self.wait_batch()
        self.assertEqual(status["phase"], "done")
        self.assertEqual((status["completed"], status["skippedGenerated"]), (1, 2))

    def test_model_invalidation_between_chapters_pauses_without_queuing_next(self):
        self.publish("c1")
        self.block_chapter = "第二章"
        self.batch.start()
        self.assertTrue(self.entered.wait(3))
        self.models.ready = False
        self.release.set()
        status = self.wait_batch()
        self.assertEqual(status["phase"], "paused")
        self.assertEqual(status["currentChapterId"], "c3")
        self.assertIn("模型", status["error"])
        self.assertEqual(status["completed"], 1)
        self.assertFalse(any(job.get("chapterId") == "c3" for job in self.studio.store["jobs"]))

    def test_model_not_ready_or_existing_job_cannot_start(self):
        self.models.ready = False
        with self.assertRaises(APIError): self.batch.start()
        self.assertFalse(self.batch.active)
        self.models.ready = True
        self.block_chapter = "第二章"
        self.studio.create_job({"kind": "chapter", "rev": self.studio.store["state"]["rev"]}, target_chapter_id="c2")
        self.assertTrue(self.entered.wait(3))
        with self.assertRaises(APIError): self.batch.start()
        self.assertFalse(self.batch.active)

    def test_restart_keeps_failed_target_and_retry_skips_completed_audio(self):
        self.publish("c1")
        self.calls.clear()
        self.fail_chapter = "第二章"
        self.batch.start(self.key)
        self.assertEqual(self.wait_batch()["phase"], "paused")
        self.restart()
        checkpoint = self.batch.status()
        self.assertEqual((checkpoint["bookId"], checkpoint["nextChapterId"]), (self.key, "c2"))
        self.assertIn("原生模型测试故障", checkpoint["error"])
        self.fail_chapter = None
        self.calls.clear()
        self.batch.start(self.key)
        self.assertEqual(self.wait_batch()["phase"], "done")
        self.assertEqual([call["chapter"] for call in self.calls], ["第二章", "第三章"])

    def test_switching_books_restores_only_its_own_checkpoint(self):
        self.fail_chapter = "第二章"
        self.batch.start(self.key)
        self.assertEqual(self.wait_batch()["phase"], "paused")
        self.work.activate("draft")
        self.assertEqual(self.batch.status()["bookId"], "draft")
        self.assertEqual(self.batch.status()["phase"], "idle")
        with self.assertRaises(APIError) as error:
            self.batch.start(self.key)
        self.assertEqual(error.exception.status, 409)
        self.work.activate(self.key)
        self.studio = self.work.studio
        checkpoint = self.batch.status()
        self.assertEqual((checkpoint["phase"], checkpoint["nextChapterId"]), ("paused", "c2"))
        self.assertFalse(checkpoint["active"])

    def test_overview_and_start_do_not_materialize_existing_chapters(self):
        self.publish("c1")
        with patch.object(self.studio, "_read_chapter", wraps=self.studio._read_chapter) as read:
            with patch.object(self.studio, "_chapter_jobs", wraps=self.studio._chapter_jobs) as index:
                for _ in range(30):
                    summary = self.batch.book_summary()
                self.assertEqual(index.call_count, 1)
                self.assertEqual(read.call_count, 0)
            self.assertEqual((summary["completedChapters"], summary["pendingChapters"]), (1, 2))
            self.assertEqual(summary["nextChapterId"], "c2")
            self.batch.start(self.key)
            self.assertEqual(self.wait_batch()["phase"], "done")
            self.assertNotIn("c1", [call.args[0] for call in read.call_args_list])

    def test_failed_checkpoint_save_cannot_leave_a_phantom_running_batch(self):
        with patch("desktop.batch.write_json", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.batch.start(self.key)
        self.assertFalse(self.batch.active)
        self.assertEqual(self.calls, [])

    def test_crashed_active_checkpoint_waits_for_manual_continue(self):
        checkpoint = dict(self.batch._empty(), bookId=self.key, phase="running", active=True,
                          total=4, processed=2, completed=1, nextChapterId="c2", nextChapter="第二章")
        (self.studio.data_dir / "batch.json").write_text(json.dumps(checkpoint), encoding="utf-8")
        recovered = DesktopBatch(self.work, self.models)
        status = recovered.status()
        self.assertEqual((status["phase"], status["nextChapterId"]), ("stopped", "c2"))
        self.assertFalse(status["active"])
        self.assertIsNone(recovered._thread)

    def test_overview_refreshes_when_a_published_file_disappears(self):
        job = self.publish("c1")
        self.assertEqual(self.batch.book_summary()["completedChapters"], 1)
        (self.studio.data_dir / "jobs" / job["id"] / "audio.mp3").unlink()
        self.batch._overview_checked = 0
        summary = self.batch.book_summary()
        self.assertEqual((summary["completedChapters"], summary["nextChapterId"]), (0, "c1"))

    def test_active_range_has_durable_queued_job_and_one_cursor_per_chapter(self):
        self.block_chapter = "第二章"
        selection = {"startChapterId": "c1", "endChapterId": "c3"}
        saved = []
        persist = self.batch._persist

        def observe():
            persist()
            state = self.batch._records[self.key]
            saved.append((state["phase"], state["completed"], state["nextChapterId"]))

        with patch.object(self.batch, "_persist", side_effect=observe):
            self.batch.start(self.key, selection)
            self.assertTrue(self.entered.wait(5))
            with self.studio.lock:
                self.assertEqual(self.studio.store["jobs"][-1]["status"], "running")
                durable = json.loads(self.studio.store_path.read_text(encoding="utf-8"))["jobs"]
                self.assertEqual([(j["chapterId"], j["status"]) for j in durable],
                                 [("c1", "done"), ("c2", "queued")])
            recovered = DesktopBatch(self.work, self.models).record(self.key)
            self.assertEqual((recovered["phase"], recovered["nextChapterId"]), ("stopped", "c2"))
            self.assertEqual(recovered["currentJobId"], "")
            self.assertEqual(recovered["chapterRange"], selection)
            self.release.set()
            self.assertEqual(self.wait_batch(timeout=15)["phase"], "done")
        self.assertEqual(saved, [("running", 0, "c1"), ("running", 1, "c2"), ("running", 2, "c3"),
                                 ("done", 3, "")])
        final = DesktopBatch(self.work, self.models).record(self.key)
        self.assertEqual((final["phase"], final["processed"], final["completed"]), ("done", 3, 3))
        self.assertFalse(final["active"] or final["currentJobId"] or final["nextChapterId"])
        settled = self.studio.store["jobs"][-1]
        self.assertTrue(self.studio.wait_for_render(settled, timeout=0))

    def test_stop_during_last_chapter_keeps_the_completed_audio_and_stop_request(self):
        self.block_chapter = "第三章"
        self.batch.start(self.key, {"startChapterId": "c3", "endChapterId": "c3"})
        self.assertTrue(self.entered.wait(3))
        self.assertEqual(self.batch.stop(self.key)["phase"], "stopping")
        self.release.set()
        status = self.wait_batch()
        self.assertEqual((status["phase"], status["completed"], status["nextChapterId"]), ("stopped", 1, ""))
        self.restart()
        self.assertEqual(self.batch.status()["phase"], "stopped")
        self.batch.start(self.key)
        resumed = self.wait_batch()
        self.assertEqual((resumed["phase"], resumed["skippedGenerated"]), ("done", 1))
        self.assertEqual(len(self.calls), 1)

    def test_trailing_existing_chapter_still_counts_even_with_no_next_render(self):
        self.publish("c3")
        self.calls.clear()
        self.batch.start(self.key, {"startChapterId": "c2", "endChapterId": "c3"})
        status = self.wait_batch()
        self.assertEqual((status["phase"], status["processed"], status["completed"],
                          status["skippedGenerated"]), ("done", 2, 1, 1))
        self.assertEqual([c["chapter"] for c in self.calls], ["第二章"])

    def test_last_checkpoint_failure_keeps_published_audio_and_skips_it_on_resume(self):
        persist = self.batch._persist
        selection = {"startChapterId": "c3", "endChapterId": "c3"}

        def fail_last():
            if self.batch._state["phase"] == "done":
                raise OSError("final checkpoint unavailable")
            persist()

        with patch.object(self.batch, "_persist", side_effect=fail_last):
            self.batch.start(self.key, selection)
            state = self.wait_batch()
        self.assertEqual((state["phase"], state["completed"]), ("paused", 1))
        self.assertIn("final checkpoint unavailable", state["error"])
        self.restart()
        self.assertEqual(self.batch.status()["chapterRange"], selection)
        self.batch.start(self.key)
        resumed = self.wait_batch()
        self.assertEqual((resumed["phase"], resumed["completed"], resumed["skippedGenerated"]), ("done", 0, 1))
        self.assertEqual([c["chapter"] for c in self.calls], ["第三章"])

    def test_failed_publication_notifies_the_batch_and_preserves_the_cursor(self):
        original = self.studio._save

        def fail_publication():
            if self.studio.store["jobs"] and self.studio.store["jobs"][-1]["status"] == "done":
                raise OSError("test publication cannot be saved")
            original()

        with patch.object(self.studio, "_save", side_effect=fail_publication):
            self.batch.start(self.key, {"startChapterId": "c1", "endChapterId": "c2"})
            status = self.wait_batch(timeout=10)
        self.assertEqual((status["phase"], status["completed"], status["nextChapterId"]), ("paused", 0, "c1"))
        self.assertEqual(self.studio.store["jobs"][-1]["status"], "failed")
        self.assertFalse(self.work.storage.output_directory().exists())
        self.assertEqual(len(self.calls), 1)
        self.batch.start(self.key)
        self.assertEqual(self.wait_batch(timeout=10)["completed"], 2)
        self.assertEqual([c["chapter"] for c in self.calls], ["第一章", "第一章", "第二章"])

    def test_inclusive_50_to_80_uses_directory_ids_and_freezes_input(self):
        # IDs deliberately differ from chapter numbers and lexical ordering.
        for number in range(49, 82):
            self.studio.book.chapters[f"part-{100 - number}"] = {
                "id": f"part-{100 - number}", "name": f"第{number}章", "text": f"第{number}章内容。"}
        selection = {"startChapterId": "part-50", "endChapterId": "part-20"}
        self.block_chapter = "第50章"
        started = self.batch.start(self.key, selection)
        self.assertTrue(self.entered.wait(3))
        self.assertEqual((started["total"], started["nextChapterId"]), (31, "part-50"))
        selection["endChapterId"] = "part-19"
        self.release.set()
        status = self.wait_batch(timeout=20)
        self.assertEqual((status["phase"], status["total"], status["completed"]), ("done", 31, 31))
        self.assertEqual(status["chapterRange"], {"startChapterId": "part-50", "endChapterId": "part-20"})
        self.assertEqual(status["rangeTitle"], "第50章 至 第80章")
        self.assertEqual([call["chapter"] for call in self.calls], [f"第{number}章" for number in range(50, 81)])

    def test_single_chapter_range_keeps_whole_book_summary(self):
        self.publish("c1")
        self.calls.clear()
        selection = {"startChapterId": "c2", "endChapterId": "c2"}
        self.batch.start(self.key, selection)
        status = self.wait_batch()
        self.assertEqual((status["total"], status["completed"], status["rangeTitle"]), (1, 1, "第二章"))
        self.assertEqual([call["chapter"] for call in self.calls], ["第二章"])
        summary = self.batch.book_summary()
        self.assertEqual((summary["totalChapters"], summary["completedChapters"], summary["pendingChapters"]), (4, 2, 1))
        self.assertEqual(summary["nextChapterId"], "c3")

    def test_range_skips_only_its_own_publications_and_silent_chapters(self):
        self.publish("c1")
        self.publish("c3")
        self.calls.clear()
        self.batch.start(self.key, {"startChapterId": "empty", "endChapterId": "c2"})
        status = self.wait_batch()
        self.assertEqual((status["total"], status["processed"], status["completed"]), (3, 3, 1))
        self.assertEqual((status["skippedGenerated"], status["skippedEmpty"]), (1, 1))
        self.assertEqual([call["chapter"] for call in self.calls], ["第二章"])
        self.batch.start(self.key)  # Omission still uses the same range.
        status = self.wait_batch()
        self.assertEqual((status["completed"], status["skippedGenerated"], status["skippedEmpty"]), (0, 2, 1))
        self.assertEqual(len(self.calls), 1)

    def test_invalid_ranges_never_start_or_replace_the_checkpoint(self):
        self.batch.status()
        before = self.batch.record(self.key)
        invalid = [False, 50, "50-80", [], {}, {"startChapterId": "c1"},
                   {"startChapterId": 1, "endChapterId": "c2"},
                   {"startChapterId": "c1", "endChapterId": None},
                   {"startChapterId": "", "endChapterId": "c2"},
                   {"startChapterId": "unknown", "endChapterId": "c2"},
                   {"startChapterId": "c3", "endChapterId": "c1"},
                   {"startChapterId": "c1", "endChapterId": "c2", "extra": True}]
        for selection in invalid:
            with self.subTest(selection=selection), self.assertRaises(APIError) as error:
                self.batch.start(self.key, selection)
            self.assertEqual(error.exception.status, 422)
            self.assertFalse(self.batch.active)
            self.assertEqual(self.batch.record(self.key), before)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.studio.store["jobs"], [])
        self.assertFalse((self.studio.data_dir / "batch.json").exists())

    def test_active_range_is_idempotent_but_cannot_be_changed(self):
        selection = {"startChapterId": "c2", "endChapterId": "c2"}
        self.block_chapter = "第二章"
        self.batch.start(self.key, selection)
        self.assertTrue(self.entered.wait(3))
        self.assertEqual(self.batch.start(self.key)["chapterRange"], selection)
        self.assertEqual(self.batch.start(self.key, dict(selection))["chapterRange"], selection)
        for other in (None, {"startChapterId": "c2", "endChapterId": "c3"}):
            with self.subTest(other=other), self.assertRaises(APIError) as error:
                self.batch.start(self.key, other)
            self.assertEqual(error.exception.status, 409)
        self.release.set()
        self.assertEqual(self.wait_batch()["total"], 1)
        self.assertEqual(len(self.calls), 1)

    def test_failed_range_survives_restart_and_null_explicitly_selects_whole_book(self):
        selection = {"startChapterId": "c2", "endChapterId": "c2"}
        self.fail_chapter = "第二章"
        self.batch.start(self.key, selection)
        self.assertEqual(self.wait_batch()["phase"], "paused")
        self.restart()
        self.assertEqual(self.batch.status()["chapterRange"], selection)
        self.fail_chapter = None
        self.calls.clear()
        self.batch.start(self.key)
        self.assertEqual(self.wait_batch()["total"], 1)
        self.assertEqual([call["chapter"] for call in self.calls], ["第二章"])
        self.calls.clear()
        self.batch.start(self.key, None)
        status = self.wait_batch()
        self.assertIsNone(status["chapterRange"])
        self.assertEqual((status["total"], status["skippedGenerated"]), (4, 1))
        self.assertEqual([call["chapter"] for call in self.calls], ["第一章", "第三章"])

    def test_stopped_range_survives_switch_and_restart(self):
        selection = {"startChapterId": "c2", "endChapterId": "c3"}
        self.block_chapter = "第二章"
        self.batch.start(self.key, selection)
        self.assertTrue(self.entered.wait(3))
        self.batch.stop(self.key)
        self.release.set()
        self.assertEqual(self.wait_batch()["phase"], "stopped")
        self.work.activate("draft")
        self.assertIsNone(self.batch.status()["chapterRange"])
        self.work.activate(self.key)
        self.studio = self.work.studio
        self.assertEqual(self.batch.status()["chapterRange"], selection)
        self.restart()
        self.assertEqual(self.batch.status()["nextChapterId"], "c3")
        self.calls.clear()
        self.batch.start(self.key)
        status = self.wait_batch()
        self.assertEqual((status["total"], status["completed"], status["skippedGenerated"]), (2, 1, 1))
        self.assertEqual([call["chapter"] for call in self.calls], ["第三章"])

    def test_voice_review_resume_preserves_the_range_after_saved_edits_and_restart(self):
        target = self.open("c2")
        target["roles"].append(dict(self.role, id="guest", name="访客", seed=73))
        target["lines"][0]["role"] = "guest"
        self.studio.put_state(target)
        self.open("c3")
        selection = {"startChapterId": "c2", "endChapterId": "c2"}
        self.batch.start(self.key, selection)
        status = self.wait_batch()
        self.assertEqual((status["phase"], status["nextChapterId"]), ("voiceReview", "c2"))
        self.assertEqual(self.calls, [])
        self.restart()
        target = self.open("c2")
        target["lines"][0]["text"] = "重新保存的第二章台词。"
        self.studio.put_state(target)
        approve_cast(self.studio)
        self.open("c3")
        self.batch.start(self.key)
        status = self.wait_batch()
        self.assertEqual((status["total"], status["completed"], status["chapterRange"]), (1, 1, selection))
        self.assertEqual([call["chapter"] for call in self.calls], ["第二章"])
        self.assertEqual(self.calls[0]["lines"][0]["text"], "重新保存的第二章台词。")

    def test_range_checks_new_speakers_per_chapter_and_ignores_excluded_cast(self):
        for chapter_id, role_id in (("c2", "guest"), ("c3", "outside")):
            target = self.open(chapter_id)
            target["roles"].append(dict(self.role, id=role_id, name=role_id, seed=73))
            target["lines"][0]["role"] = role_id
            self.studio.put_state(target)
        selection = {"startChapterId": "c1", "endChapterId": "c2"}
        self.batch.start(self.key, selection)
        status = self.wait_batch()
        self.assertEqual((status["phase"], status["completed"], status["nextChapterId"]), ("voiceReview", 1, "c2"))
        self.assertEqual([call["chapter"] for call in self.calls], ["第一章"])
        self.open("c2")
        approve_cast(self.studio)
        self.batch.start(self.key)
        status = self.wait_batch()
        self.assertEqual((status["phase"], status["total"], status["skippedGenerated"]), ("done", 2, 1))
        self.assertEqual([call["chapter"] for call in self.calls], ["第一章", "第二章"])
        self.assertEqual(self.studio.state()["chapterId"], "c2")

    def test_failed_range_checkpoint_save_preserves_previous_selection(self):
        original = {"startChapterId": "c2", "endChapterId": "c2"}
        self.batch.start(self.key, original)
        self.wait_batch()
        before = self.batch.status()
        with patch("desktop.batch.write_json", side_effect=OSError("disk full")), self.assertRaises(OSError):
            self.batch.start(self.key, {"startChapterId": "c3", "endChapterId": "c3"})
        self.assertEqual(self.batch.status(), before)
        self.assertEqual(self.batch.record(self.key)["chapterRange"], original)
        saved = json.loads((self.studio.data_dir / "batch.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["chapterRange"], original)
        self.assertEqual([call["chapter"] for call in self.calls], ["第二章"])

    def test_legacy_checkpoint_without_range_resumes_whole_book(self):
        saved = dict(self.batch._empty(), bookId=self.key, phase="stopped")
        saved.pop("chapterRange")
        saved.pop("rangeTitle")
        (self.studio.data_dir / "batch.json").write_text(json.dumps(saved), encoding="utf-8")
        self.batch = DesktopBatch(self.work, self.models)
        self.assertIsNone(self.batch.status()["chapterRange"])
        self.batch.start(self.key)
        self.assertEqual(self.wait_batch()["total"], 4)

    def test_invalid_saved_range_is_rejected_without_falling_back_to_whole_book(self):
        saved = dict(self.batch._empty(), bookId=self.key, phase="stopped",
                     chapterRange={"startChapterId": "missing", "endChapterId": "c2"})
        checkpoint = self.studio.data_dir / "batch.json"
        checkpoint.write_text(json.dumps(saved), encoding="utf-8")
        self.batch = DesktopBatch(self.work, self.models)
        with self.assertRaises(APIError) as error:
            self.batch.start(self.key)
        self.assertEqual(error.exception.status, 422)
        self.assertFalse(self.batch.active)
        self.assertEqual(json.loads(checkpoint.read_text(encoding="utf-8")), saved)
        self.assertEqual(self.calls, [])

    def test_damaged_checkpoint_requires_explicit_selection_without_widening(self):
        checkpoint = self.studio.data_dir / "batch.json"
        invalid = [b"{broken", b"\xff", b"[]", b"{}", b" " * 16385,
                   json.dumps({"bookId": "another-book", "chapterRange": None}).encode("utf-8")]
        for raw in invalid:
            with self.subTest(raw=raw[:80]):
                checkpoint.write_bytes(raw)
                self.batch = DesktopBatch(self.work, self.models)
                status = self.batch.status()
                self.assertEqual(status["phase"], "paused")
                self.assertTrue(status["rangeRecoveryRequired"])
                self.assertIn("重新选择章节范围", status["error"])
                with self.assertRaises(APIError) as error:
                    self.batch.start(self.key)
                self.assertEqual(error.exception.status, 422)
                self.assertFalse(self.batch.active)
                self.assertIsNone(self.batch._thread)
                self.assertEqual(checkpoint.read_bytes(), raw)
                self.assertEqual(self.studio.store["jobs"], [])
        selection = {"startChapterId": "c2", "endChapterId": "c2"}
        self.batch.start(self.key, selection)
        status = self.wait_batch()
        self.assertEqual((status["total"], status["chapterRange"]), (1, selection))
        self.assertFalse(status["rangeRecoveryRequired"])
        self.assertEqual([call["chapter"] for call in self.calls], ["第二章"])
        self.restart()
        self.batch.start(self.key)
        self.assertEqual(self.wait_batch()["total"], 1)

    def test_explicit_null_can_recover_damaged_checkpoint_as_whole_book(self):
        (self.studio.data_dir / "batch.json").write_bytes(b"{broken")
        self.batch.start(self.key, None)
        status = self.wait_batch()
        self.assertEqual((status["phase"], status["total"], status["chapterRange"]), ("done", 4, None))
        self.assertFalse(status["rangeRecoveryRequired"])
        self.assertEqual([call["chapter"] for call in self.calls], ["第一章", "第二章", "第三章"])

    def test_unreadable_checkpoint_cannot_resume_by_omission(self):
        checkpoint = self.studio.data_dir / "batch.json"
        checkpoint.write_text(json.dumps({"bookId": self.key}), encoding="utf-8")
        with patch.object(Path, "read_text", side_effect=OSError("access denied")):
            self.assertTrue(self.batch.status()["rangeRecoveryRequired"])
        with self.assertRaises(APIError) as error:
            self.batch.start(self.key)
        self.assertEqual(error.exception.status, 422)
        self.assertEqual(self.calls, [])
        self.assertFalse(self.batch.active)

    def test_batch_uses_shared_studio_speech_predicate(self):
        with patch.object(self.studio, "chapter_has_speech", return_value=False) as speech:
            self.assertEqual(self.batch.book_summary()["pendingChapters"], 0)
            self.batch.start(self.key, {"startChapterId": "c2", "endChapterId": "c2"})
            status = self.wait_batch()
            self.assertEqual((status["total"], status["skippedEmpty"], status["completed"]), (1, 1, 0))
            self.assertIn(unittest.mock.call("c2"), speech.call_args_list)
        self.assertEqual(self.calls, [])


class DesktopBookScopeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.env = patch.dict("os.environ", {"AIREAD_DESKTOP": "1"})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.work = Workspace(Path(self.temp.name), RESOURCES)
        self.service = DesktopServer(self.work, ReadyModels())
        self.thread = threading.Thread(target=self.service.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.close)

    def close(self):
        self.service.shutdown()
        self.service.server_close()
        self.thread.join(5)
        self.work.studio.close_worker()

    def request(self, method, path, payload=None, book=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.service.server_port, timeout=5)
        headers = {"Cookie": self.service.cookie + "=" + self.service.secret,
                   "Origin": "http://" + self.service.netloc, "Content-Type": "application/json"}
        if book is not None:
            headers["X-AIRead-Book"] = book
        try:
            connection.request(method, path, json.dumps(payload) if payload is not None else None, headers)
            response = connection.getresponse()
            return response.status, json.loads(response.read())
        finally:
            connection.close()

    def test_stale_book_header_blocks_mutation_and_old_client_can_still_read(self):
        original = copy.deepcopy(self.work.studio.store)
        for method, path in [("PUT", "/api/state"), ("POST", "/api/jobs"),
                             ("POST", "/api/library/open"), ("POST", "/api/voice-review/prepare"),
                             ("POST", "/api/voice-review/confirm"), ("POST", "/desktop/batch/start")]:
            with self.subTest(path=path):
                status, body = self.request(method, path, {}, "another-book")
                self.assertEqual(status, 409)
                self.assertIn("作品已切换", body["error"])
                self.assertEqual(self.work.studio.store, original)
        status, body = self.request("GET", "/api/state")
        self.assertEqual(status, 200)
        status, body = self.request("GET", "/desktop/status")
        self.assertEqual(status, 200)
        self.assertEqual(body["books"][0]["shortId"], "draft")
        self.assertTrue(body["books"][0]["active"])
        self.assertIsNone(body["activeBook"])

    def test_stale_book_payload_cannot_start_or_stop_another_book(self):
        for path in ("/desktop/batch/start", "/desktop/batch/stop"):
            status, body = self.request("POST", path, {"bookId": "another-book"})
            self.assertEqual(status, 409)
            self.assertIn("作品已切换", body["error"])

    def test_start_transport_preserves_missing_null_and_explicit_range(self):
        selection = {"startChapterId": "ch-1", "endChapterId": "ch-2"}
        with patch.object(self.service.batch, "start") as start:
            status, _ = self.request("POST", "/desktop/batch/start", {"bookId": "draft"})
            self.assertEqual(status, 200)
            start.assert_called_once_with("draft")
            start.reset_mock()
            for value in (None, selection):
                with self.subTest(value=value):
                    status, _ = self.request("POST", "/desktop/batch/start", {"bookId": "draft", "chapterRange": value})
                    self.assertEqual(status, 200)
                    start.assert_called_once_with("draft", chapter_range=value)
                    start.reset_mock()

    def test_generation_model_transport_for_new_batch_and_recast(self):
        selection = {"startChapterId": "ch-20", "endChapterId": "ch-30"}
        payload = {"bookId": "draft", "chapterRange": selection, "generationModel": "cosyvoice3"}
        with patch.object(self.service.batch, "start") as start:
            status, _ = self.request("POST", "/desktop/batch/start", payload, "draft")
            self.assertEqual(status, 200)
            start.assert_called_once_with("draft", chapter_range=selection, generation_model="cosyvoice3")
        with patch.object(self.service.batch, "recast") as recast:
            status, _ = self.request("POST", "/desktop/batch/recast", dict(payload, roleIds=["hero"]), "draft")
            self.assertEqual(status, 200)
            recast.assert_called_once_with("draft", ["hero"], selection, generation_model="cosyvoice3")

    def test_invalid_range_http_does_not_enqueue_or_create_checkpoint(self):
        self.work.import_book("第一章\n一段台词。\n第二章\n另一段台词。".encode("utf-8"), "范围测试.txt")
        self.service.studio = self.work.studio
        key = self.work.config["active"]
        for selection in ({"startChapterId": "ch-2", "endChapterId": "ch-1"},
                          {"startChapterId": "foreign", "endChapterId": "ch-2"},
                          {"startChapterId": 1, "endChapterId": "ch-2"}):
            with self.subTest(selection=selection):
                status, body = self.request("POST", "/desktop/batch/start", {"bookId": key, "chapterRange": selection}, key)
                self.assertEqual(status, 422, body)
                self.assertFalse(self.service.batch.active)
                self.assertEqual(self.work.studio.store["jobs"], [])
        self.assertFalse((self.work.studio.data_dir / "batch.json").exists())

    def test_old_page_cannot_save_after_import_switches_to_a_new_book(self):
        _, original = self.request("GET", "/api/state")
        self.work.import_book("第一章\n新作品的台词。".encode("utf-8"), "同名书.txt")
        self.service.studio = self.work.studio
        before = copy.deepcopy(self.work.studio.store)
        status, body = self.request("PUT", "/api/state", original, "draft")
        self.assertEqual(status, 409)
        self.assertIn("作品已切换", body["error"])
        self.assertEqual(self.work.studio.store, before)
        status, body = self.request("GET", "/desktop/status")
        self.assertEqual(status, 200)
        self.assertEqual(body["activeBook"]["id"], self.work.config["active"])
        self.assertEqual(body["activeBook"]["nextChapterId"], "ch-1")
        self.assertTrue(body["books"][1]["importedAt"])


if __name__ == "__main__":
    unittest.main()
