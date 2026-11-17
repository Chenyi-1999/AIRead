"""Casting never adopts implicitly or overwrites chapter productions."""
import copy
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from desktop import test_comparison as comparison_fixture
from desktop.voice_cast import VoiceCast, role_bindings
from studio.server import APIError


class VoiceCastTests(unittest.TestCase):
    render = comparison_fixture.ComparisonTests.render

    def setUp(self):
        comparison_fixture.ComparisonTests.setUp(self)
        self.cast = VoiceCast(self.work, lambda model: True)

    def cleanup(self):
        self.release.set()
        if hasattr(self, "cast") and self.cast._thread:
            self.cast._thread.join(10)
        comparison_fixture.ComparisonTests.cleanup(self)

    def wait(self):
        self.cast._thread.join(12)
        self.assertFalse(self.cast.active)
        return self.cast.status()

    def trial(self, **kwargs):
        self.cast.start(self.key, "cosyvoice3", **kwargs)
        return self.wait()

    def test_all_roles_serial_and_adoption_is_explicit_reversible(self):
        before = copy.deepcopy(self.studio.store["state"])
        rows = self.trial()["candidates"]
        self.assertEqual(len(rows), 3)
        self.assertTrue(all(r["status"] == "done" for r in rows))
        self.assertEqual(role_bindings(self.studio.data_dir), {})
        self.assertEqual(self.studio.store["state"], before)
        self.assertEqual(len({r["jobId"] for r in rows}), 3)
        self.cast.adopt(self.key, [r["id"] for r in rows])
        bindings = role_bindings(self.studio.data_dir)
        self.assertEqual(set(bindings), {r["roleId"] for r in rows})
        self.assertTrue(all(r["model"] == "cosyvoice3" for r in bindings.values()))
        role = rows[0]["roleId"]
        historical = bindings[role]["versionId"]
        self.cast.rollback(self.key, role)
        self.assertNotIn(role, role_bindings(self.studio.data_dir))
        self.cast.rollback(self.key, role, historical)
        self.assertEqual(role_bindings(self.studio.data_dir)[role]["candidateId"], rows[0]["id"])

    def test_missing_only_range_and_manual_sample_validation(self):
        one = self.studio.store["library"]["roles"][0]["id"]
        self.trial(role_ids=[one])
        remaining = self.cast.selection(self.key, model="cosyvoice3")["roles"]
        self.assertEqual(len(remaining), 2)
        self.assertNotIn(one, {r["id"] for r in remaining})
        all_roles = self.cast.selection(self.key, only_missing=False, model="cosyvoice3")["roles"]
        self.assertEqual(len(all_roles), 3)
        with self.assertRaises(APIError):
            self.cast.selection(self.key, samples={one: {"chapterId": "first", "lineId": "other"}})
        with self.assertRaises(APIError):
            self.cast.selection(self.key, role_ids=["foreign-role"])
        with self.assertRaises(APIError):
            self.cast.selection("different-book")

    def test_failed_role_does_not_mutate_existing_adoption_and_can_resume(self):
        self.trial()
        first = self.cast.status()["candidates"][0]
        self.cast.adopt(self.key, [first["id"]])
        old = role_bindings(self.studio.data_dir)
        self.failed = "cosyvoice3"
        self.trial(only_missing=False)
        self.assertEqual(role_bindings(self.studio.data_dir), old)
        self.assertEqual(self.cast.status()["phase"], "error")
        self.failed = None
        self.cast.resume(self.key)
        state = self.wait()
        self.assertEqual(state["phase"], "done")
        self.assertEqual(role_bindings(self.studio.data_dir), old)

    def test_stop_then_restart_preserves_finished_roles_and_resumes(self):
        self.release.clear()
        self.cast.start(self.key, "cosyvoice3")
        self.assertTrue(self.entered.wait(5))
        self.cast.stop(self.key)
        self.release.set()
        state = self.wait()
        self.assertEqual(state["phase"], "stopped")
        self.assertEqual(sum(r["status"] == "done" for r in state["candidates"]), 1)
        self.cast = VoiceCast(self.work, lambda model: True)
        self.assertEqual(self.cast.status()["phase"], "stopped")
        self.cast.resume(self.key)
        self.assertEqual(self.wait()["phase"], "done")
        self.assertEqual(len(self.calls), 3)

    def test_failed_commit_does_not_adopt_and_missing_audio_rejected(self):
        self.trial()
        row = self.cast.status()["candidates"][0]
        with patch("desktop.voice_cast.write_json", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.cast.adopt(self.key, [row["id"]])
        self.assertEqual(role_bindings(self.studio.data_dir), {})
        (self.studio.data_dir / "jobs" / row["jobId"] / "audio.mp3").unlink()
        with self.assertRaises(APIError):
            self.cast.adopt(self.key, [row["id"]])
        self.assertEqual(role_bindings(self.studio.data_dir), {})

    def test_changed_representative_line_cannot_be_adopted(self):
        row = self.trial()["candidates"][0]
        original = self.studio._read_chapter
        def changed(chapter_id):
            state, unassigned = original(chapter_id)
            state = copy.deepcopy(state)
            next(line for line in state["lines"] if line["id"] == row["lineId"])["text"] += "已修改。"
            return state, unassigned
        with patch.object(self.studio, "_read_chapter", side_effect=changed), self.assertRaises(APIError):
            self.cast.adopt(self.key, [row["id"]])
        self.assertEqual(role_bindings(self.studio.data_dir), {})

    def test_workbench_audition_reuses_the_adopted_custom_reference(self):
        chapter = comparison_fixture.CHAPTER
        line_id, role, _ = comparison_fixture.SAMPLES[0]
        ref = "a" * 64
        module = SimpleNamespace(get_reference=lambda *args: (Path("unused.wav"), "参考原文。", "b" * 64))
        with patch.dict("sys.modules", {"desktop.cast_reference": module}), \
                patch.object(self.studio, "_voice_details", return_value=None):
            row, = self.trial(role_ids=[role], reference_ids={role: ref})["candidates"]
            self.cast.adopt(self.key, [row["id"]])
            self.comp.start(self.key, ["voxcpm1"], chapter_id=chapter, line_ids=[line_id])
            self.comp._thread.join(12)
            self.assertFalse(self.comp.active)
            result, = self.comp.status()["runs"]
            self.assertEqual(result["status"], "done", result)
            snapshot = self.studio.store["jobs"][-1]["snapshot"]
            self.assertEqual(snapshot["roleBindings"][role]["referenceId"], ref)
            self.assertEqual(snapshot["model"], "voxcpm1")

    def test_restarted_unfinished_journal_and_corrupt_file_are_preserved(self):
        self.trial()
        path = self.studio.data_dir / "voice-cast.json"
        saved = json.loads(path.read_text(encoding="utf-8"))
        row = saved["candidates"][0]
        row.update(status="running")
        saved["phase"] = "running"
        path.write_text(json.dumps(saved), encoding="utf-8")
        restored = VoiceCast(self.work, lambda model: True)
        self.assertEqual(restored.status()["phase"], "stopped")
        self.assertEqual(restored.status()["candidates"][0]["status"], "done")
        path.write_bytes(b"damaged")
        with self.assertRaises(APIError):
            VoiceCast(self.work, lambda model: True).status()
        self.assertEqual(path.read_bytes(), b"damaged")

    def test_custom_reference_selection_does_not_require_original_anchor(self):
        role = self.studio.store["library"]["roles"][0]["id"]
        reference = "a" * 64
        module = SimpleNamespace(get_reference=lambda *args: (Path("unused.wav"), "准确参考文本", "b" * 64))
        with patch.dict("sys.modules", {"desktop.cast_reference": module}), \
                patch.object(self.studio, "_voice_details", return_value=None):
            selected = self.cast.selection(self.key, role_ids=[role], reference_ids={role: reference})
        row, = selected["roles"]
        self.assertTrue(row["ready"])
        self.assertEqual(row["referenceId"], reference)
        self.assertEqual(role_bindings(self.studio.data_dir), {})


if __name__ == "__main__":
    unittest.main()
