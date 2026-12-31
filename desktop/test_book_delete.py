"""Deletion isolation, interruption recovery and active workspace regressions."""
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from desktop import book_delete
from desktop.workspace import Workspace, write_json
from studio.server import APIError


RESOURCES = Path(__file__).resolve().parent.parent


class BookDeleteTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.env = patch.dict(os.environ, {"AIREAD_DESKTOP": "1"})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.root = Path(self.temp.name)
        self.work = Workspace(self.root / "home", RESOURCES)
        self.addCleanup(lambda: self.work.studio.close_worker())
        self.one, self.two = "1" * 32, "2" * 32
        for key, title in ((self.one, "第一本"), (self.two, "第二本")):
            directory = self.work.directory(key)
            directory.mkdir(parents=True)
            (directory / "audio.mp3").write_bytes(key.encode())
            self.work.config["books"][key] = title
        self.work.config["bookDetails"] = {self.one: {"importedAt": "today"}}
        write_json(self.work.index, self.work.config)
        self.source = self.root / "original.airead"
        self.source.write_bytes(b"original")
        self.model = self.work.home / "models" / "shared.bin"
        self.model.parent.mkdir(exist_ok=True)
        self.model.write_bytes(b"model")

    def remove_one(self, **kwargs):
        book_delete.delete_book(self.work, self.one, "第一本", **kwargs)

    def assert_isolated(self):
        self.assertEqual((self.work.directory(self.two) / "audio.mp3").read_bytes(), self.two.encode())
        self.assertEqual(self.source.read_bytes(), b"original")
        self.assertEqual(self.model.read_bytes(), b"model")

    def test_delete_inactive_and_repeated_request(self):
        self.remove_one()
        self.assertFalse(self.work.directory(self.one).exists())
        self.assertNotIn(self.one, self.work.config["books"])
        self.assertNotIn(self.one, self.work.config["bookDetails"])
        self.assertEqual(self.work.config["active"], "draft")
        self.assert_isolated()
        with self.assertRaises(APIError) as caught:
            self.remove_one()
        self.assertEqual(caught.exception.status, 404)

    def test_delete_active_switches_and_reopens_draft(self):
        self.work.activate(self.one)
        old = self.work.studio
        self.remove_one()
        self.assertTrue(old.closed)
        self.assertEqual(self.work.config["active"], "draft")
        self.assertFalse(self.work.studio.closed)
        self.work.studio.close_worker()
        reopened = Workspace(self.work.home, RESOURCES)
        try:
            self.assertNotIn(self.one, reopened.config["books"])
            self.assertEqual(reopened.config["active"], "draft")
        finally:
            reopened.studio.close_worker()
        self.assert_isolated()

    def test_closing_an_idle_book_does_not_wait_for_its_own_lock(self):
        studio = self.work.studio
        # A library transaction holds both locks until its replacement has
        # become active. Even the queue sentinel must complete in that scope.
        with self.work.lock, studio.lock:
            studio.close_worker()
            self.assertFalse(studio.worker.is_alive())
            self.assertEqual(studio.queue.unfinished_tasks, 0)

    def test_invalid_target_title_and_jobs_never_remove(self):
        for key, title in (("draft", "自由剧本"), ("../outside", "第一本"), (self.one, "过时名称")):
            with self.assertRaises(APIError):
                book_delete.delete_book(self.work, key, title)
        for mode in ("batch", "comparison"):
            with self.assertRaises(APIError):
                self.remove_one(**{mode: SimpleNamespace(active=True)})
        self.work.studio.store["jobs"].append({"status": "queued"})
        try:
            with self.assertRaises(APIError):
                self.remove_one()
        finally:
            self.work.studio.store["jobs"].clear()
        self.assertTrue(self.work.directory(self.one).exists())
        self.assert_isolated()

    def test_index_failure_preserves_active_worker_and_directory(self):
        self.work.activate(self.one)
        old = self.work.studio
        with patch.object(book_delete, "write_json", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.remove_one()
        self.assertIs(self.work.studio, old)
        self.assertFalse(old.closed)
        self.assertEqual(self.work.config["active"], self.one)
        self.assertTrue(self.work.directory(self.one).exists())
        self.assertEqual(Path(os.environ["AIREAD_DATA"]), old.data_dir)

    def test_cleanup_failure_is_persisted_and_retryable(self):
        with patch.object(book_delete.shutil, "rmtree", side_effect=PermissionError("open file")):
            with self.assertRaises(APIError) as caught:
                self.remove_one()
        self.assertEqual(caught.exception.status, 409)
        self.assertNotIn(self.one, self.work.config["books"])
        self.assertEqual(book_delete.pending_book_deletes(self.work), [{"id": self.one, "title": "第一本"}])
        self.assertIn(self.one, json.loads(self.work.index.read_text(encoding="utf-8"))["pendingBookDeletes"])
        self.remove_one()
        self.assertFalse(book_delete.pending_book_deletes(self.work))
        self.assertFalse(list(self.work.directory(self.one).parent.glob(".deleted-*")))
        self.assert_isolated()

    def test_startup_resumes_committed_intent_before_rename(self):
        self.work.config["books"].pop(self.one)
        self.work.config["pendingBookDeletes"] = {self.one: {"title": "第一本", "token": "a" * 32}}
        write_json(self.work.index, self.work.config)
        book_delete.resume_book_deletes(self.work)
        self.assertFalse(self.work.directory(self.one).exists())
        self.assertFalse(self.work.config["pendingBookDeletes"])
        self.assert_isolated()

    def test_restart_finishes_tombstone_after_interrupted_cleanup(self):
        with patch.object(book_delete.shutil, "rmtree", side_effect=PermissionError("open file")):
            with self.assertRaises(APIError):
                self.remove_one()
        self.work.studio.close_worker()
        reopened = Workspace(self.work.home, RESOURCES)
        try:
            self.assertNotIn(self.one, reopened.config["books"])
            self.assertFalse(reopened.config["pendingBookDeletes"])
            self.assertFalse(list(reopened.directory(self.one).parent.glob(".deleted-*")))
        finally:
            reopened.studio.close_worker()
        self.assert_isolated()

    def test_nested_symbolic_link_is_rejected(self):
        link = self.work.directory(self.one) / "outside"
        try:
            link.symlink_to(self.model.parent, target_is_directory=True)
        except OSError:
            self.skipTest("Creating symlinks is unavailable")
        with self.assertRaises(APIError):
            self.remove_one()
        self.assertIn(self.one, self.work.config["books"])
        self.assert_isolated()

    def test_windows_reparse_point_is_rejected_before_index_change(self):
        nested = self.work.directory(self.one) / "voices"
        nested.mkdir()
        original = Path.lstat

        def stat_with_reparse(path, *args, **kwargs):
            info = original(path, *args, **kwargs)
            if path == nested:
                return SimpleNamespace(st_mode=info.st_mode, st_file_attributes=0x400)
            return info

        with patch.object(Path, "lstat", stat_with_reparse):
            with self.assertRaises(APIError):
                self.remove_one()
        self.assertIn(self.one, self.work.config["books"])
        self.assertTrue(self.work.directory(self.one).exists())
        self.assert_isolated()


if __name__ == "__main__":
    unittest.main()
