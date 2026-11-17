"""Casting never adopts implicitly or overwrites chapter productions."""
import copy
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from desktop import test_comparison as comparison_fixture
from desktop import test_batch as batch_fixture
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

    def test_mixed_role_models_render_serially_and_persist_independent_adoptions(self):
        ids = [role["id"] for role in self.studio.store["library"]["roles"]]
        targets = {ids[0]: "cosyvoice3", ids[1]: "indextts25"}
        self.cast.model_ready = lambda model: model in targets.values()
        self.cast.start(self.key, "qwen3", role_ids=ids[:2], role_models=targets)
        state = self.wait()
        self.assertEqual(state["phase"], "done", state)
        rows = state["candidates"]
        self.assertEqual({row["roleId"]: row["model"] for row in rows}, targets)
        self.assertEqual(self.calls, [(targets[row["roleId"]], row["lineId"]) for row in rows])
        self.assertEqual(role_bindings(self.studio.data_dir), {})
        self.cast.adopt(self.key, [row["id"] for row in rows])
        self.cast = VoiceCast(self.work, lambda model: True)
        bindings = self.cast.status()["adoptions"]
        self.assertEqual({role: value["model"] for role, value in bindings.items()}, targets)
        self.assertNotIn(ids[2], bindings)

    def test_role_model_selection_filters_candidates_and_missing_roles_individually(self):
        ids = [role["id"] for role in self.studio.store["library"]["roles"]]
        self.trial()
        targets = {ids[0]: "indextts25", ids[1]: "voxcpm1"}
        selected = self.cast.selection(self.key, model="cosyvoice3", role_models=targets)
        self.assertEqual(selected["roleModels"], targets)
        self.assertEqual({row["id"]: row["model"] for row in selected["roles"]}, targets)
        self.assertTrue(all(row["candidate"] is None and row["needsTrial"] for row in selected["roles"]))
        self.cast.start(self.key, "cosyvoice3", role_models=targets)
        self.assertEqual(self.wait()["phase"], "done")
        self.assertEqual(len(self.calls), 5)
        self.assertEqual(self.cast.selection(self.key, model="cosyvoice3", role_models=targets)["roles"], [])
        targets[ids[0]] = "cosyvoice3"
        selected = self.cast.selection(self.key, model="cosyvoice3", role_models=targets, only_missing=False)
        self.assertEqual({row["id"]: row["candidate"]["model"] for row in selected["roles"]},
                         {ids[0]: "cosyvoice3", ids[1]: "voxcpm1", ids[2]: "cosyvoice3"})

    def test_mixed_role_model_resume_keeps_completed_roles_and_original_targets(self):
        ids = [role["id"] for role in self.studio.store["library"]["roles"]]
        targets = {ids[0]: "indextts25", ids[1]: "cosyvoice3"}
        self.release.clear()
        self.cast.start(self.key, role_ids=ids[:2], role_models=targets)
        self.assertTrue(self.entered.wait(5))
        self.cast.stop(self.key)
        self.release.set()
        self.assertEqual(self.wait()["phase"], "stopped")
        self.cast = VoiceCast(self.work, lambda model: True)
        self.cast.resume(self.key)
        state = self.wait()
        self.assertEqual(state["phase"], "done")
        self.assertEqual(len(self.calls), 2)
        self.assertEqual({row["roleId"]: row["model"] for row in state["candidates"]}, targets)

    def test_invalid_or_unavailable_role_models_never_create_jobs_or_adoptions(self):
        role = self.studio.store["library"]["roles"][0]["id"]
        invalid = ([], "cosyvoice3", {"foreign-role": "cosyvoice3"},
                   {role: "missing-model"}, {role: None}, {role: ["cosyvoice3"]})
        for targets in invalid:
            with self.subTest(role_models=targets), self.assertRaises(APIError):
                self.cast.start(self.key, "cosyvoice3", role_models=targets)
        with self.assertRaises(APIError):
            self.cast.start(self.key, role_models={role: "cosyvoice3"})
        self.cast.model_ready = lambda model: False
        with self.assertRaises(APIError):
            self.cast.start(self.key, role_ids=[role], role_models={role: "cosyvoice3"})
        self.assertEqual(self.calls, [])
        self.assertEqual(self.studio.store["jobs"], [])
        self.assertEqual(role_bindings(self.studio.data_dir), {})
        self.assertFalse((self.studio.data_dir / "voice-cast.json").exists())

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


class VoiceCastTransportTests(unittest.TestCase):
    setUp = batch_fixture.DesktopBookScopeTests.setUp
    close = batch_fixture.DesktopBookScopeTests.close
    request = batch_fixture.DesktopBookScopeTests.request

    def test_selection_and_start_forward_per_role_model_overrides(self):
        targets = {"narrator": "cosyvoice3", "hero": "voxcpm1"}
        payload = {"bookId": "draft", "model": "qwen3", "roleModels": targets,
                   "roleIds": ["narrator", "hero"], "onlyMissing": False}
        for action in ("select", "start"):
            method = "selection" if action == "select" else action
            with self.subTest(action=action), patch.object(self.service.voice_cast, method,
                    return_value={"roles": []}) as operation:
                status, body = self.request("POST", "/desktop/voice-cast/" + action, payload)
                self.assertEqual(status, 200, body)
                operation.assert_called_once_with("draft", chapter_range=None,
                    role_ids=payload["roleIds"], only_missing=False, samples=None,
                    reference_ids=None, model="qwen3", role_models=targets)


if __name__ == "__main__":
    unittest.main()
