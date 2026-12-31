import hashlib
import io
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

try:
    from . import model_manager as mm
except ImportError:
    import model_manager as mm


class Response(io.BytesIO):
    def __init__(self, content, status=200, headers=None, url="https://cdn-lfs-cn-1.modelscope.cn/file"):
        super().__init__(content)
        self.status = status
        self.headers = headers or {"Content-Length": str(len(content))}
        self.url = url

    def geturl(self):
        return self.url


class DiskTurns(unittest.TestCase):
    def test_waiting_file_cancels_without_blocking_other_volume_or_next_reader(self):
        volume, other = object(), object()
        cancel, entered = threading.Event(), threading.Event()
        order, states = [], []
        def check():
            if cancel.is_set():
                raise mm._Cancelled()
        def wait(blocked):
            states.append(blocked)
            if blocked:
                entered.set()
        def background():
            try:
                with mm._disk_turn(volume, check, wait):
                    order.append("unexpected")
            except mm._Cancelled:
                order.append("cancelled")
        with mm._disk_turn(volume, lambda: None, lambda _: None):
            worker = threading.Thread(target=background, daemon=True)
            worker.start()
            self.assertTrue(entered.wait(2))
            with mm._disk_turn(other, lambda: None, lambda _: None):
                order.append("different volume")
            cancel.set()
            worker.join(2)
            self.assertFalse(worker.is_alive())
        with mm._disk_turn(volume, lambda: None, lambda _: None):
            order.append("last")
        self.assertEqual(order, ["different volume", "cancelled", "last"])
        self.assertEqual(states, [True, False])
        self.assertNotIn(volume, mm._read_queues)

    def test_interrupted_owner_releases_turn_and_no_status_under_locks(self):
        volume = object()
        waiting, events = threading.Event(), []
        def update(blocked):
            events.append(blocked)
            if blocked:
                waiting.set()
        def background():
            with mm._disk_turn(volume, lambda: None, update):
                events.append("read")
        with self.assertRaises(OSError):
            with mm._disk_turn(volume, lambda: None, lambda _: None):
                worker = threading.Thread(target=background, daemon=True)
                worker.start()
                self.assertTrue(waiting.wait(2))
                raise OSError("disk error")
        worker.join(2)
        self.assertEqual(events, [True, False, "read"])
        self.assertNotIn(volume, mm._read_queues)


class ModelTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.directory = self.root / "models"
        self.content = b"GGUF" + bytes(range(256)) * 4
        self.name = "test-model.gguf"
        self.manifest = self.root / "manifest.json"
        self.data = {"version": 1, "files": [{
            "name": self.name, "size": len(self.content),
            "sha256": hashlib.sha256(self.content).hexdigest(),
            "urls": ["https://modelscope.cn/models/test/repo/resolve/revision/" + self.name]}]}
        self.write_manifest()

    def tearDown(self):
        self.temp.cleanup()

    def write_manifest(self):
        self.manifest.write_text(json.dumps(self.data), encoding="utf-8")

    def models(self):
        models = mm.Models(self.directory, self.manifest)
        self.wait(models)
        return models

    def wait(self, models):
        if models._thread:
            models._thread.join(5)
            self.assertFalse(models._thread.is_alive(), "worker did not finish")
        return models.status()

    def start_with(self, models, responder):
        class Opener:
            def open(self, request, timeout):
                return responder(request)
        with patch.object(mm, "build_opener", return_value=Opener()):
            self.assertTrue(models.start())
            return self.wait(models)

    def test_download_publishes_only_verified_file(self):
        models = self.models()
        self.assertEqual(models.status()["phase"], "missing")
        def respond(req):
            self.assertFalse((self.directory / self.name).exists())
            return Response(self.content)
        status = self.start_with(models, respond)
        self.assertEqual(status["phase"], "ready", status)
        self.assertEqual(status["progress"], 1)
        self.assertTrue(status["files"][0]["verified"])
        self.assertEqual((self.directory / self.name).read_bytes(), self.content)
        self.assertFalse((self.directory / (self.name + ".part")).exists())

    def test_resume_after_restart_uses_exact_range(self):
        self.directory.mkdir()
        (self.directory / (self.name + ".part")).write_bytes(self.content[:111])
        models = self.models()
        def respond(req):
            self.assertEqual(req.get_header("Range"), "bytes=111-")
            return Response(self.content[111:], 206, {"Content-Range": f"bytes 111-{len(self.content)-1}/{len(self.content)}"})
        self.assertTrue(self.start_with(models, respond)["ready"])

    def test_large_files_use_bounded_ranges_and_verify_final_hash(self):
        self.content = b"GGUF" + b"a" * (8 * 1024 * 1024 + 17)
        self.data["files"][0].update(size=len(self.content), sha256=hashlib.sha256(self.content).hexdigest())
        self.write_manifest()
        models = self.models()
        calls = []
        def respond(req):
            start, end = map(int, req.get_header("Range")[6:].split("-"))
            self.assertLessEqual(end - start + 1, 8 * 1024 * 1024)
            calls.append((start, end))
            return Response(self.content[start:end+1], 206, {"Content-Range": f"bytes {start}-{end}/{len(self.content)}"})
        self.assertTrue(self.start_with(models, respond)["ready"])
        self.assertEqual(calls, [(0, 8388607), (8388608, len(self.content)-1)])

    def test_ignored_range_restarts_instead_of_appending(self):
        self.directory.mkdir()
        (self.directory / (self.name + ".part")).write_bytes(b"incorrect prefix")
        models = self.models()
        self.assertTrue(self.start_with(models, lambda req: Response(self.content))["ready"])

    def test_wrong_content_range_preserves_partial(self):
        self.directory.mkdir()
        part = self.directory / (self.name + ".part")
        part.write_bytes(self.content[:111])
        models = self.models()
        result = self.start_with(models, lambda req: Response(self.content[111:], 206, {"Content-Range": f"bytes 110-{len(self.content)-1}/{len(self.content)}"}))
        self.assertEqual(result["phase"], "error")
        self.assertIn("续传范围", result["error"])
        self.assertEqual(part.read_bytes(), self.content[:111])

    def test_hash_failure_preserves_existing_file_and_removes_bad_partial(self):
        self.directory.mkdir()
        final = self.directory / self.name
        final.write_bytes(b"existing corrupt file")
        models = self.models()
        result = self.start_with(models, lambda req: Response(b"x" * len(self.content)))
        self.assertEqual(result["phase"], "error")
        self.assertIn("SHA-256", result["error"])
        self.assertEqual(final.read_bytes(), b"existing corrupt file")
        self.assertFalse((self.directory / (self.name + ".part")).exists())

    def test_completed_partial_is_verified_and_promoted_without_network(self):
        self.directory.mkdir()
        (self.directory / (self.name + ".part")).write_bytes(self.content)
        models = self.models()
        self.assertTrue(self.start_with(models, lambda req: self.fail("unexpected network"))["ready"])

    def test_truncated_response_retries_from_written_offset(self):
        models = self.models()
        calls = []
        def respond(req):
            calls.append(req.get_header("Range"))
            if len(calls) == 1:
                return Response(self.content[:111], headers={"Content-Length": str(len(self.content))})
            return Response(self.content[111:], 206, {"Content-Range": f"bytes 111-{len(self.content)-1}/{len(self.content)}"})
        self.assertTrue(self.start_with(models, respond)["ready"])
        self.assertEqual(calls, [None, "bytes=111-"])

    def test_cancel_retains_partial_and_restart_finishes(self):
        models = self.models()
        class CancelResponse(Response):
            def read(inner, size=-1):
                content = super().read(111)
                models.cancel()
                return content
        result = self.start_with(models, lambda req: CancelResponse(self.content))
        self.assertEqual(result["phase"], "cancelled")
        self.assertFalse((self.directory / self.name).exists())
        self.assertEqual((self.directory / (self.name + ".part")).stat().st_size, 111)
        self.assertTrue(self.start_with(models, lambda req: Response(self.content))["ready"])

    def test_other_writer_is_rejected_and_lock_releases(self):
        models = self.models()
        self.directory.mkdir(exist_ok=True)
        with mm._DirectoryLock(self.directory):
            result = self.start_with(models, lambda req: self.fail("network under another writer"))
        self.assertEqual(result["phase"], "error")
        self.assertIn("另一个窗口", result["error"])
        self.assertTrue(self.start_with(models, lambda req: Response(self.content))["ready"])

    def test_concurrent_start_is_idempotent(self):
        models = self.models()
        entered, release = threading.Event(), threading.Event()
        def respond(req):
            entered.set()
            release.wait(3)
            return Response(self.content)
        class Opener:
            def open(self, request, timeout): return respond(request)
        with patch.object(mm, "build_opener", return_value=Opener()):
            self.assertTrue(models.start())
            self.assertTrue(entered.wait(2))
            try:
                self.assertFalse(models.start())
            finally:
                release.set()
            self.assertTrue(self.wait(models)["ready"])

    def test_existing_install_is_hashed_offline_and_mutation_invalidates_ready(self):
        self.directory.mkdir()
        path = self.directory / self.name
        path.write_bytes(self.content)
        with patch.object(mm, "build_opener", side_effect=AssertionError("offline check used network")):
            models = self.models()
        self.assertTrue(models.status()["ready"])
        path.write_bytes(b"y" * len(self.content))
        self.assertEqual(models.status()["phase"], "missing")
        self.assertFalse(models.status()["ready"])

    def test_oversized_or_wrong_length_response_never_publishes(self):
        for response in [Response(self.content + b"x"), Response(self.content + b"x", headers={"Content-Length": str(len(self.content))})]:
            with self.subTest(size=response.headers):
                models = self.models()
                result = self.start_with(models, lambda req: response)
                self.assertEqual(result["phase"], "error")
                self.assertFalse((self.directory / self.name).exists())

    def test_untrusted_redirect_and_manifest_addresses_are_rejected(self):
        for url in ["https://huggingface.co/file", "http://modelscope.cn/file", "https://modelscope.cn.evil.org/file", "https://user@modelscope.cn/file"]:
            with self.subTest(url=url), self.assertRaises(ValueError):
                mm._domestic_url(url)
        with self.assertRaises(ValueError):
            mm._DomesticRedirect().redirect_request(None, None, 302, "", {}, "https://us.aws.cdn.hf.co/file")
        models = self.models()
        result = self.start_with(models, lambda req: Response(self.content, url="https://evil.org/file"))
        self.assertEqual(result["phase"], "error")

    def test_manifest_rejects_traversal_duplicates_and_missing_integrity(self):
        original = self.data["files"][0].copy()
        for key, value in [("name", "../test.gguf"), ("sha256", ""), ("size", -1), ("urls", [])]:
            with self.subTest(key=key):
                self.data["files"] = [dict(original, **{key: value})]
                self.write_manifest()
                with self.assertRaises(ValueError): self.models()
        self.data["files"] = [original, original]
        self.write_manifest()
        with self.assertRaises(ValueError): self.models()

    def test_hardlinked_partial_is_never_modified(self):
        self.directory.mkdir()
        victim = self.root / "other-data"
        victim.write_bytes(b"preserve me")
        os.link(victim, self.directory / (self.name + ".part"))
        models = self.models()
        result = self.start_with(models, lambda req: self.fail("network for unsafe path"))
        self.assertEqual(result["phase"], "error")
        self.assertEqual(victim.read_bytes(), b"preserve me")

    def test_final_hardlink_is_verified_offline_and_never_written(self):
        self.directory.mkdir()
        original = self.root / "shared-weights.gguf"
        original.write_bytes(self.content)
        os.link(original, self.directory / self.name)
        models = self.models()
        self.assertTrue(models.status()["ready"])
        self.assertTrue(self.start_with(models, lambda req: self.fail("verified shared weights used network"))["ready"])
        self.assertEqual(original.read_bytes(), self.content)

    def test_hardlinked_lock_is_never_modified(self):
        self.directory.mkdir()
        original = self.root / "other-lock-data"
        original.write_bytes(b"preserve lock data")
        os.link(original, self.directory / ".models.lock")
        models = self.models()
        self.assertEqual(models.status()["phase"], "error")
        self.assertEqual(original.read_bytes(), b"preserve lock data")


if __name__ == "__main__":
    unittest.main()
