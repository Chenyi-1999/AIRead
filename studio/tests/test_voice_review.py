"""Voice approval regressions use isolated books and loopback HTTP only."""
import copy
import hashlib
import http.client
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from studio import engine
from studio.server import APIError, Server, Studio


def role(index):
    return {"id": "r" + str(index), "name": "角色" + str(index), "voice": "声线" + str(index),
            "traits": "平静", "gender": "male", "seed": index, "speed": 1,
            "gain": 0, "pause": 200, "color": "#aaa"}


class VoiceReviewTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.roles = [role(index) for index in range(9)]
        manifest = {"id": "review-book", "title": "测试书", "model": "qwen3", "roles": self.roles,
                    "chapters": [{"id": "c100", "name": "第100章", "text": "原文", "lines": self.lines(7)},
                                 {"id": "c101", "name": "第101章", "text": "原文", "lines": self.lines(8)}]}
        (self.root / "library-book.json").write_text(json.dumps(manifest), encoding="utf-8")
        for item in self.roles:
            (self.root / (item["id"] + ".wav")).write_bytes(b"sample-" + item["id"].encode())
        self.addCleanup(patch.stopall)
        patch("studio.engine.voice_sample_details", side_effect=self.details).start()
        patch.object(Studio, "models", return_value=[{"id": "qwen3", "available": True}]).start()
        self.studio = Studio(self.root, self.root, start_worker=False, desktop_mode=False)
        self.open("c100")

    @staticmethod
    def lines(count):
        return [{"id": "l" + str(index), "role": "r" + str(index),
                 "text": "这是试验台词。", "direction": ""} for index in range(count)]

    @staticmethod
    def details(item, model, *, data_dir):
        path = Path(data_dir) / (item["id"] + ".wav")
        if not path.is_file():
            return None
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        return {"identity": engine._identity(item)[0], "referenceSha256": digest,
                "sampleSha256": digest, "samplePath": path, "sampleText": "试听原文"}

    def open(self, chapter_id):
        return self.studio.open_chapter({"rev": self.studio.store["state"]["rev"], "chapterId": chapter_id})

    def confirm(self, rows=None, chapter_id=None):
        rows = rows if rows is not None else self.studio.voice_review(chapter_id)["roles"]
        for row in rows:
            payload = {"rev": self.studio.store["state"]["rev"], "roleId": row["roleId"],
                       "sampleToken": row["sampleToken"]}
            if chapter_id:
                payload["chapterId"] = chapter_id
            self.studio.confirm_voice(payload)

    def chapter_job(self, **kwargs):
        return self.studio.create_job({"kind": "chapter", "rev": self.studio.store["state"]["rev"]}, **kwargs)

    @staticmethod
    def render(state, kind, line_id, directory, progress):
        (directory / "audio.mp3").write_bytes(b"chapter")
        return {"duration": 2}

    def test_seven_voices_reused_and_only_eighth_requires_confirmation(self):
        first = self.studio.voice_review()
        self.assertEqual(first["pendingCount"], 7)
        self.assertTrue(all(row["status"] == "ready" for row in first["roles"]))
        with self.assertRaises(APIError) as failure:
            self.chapter_job()
        self.assertEqual(failure.exception.status, 409)
        self.assertEqual(failure.exception.voice_review["pendingCount"], 7)
        self.assertEqual(self.studio.store["jobs"], [])
        self.confirm()
        self.chapter_job()
        self.open("c101")
        review = self.studio.voice_review()
        self.assertEqual(review["pendingCount"], 1)
        self.assertEqual([row["roleId"] for row in review["roles"] if row["status"] != "confirmed"], ["r7"])
        self.confirm([review["roles"][-1]])
        self.chapter_job()
        restarted = Studio(self.root, self.root, start_worker=False, desktop_mode=False)
        self.assertEqual(restarted.voice_review()["pendingCount"], 0)
        self.assertEqual(len(restarted.store["voiceApprovals"]), 8)

    def test_line_generation_requires_only_its_real_speaker(self):
        row = self.studio.voice_review()["roles"][0]
        self.confirm([row])
        ticket = self.studio.create_job({"kind": "line", "lineId": "l0", "rev": self.studio.state()["rev"]})
        self.assertTrue(ticket["id"])
        with self.assertRaises(APIError) as failure:
            self.studio.create_job({"kind": "line", "lineId": "l1", "rev": self.studio.state()["rev"]})
        self.assertEqual([row["roleId"] for row in failure.exception.voice_review["roles"]], ["r1"])

    def test_silent_and_unused_roles_do_not_require_confirmation(self):
        state = self.studio.state()
        state["lines"] = [{"id": "silence", "role": "r8", "text": "……", "direction": ""}, state["lines"][0]]
        self.studio.put_state(state)
        self.assertEqual([row["roleId"] for row in self.studio.voice_review()["roles"]], ["r0"])
        self.confirm()
        self.chapter_job()

    def test_replaced_reference_and_changed_profile_need_fresh_confirmation(self):
        row = self.studio.voice_review()["roles"][0]
        self.confirm([row])
        (self.root / "r0.wav").write_bytes(b"a new reference")
        with self.assertRaises(APIError):
            self.confirm([row])
        self.assertEqual(self.studio.voice_review()["roles"][0]["status"], "ready")
        self.confirm([self.studio.voice_review()["roles"][0]])
        state = self.studio.state()
        state["roles"][0]["seed"] += 1
        self.studio.put_state(state)
        self.assertEqual(self.studio.voice_review()["roles"][0]["status"], "ready")

    def test_mix_and_script_changes_preserve_approved_voice(self):
        self.confirm()
        state = self.studio.state()
        state["roles"][0].update(gain=2, speed=1.1, pause=400, color="#fff")
        state["lines"][0]["text"] = "新的对白。"
        self.studio.put_state(state)
        self.assertEqual(self.studio.voice_review()["pendingCount"], 0)

    def test_confirm_is_idempotent_and_save_failure_rolls_back(self):
        row = self.studio.voice_review()["roles"][0]
        with patch.object(self.studio, "_save", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.confirm([row])
        self.assertEqual(self.studio.store["voiceApprovals"], {})
        self.confirm([row])
        with patch.object(self.studio, "_save") as save:
            self.confirm([row])
            save.assert_not_called()

    def bulk_request(self, rows=None):
        review = self.studio.voice_review()
        return {"rev": self.studio.store["state"]["rev"], "libraryId": review["libraryId"],
                "chapterId": review["chapterId"], "samples": [
                    {"roleId": row["roleId"], "sampleToken": row["sampleToken"]}
                    for row in (review["roles"] if rows is None else rows)]}

    def test_confirm_all_is_one_durable_change_and_reuses_across_chapters(self):
        request = self.bulk_request()
        with patch.object(self.studio, "_save", wraps=self.studio._save) as save:
            self.studio.confirm_voice(request)
            self.assertEqual(save.call_count, 1)
            self.studio.confirm_voice(request)
            self.assertEqual(save.call_count, 1)
        self.assertEqual(self.studio.voice_review()["pendingCount"], 0)
        self.open("c101")
        self.assertEqual(self.studio.voice_review()["pendingCount"], 1)

    def test_confirm_all_rejects_a_stale_or_missing_voice_atomically(self):
        request = self.bulk_request()
        (self.root / "r6.wav").write_bytes(b"replaced reference")
        with self.assertRaises(APIError) as caught:
            self.studio.confirm_voice(request)
        self.assertEqual(caught.exception.status, 409)
        self.assertEqual(self.studio.store["voiceApprovals"], {})
        (self.root / "r6.wav").unlink()
        with self.assertRaises(APIError):
            self.studio.confirm_voice(self.bulk_request())
        self.assertEqual(self.studio.store["voiceApprovals"], {})

    def test_confirm_all_rolls_back_and_rejects_another_book(self):
        request = self.bulk_request()
        with patch.object(self.studio, "_save", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.studio.confirm_voice(request)
        self.assertEqual(self.studio.store["voiceApprovals"], {})
        with self.assertRaises(APIError) as caught:
            self.studio.confirm_voice(dict(request, libraryId="another-book"))
        self.assertEqual(caught.exception.status, 409)
        self.assertEqual(self.studio.store["voiceApprovals"], {})

    def test_confirm_ready_subset_leaves_unprepared_voice_pending(self):
        (self.root / "r6.wav").unlink()
        review = self.studio.voice_review()
        self.studio.confirm_voice(self.bulk_request([row for row in review["roles"] if row["status"] == "ready"]))
        self.assertEqual(self.studio.voice_review()["pendingCount"], 1)
        with self.assertRaises(APIError):
            self.chapter_job()

    def test_concurrent_confirmations_preserve_every_approved_role(self):
        rows = self.studio.voice_review()["roles"]
        failures = []
        def confirm(row):
            try:
                self.confirm([row])
            except Exception as exc:
                failures.append(exc)
        threads = [threading.Thread(target=confirm, args=(row,)) for row in rows]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(5)
        self.assertEqual(failures, [])
        self.assertTrue(all(not thread.is_alive() for thread in threads))
        restarted = Studio(self.root, self.root, start_worker=False, desktop_mode=False)
        self.assertEqual(restarted.voice_review()["pendingCount"], 0)

    def test_reference_transcript_change_requires_reconfirmation(self):
        row = self.studio.voice_review()["roles"][0]
        self.confirm([row])
        original = self.details
        def changed(item, model, *, data_dir):
            details = original(item, model, data_dir=data_dir)
            details["sampleText"] = "修正参考转写。"
            return details
        with patch("studio.engine.voice_sample_details", side_effect=changed):
            self.assertEqual(self.studio.voice_review()["roles"][0]["status"], "ready")
            with self.assertRaises(APIError):
                self.confirm([row])

    def test_selected_model_change_requires_reconfirmation(self):
        self.confirm()
        state = self.studio.state()
        state["model"] = "q8"
        self.studio.put_state(state)
        self.assertEqual(self.studio.voice_review()["pendingCount"], 7)

    def test_same_named_new_draft_source_cannot_inherit_old_approvals(self):
        other = self.root / "draft"
        other.mkdir()
        (other / "r0.wav").write_bytes(b"same voice reference")
        studio = Studio(other, other, start_worker=False, desktop_mode=False)
        state = studio.state()
        state.update(title="同名书", model="qwen3", roles=[self.roles[0]], lines=self.lines(1),
                     draftSourceId="a" * 64)
        studio.put_state(state)
        row = studio.voice_review()["roles"][0]
        studio.confirm_voice({"rev": studio.state()["rev"], "roleId": "r0", "sampleToken": row["sampleToken"]})
        state = studio.state()
        state["title"] = "修改书名"
        state.pop("draftSourceId")
        studio.put_state(state)
        self.assertEqual(studio.voice_review()["pendingCount"], 0)
        self.assertEqual(studio.state()["draftSourceId"], "a" * 64)
        state = studio.state()
        state.update(title="同名书", draftSourceId="b" * 64)
        studio.put_state(state)
        self.assertEqual(studio.voice_review()["pendingCount"], 1)

    def test_failed_sample_preparation_can_retry_without_formal_audio(self):
        (self.root / "r0.wav").unlink()
        payload = {"rev": self.studio.state()["rev"]}
        first = self.studio.prepare_voices(payload)
        with patch("studio.engine.prepare_voice_sample", side_effect=RuntimeError("sample failed")):
            self.studio._render(first["id"])
        self.assertEqual(self.studio.store["jobs"][-1]["status"], "failed")
        second = self.studio.prepare_voices(payload)
        self.assertNotEqual(first["id"], second["id"])
        self.assertFalse((self.root / "jobs" / first["id"] / "audio.mp3").exists())

    def test_review_audio_resolves_only_the_requested_role_and_rejects_old_token(self):
        row = self.studio.voice_review()["roles"][-1]
        with patch("studio.engine.voice_sample_details", side_effect=self.details) as details:
            target = self.studio.review_audio(row["sampleUrl"])
            self.assertEqual(target, self.root / "r6.wav")
            self.assertEqual(details.call_count, 1)
        (self.root / "r6.wav").write_bytes(b"replaced sample")
        with self.assertRaises(APIError):
            self.studio.review_audio(row["sampleUrl"])

    def test_missing_sample_and_separate_workspace_never_inherit_approval(self):
        self.confirm()
        (self.root / "r0.wav").unlink()
        self.assertEqual(self.studio.voice_review()["roles"][0]["status"], "missing")
        other = self.root / "another"
        other.mkdir()
        (other / "r0.wav").write_bytes(b"different book")
        studio = Studio(other, other, start_worker=False, desktop_mode=False)
        state = studio.state()
        state.update(title="另一本书", model="qwen3", roles=[self.roles[0]], lines=self.lines(1))
        studio.put_state(state)
        self.assertEqual(studio.voice_review()["roles"][0]["status"], "ready")
        self.assertEqual(studio.store["voiceApprovals"], {})

    def test_target_chapter_batch_checks_its_new_role_without_switching_editor(self):
        self.confirm()
        self.studio.desktop_mode = True
        with self.assertRaises(APIError) as failure:
            self.chapter_job(target_chapter_id="c101")
        self.assertEqual(failure.exception.voice_review["chapterId"], "c101")
        self.assertEqual(failure.exception.voice_review["pendingCount"], 1)
        self.assertEqual(self.studio.store["library"]["activeChapterId"], "c100")
        self.assertNotIn("c101", self.studio.store["library"]["chapters"])
        self.confirm([failure.exception.voice_review["roles"][-1]], "c101")
        self.chapter_job(target_chapter_id="c101")
        self.assertEqual(self.studio.store["library"]["activeChapterId"], "c100")

    def test_queued_render_revalidates_reference_before_formal_synthesis(self):
        self.confirm()
        ticket = self.chapter_job()
        (self.root / "r0.wav").write_bytes(b"changed while queued")
        with patch.object(self.studio, "renderer", side_effect=self.render) as render:
            self.studio._render(ticket["id"])
            render.assert_not_called()
        job = self.studio.store["jobs"][-1]
        self.assertEqual(job["status"], "failed")
        self.assertIn("角色0", job["error"])
        self.assertFalse((self.root / "jobs" / ticket["id"] / "audio.mp3").exists())

    def test_prepare_uses_one_queue_and_retries_failed_samples_without_approving(self):
        (self.root / "r0.wav").unlink()
        request = {"rev": self.studio.state()["rev"]}
        first = self.studio.prepare_voices(request)
        second = self.studio.prepare_voices(request)
        self.assertEqual(first["id"], second["id"])
        self.assertEqual(self.studio.store["jobs"][-1]["kind"], "voices")
        self.assertEqual(len(self.studio.store["jobs"]), 1)

        def prepare(item, model, directory, progress, backend=None):
            (self.root / (item["id"] + ".wav")).write_bytes(b"new voice")

        with patch("studio.engine.prepare_voice_sample", side_effect=prepare) as sample:
            self.studio._render(first["id"])
            sample.assert_called_once()
        job = self.studio.store["jobs"][-1]
        self.assertEqual(job["status"], "done")
        self.assertNotIn("url", job)
        self.assertFalse((self.root / "jobs" / first["id"] / "audio.mp3").exists())
        self.assertEqual(self.studio.voice_review()["roles"][0]["status"], "ready")
        self.assertEqual(self.studio.store["voiceApprovals"], {})

    def test_legacy_store_gains_review_metadata_without_losing_state_or_audio(self):
        store = copy.deepcopy(self.studio.store)
        store.pop("voiceApprovals")
        store.pop("voiceReviewBookId")
        store["jobs"] = [{"id": "a" * 32, "kind": "chapter", "status": "done", "url": "/audio/old.mp3"}]
        self.studio.store_path.write_text(json.dumps(store), encoding="utf-8")
        restarted = Studio(self.root, self.root, start_worker=False, desktop_mode=False)
        self.assertEqual(restarted.store["state"], store["state"])
        self.assertEqual(restarted.store["jobs"], store["jobs"])
        self.assertEqual(restarted.voice_review()["pendingCount"], 7)

    def test_http_review_error_confirmation_and_range_audio(self):
        server = Server(("127.0.0.1", 0), self.studio)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
        self.addCleanup(connection.close)
        connection.request("POST", "/api/jobs", json.dumps({"kind": "chapter", "rev": self.studio.state()["rev"]}),
                           {"Content-Type": "application/json"})
        response = connection.getresponse()
        payload = json.loads(response.read())
        self.assertEqual(response.status, 409)
        self.assertEqual(payload["voiceReview"]["pendingCount"], 7)
        row = payload["voiceReview"]["roles"][0]
        connection.request("GET", row["sampleUrl"], headers={"Range": "bytes=0-3"})
        response = connection.getresponse()
        self.assertEqual(response.status, 206)
        self.assertEqual(response.read(), b"samp")
        connection.request("POST", "/api/voice-review/confirm", json.dumps({
            "rev": self.studio.state()["rev"], "roleId": row["roleId"], "sampleToken": row["sampleToken"]}),
            {"Content-Type": "application/json"})
        response = connection.getresponse()
        self.assertEqual(response.status, 200)
        self.assertEqual(json.loads(response.read())["voiceReview"]["roles"][0]["status"], "confirmed")
        connection.request("POST", "/api/voice-review/confirm", json.dumps(self.bulk_request()),
                           {"Content-Type": "application/json"})
        response = connection.getresponse()
        self.assertEqual(response.status, 200)
        self.assertEqual(json.loads(response.read())["voiceReview"]["pendingCount"], 0)


if __name__ == "__main__":
    unittest.main()
