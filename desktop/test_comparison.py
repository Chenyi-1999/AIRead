"""Serial desktop audition regressions; fixture renderer never loads model weights."""
import copy
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from desktop.comparison import CHAPTER, Comparison, MODELS, SAMPLES
from desktop.workspace import Workspace, write_json
from studio.server import APIError
from studio.tests.approved_cast import approve_cast


class ComparisonTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        env = patch.dict("os.environ", {"AIREAD_DESKTOP": "1"})
        env.start()
        self.addCleanup(env.stop)
        self.work = Workspace(root / "home", root)
        self.key = "e" * 32
        data = self.work.directory(self.key)
        data.mkdir(parents=True)
        names = ("柳玉梅", "李追远", "旁白")
        voices = [{"id": spec[1], "name": name, "voice": name + "的自然声音", "gender":"男",
                   "traits":"沉稳", "speed":1, "gain":0, "pause":180, "seed":i+1, "color":"#aaaaaa"}
                  for i, (spec, name) in enumerate(zip(SAMPLES, names))]
        lines = [{"id": spec[0], "role": spec[1], "text": name + "的一句台词。", "direction":"镇定"}
                 for spec, name in zip(SAMPLES, names)]
        write_json(data / "library-book.json", {"id":self.key, "model":"qwen3", "title":"测试书",
            "roles":voices, "chapters":[{"id":"first", "name":"第一章","text":"开头。"},
                                        {"id":CHAPTER,"name":"第三百九十章","text":"测试。","lines":lines}]})
        self.work.activate(self.key, "测试书")
        self.studio = self.work.studio
        approve_cast(self.studio, CHAPTER)
        self.studio.store["voiceApprovals"].clear()
        self.entered, self.release = threading.Event(), threading.Event()
        self.release.set()
        self.failed = None
        self.calls = []
        self.studio.renderer = self.render
        models = patch.object(self.studio, "models", return_value=[{"id":m,"available":True} for m in MODELS])
        models.start()
        self.addCleanup(models.stop)
        self.comp = Comparison(self.work, lambda model: True)
        self.addCleanup(self.cleanup)

    def cleanup(self):
        self.release.set()
        if self.comp._thread:
            self.comp._thread.join(8)
        self.studio.queue.join()
        self.studio.close_worker()

    def render(self, state, kind, line_id, directory, progress):
        self.assertEqual(kind, "line")
        self.assertEqual(sum(j["status"] in ("queued","running") for j in self.studio.store["jobs"]), 1)
        self.assertEqual(len(state["comparisonReferences"]), 1)
        self.calls.append((state["model"], line_id))
        self.entered.set()
        if not self.release.wait(6):
            raise RuntimeError("test timeout")
        if self.failed == state["model"]:
            raise RuntimeError("测试 GPU 显存错误")
        (directory/"audio.mp3").write_bytes(b"test MP3 publication")
        return {"duration":2}

    def wait(self):
        self.comp._thread.join(12)
        self.assertFalse(self.comp.active)
        return self.comp.status()

    def test_review_audition_uses_the_selected_engine_without_confirming_or_publishing(self):
        self.studio.book.chapters[CHAPTER]["model"] = "indextts25"
        self.studio.open_chapter({"chapterId": CHAPTER, "rev": self.studio.store["state"]["rev"]})
        before = self.studio.state()
        self.assertEqual(before["voiceReview"]["scriptModel"], "indextts25")
        line = before["lines"][0]
        role = next(r for r in before["voiceReview"]["roles"] if r["roleId"] == line["role"])
        self.assertEqual(role["status"], "ready")
        selection = dict(libraryId=self.key, chapterId=CHAPTER, roleId=role["roleId"],
                         sampleToken=role["sampleToken"])
        request = dict(kind="line", lineId=line["id"], modelOverride="indextts25",
                       rev=before["rev"], voiceAudition=selection)
        for invalid in ({"sampleToken": "old"}, {"roleId": "other"}, {"chapterId": "first"},
                        {"libraryId": "wrong"}):
            with self.assertRaises(APIError):
                self.studio.create_job(dict(request, voiceAudition={**selection, **invalid}))
        with self.assertRaises(APIError):
            self.studio.create_job({k: v for k, v in request.items() if k != "modelOverride"})
        first = self.studio.create_job(request)
        self.studio.queue.join()
        self.assertEqual(first, self.studio.create_job(request))
        self.assertNotEqual(first, self.studio.create_job(dict(request, modelOverride="qwen3")))
        self.studio.queue.join()
        self.assertEqual(self.calls, [("indextts25", line["id"]), ("qwen3", line["id"])])
        after = self.studio.state()
        self.assertEqual(after["preview"], before["preview"])
        self.assertEqual(after["voiceReview"], before["voiceReview"])
        self.assertFalse(self.studio.store["voiceApprovals"])
        self.assertTrue(all(job["voiceAudition"]["roleId"] == line["role"] and job["comparison"]
                            and "第001句" in job["downloadName"] for job in after["jobs"]))
        self.assertFalse(self.work.storage.output.exists())

    def test_twelve_comparisons_are_serial_distinct_and_editor_is_untouched(self):
        selection = self.comp.selection()
        self.assertEqual([row["id"] for row in selection["lines"]], [s[0] for s in SAMPLES])
        before = copy.deepcopy(self.studio.store["state"])
        self.comp.start(self.key, list(MODELS))
        s = self.wait()
        self.assertEqual((s["phase"], len(s["runs"])), ("done", len(MODELS) * len(SAMPLES)), s)
        self.assertEqual(len({row["url"] for row in s["runs"]}), len(MODELS) * len(SAMPLES))
        self.assertEqual(self.calls, [(m, spec[0]) for m in MODELS for spec in SAMPLES])
        self.assertEqual(self.studio.store["state"], before)
        self.assertEqual(self.studio.store["library"]["activeChapterId"], "first")
        self.assertIsNone(self.studio.store["preview"])
        self.assertFalse(self.studio.store["voiceApprovals"])
        self.assertEqual(Comparison(self.work, lambda _: True).status()["runs"], s["runs"])
        self.comp.start(self.key, ["cosyvoice3"])
        self.assertEqual(len(self.wait()["runs"]), len(MODELS) * len(SAMPLES))
        self.assertEqual(len(self.calls), (len(MODELS) + 1) * len(SAMPLES))

    def test_stop_finishes_one_and_missing_or_unready_never_starts(self):
        for key, models in ((self.key, []), ("other", ["qwen3"]), (self.key, ["unknown"])):
            with self.assertRaises(APIError):
                self.comp.start(key, models)
        with self.assertRaises(APIError):
            Comparison(self.work, lambda _: False).start(self.key, ["cosyvoice3"])
        self.release.clear()
        self.comp.start(self.key, ["indextts25"])
        self.assertTrue(self.entered.wait(5))
        self.comp.stop(self.key)
        self.release.set()
        s = self.wait()
        self.assertEqual(s["phase"], "stopped")
        self.assertEqual([r["status"] for r in s["runs"]], ["done","skipped","skipped"])
        marker = next((self.studio.data_dir/"voice-anchors").glob("*/qwen3.json"))
        marker.unlink()
        with self.assertRaisesRegex(APIError, "参考音"):
            self.comp.start(self.key, ["indextts25"])

    def test_audition_current_script_line_and_restore_result(self):
        state, _ = self.studio._read_chapter("first")
        line = state["lines"][0]
        selected = self.comp.selection("first", [line["id"]])
        self.assertEqual([item["text"] for item in selected["lines"]], [line["text"]])
        before = copy.deepcopy(self.studio.store["state"])
        self.comp.start(self.key, ["cosyvoice3"], chapter_id="first", line_ids=[line["id"]])
        result = self.wait()
        self.assertEqual(result["phase"], "done", result)
        self.assertEqual(result["chapterId"], "first")
        self.assertEqual(result["lineIds"], [line["id"]])
        self.assertEqual(self.calls, [("cosyvoice3", line["id"])])
        self.assertEqual(self.studio.store["state"], before)
        self.assertEqual(Comparison(self.work, lambda _: True).status()["runs"], result["runs"])

    def test_invalid_selection_does_not_queue_a_job(self):
        for line_ids in ([], ["missing"], [SAMPLES[0][0]] * 2, list(range(13))):
            with self.subTest(line_ids=line_ids), self.assertRaises(APIError):
                self.comp.start(self.key, ["cosyvoice3"], chapter_id="first", line_ids=line_ids)
        self.assertFalse(self.calls)

    def test_errors_have_no_audio_and_subset_recovers(self):
        self.failed = "indextts2"
        self.comp.start(self.key, ["indextts2","qwen3"])
        s = self.wait()
        self.assertEqual(s["phase"], "error")
        self.assertTrue(all(r["status"]=="error" and "url" not in r for r in s["runs"][:3]))
        self.assertTrue(all(r["status"]=="done" for r in s["runs"][3:]))
        self.failed = None
        self.comp.start(self.key, ["indextts2"])
        self.assertEqual(self.wait()["phase"], "done")
        (self.studio.data_dir/"jobs"/s["runs"][3]["jobId"]/"audio.mp3").unlink()
        restored = Comparison(self.work, lambda _: True).status()
        self.assertEqual(restored["phase"], "error")
        self.assertNotIn("url", restored["runs"][0])
