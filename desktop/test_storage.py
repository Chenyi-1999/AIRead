import json
import os
from pathlib import Path
import tempfile
import unittest
import shutil
from unittest.mock import patch

from desktop.storage import Storage
from studio.server import APIError


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.home = self.root / "home"
        self.home.mkdir()
        env = patch.dict("os.environ", {"AIREAD_MODELS": str(self.home / "models")})
        env.start()
        self.addCleanup(env.stop)
        self.storage = Storage(self.home)

    def targets(self):
        return {k: str(self.root / "new" / k) for k in self.storage.paths}

    def test_restart_copies_latest_edits_and_keeps_originals(self):
        source = self.storage.paths["workspace"] / "draft" / "studio.json"
        source.parent.mkdir(parents=True)
        source.write_text("before", encoding="utf-8")
        targets = self.targets()
        self.storage.schedule(targets)
        self.assertTrue(self.storage.status()["pendingRestart"])
        source.write_text("latest edit", encoding="utf-8")
        reboot = Storage(self.home)
        reboot.apply_pending()
        self.assertEqual((Path(targets["workspace"]) / "draft/studio.json").read_text(), "latest edit")
        self.assertEqual(source.read_text(), "latest edit")
        self.assertIsNone(Storage(self.home).pending)
        self.assertEqual(Storage(self.home).paths, reboot.paths)

    def test_existing_models_are_adopted_without_overwriting(self):
        targets = self.targets()
        models = Path(targets["models"])
        models.mkdir(parents=True)
        (models / "custom.gguf").write_bytes(b"owned model")
        self.storage.schedule(targets)
        Storage(self.home).apply_pending()
        self.assertEqual((models / "custom.gguf").read_bytes(), b"owned model")

    def test_reject_overlap_and_nonempty_workdir(self):
        targets = self.targets()
        targets["models"] = targets["workspace"]
        with self.assertRaises(APIError):
            self.storage.schedule(targets)
        targets = self.targets()
        occupied = Path(targets["workspace"])
        occupied.mkdir(parents=True)
        (occupied / "other-book").write_text("unrelated")
        with self.assertRaises(APIError):
            self.storage.schedule(targets)
        self.assertEqual((occupied / "other-book").read_text(), "unrelated")

    def test_failed_copy_keeps_old_configuration_and_sources(self):
        targets = self.targets()
        self.storage.schedule(targets)
        with patch.object(Storage, "_copy", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.storage.apply_pending()
        self.assertEqual(Storage(self.home).paths["workspace"], self.home / "books")
        self.assertFalse(Path(targets["workspace"]).exists())
        self.assertFalse(list((self.root / "new").glob(".airead-relocate-*")))

    def test_failed_startup_migration_can_be_cancelled(self):
        self.storage.schedule(self.targets())
        with patch.object(Storage, "_copy", side_effect=OSError("disk full")):
            self.storage.try_apply_pending()
        self.assertIn("disk full", self.storage.status()["error"])
        self.assertEqual(self.storage.paths["workspace"], self.home / "books")
        self.storage.schedule(None)
        self.assertIsNone(Storage(self.home).pending)

    def test_reject_unrelated_model_folder(self):
        targets = self.targets()
        dest = Path(targets["models"])
        dest.mkdir(parents=True)
        (dest / "my-documents.txt").write_text("unrelated")
        with self.assertRaises(APIError):
            self.storage.schedule(targets)

    def test_library_lock_shared_by_different_homes(self):
        other_home = self.root / "another-home"
        other_home.mkdir()
        other = Storage(other_home)
        other.paths["workspace"] = self.storage.paths["workspace"]
        with patch.dict("os.environ", {"LOCALAPPDATA": str(self.root / "local")}):
            with self.storage.locked():
                with self.assertRaises(RuntimeError):
                    with other.locked():
                        pass

    def test_workspace_index_and_book_files_move_together(self):
        from desktop.workspace import Workspace, write_json
        root = Path(__file__).resolve().parents[1]
        legacy = {"active": "draft", "books": {"draft": "我的剧本"}, "device": "cpu"}
        write_json(self.home / "desktop.json", legacy)
        work = Workspace(self.home, root)
        try:
            self.assertEqual(work.index.parent, self.home / "books")
            (work.directory("draft") / "voice.wav").write_bytes(b"reference")
            work.storage.schedule(self.targets())
        finally:
            work.studio.close_worker()
        self.storage = Storage(self.home)
        self.storage.apply_pending()
        reopened = Workspace(self.home, root)
        try:
            self.assertEqual(reopened.config["books"]["draft"], "我的剧本")
            self.assertEqual((reopened.directory("draft") / "voice.wav").read_bytes(), b"reference")
            self.assertEqual(reopened.index.parent, Path(self.targets()["workspace"]))
        finally:
            reopened.studio.close_worker()

    def test_busy_destination_keeps_original_library_available(self):
        other_home = self.root / "other"
        other_home.mkdir()
        other = Storage(other_home)
        other.paths["workspace"] = Path(self.targets()["workspace"])
        self.storage.schedule(self.targets())
        with patch.dict("os.environ", {"LOCALAPPDATA": str(self.root / "local")}):
            with other.locked(), self.storage.locked():
                self.storage.try_apply_pending()
                self.assertTrue(self.storage.error)
                self.assertEqual(self.storage.paths["workspace"], self.home / "books")

    def test_existing_complete_library_is_adopted_without_merging(self):
        targets = self.targets()
        library = Path(targets["workspace"])
        library.mkdir(parents=True)
        index = {"active":"draft", "device":"cpu", "books":{"draft":"恢复书库"}}
        (library / "desktop.json").write_text(json.dumps(index), encoding="utf-8")
        (library / "draft").mkdir()
        marker = library / "draft" / "existing.wav"
        marker.write_bytes(b"existing recording")
        self.storage.schedule(targets)
        reboot = Storage(self.home)
        reboot.try_apply_pending()
        self.assertEqual(reboot.paths["workspace"], library)
        self.assertEqual(marker.read_bytes(), b"existing recording")
        self.assertEqual(json.loads((library / "desktop.json").read_text()), index)

    def test_interrupted_publish_cannot_adopt_stale_copy_of_original_library(self):
        source = self.storage.paths["workspace"]
        source.mkdir()
        index = {"active": "draft", "device": "cpu", "books": {"draft": "原书"}}
        (source / "desktop.json").write_text(json.dumps(index), encoding="utf-8")
        manuscript = source / "draft.txt"
        manuscript.write_text("before interrupted migration", encoding="utf-8")
        targets = self.targets()
        self.storage.schedule(targets)
        destination = Path(targets["workspace"])
        destination.parent.mkdir(parents=True)
        # A crash after stage publication leaves the old storage.json committed.
        shutil.copytree(source, destination)
        manuscript.write_text("new edits in original library", encoding="utf-8")
        reboot = Storage(self.home)
        reboot.try_apply_pending()
        self.assertIn("重新选择", reboot.error)
        self.assertEqual(reboot.paths["workspace"], source)
        self.assertTrue(reboot.pending)
        self.assertEqual(manuscript.read_text(encoding="utf-8"), "new edits in original library")
        self.assertEqual((destination / "draft.txt").read_text(encoding="utf-8"), "before interrupted migration")

    def test_browser_skips_runtime_cache_and_keeps_site_storage(self):
        source = self.storage.paths["browser"]
        runtime = ["EBWebView/GrShaderCache/data_0", "EBWebView/ShaderCache/data_0",
                   "EBWebView/GPUPersistentCache/data_0", "EBWebView/Default/Cache/data_0",
                   "EBWebView/Default/Code Cache/js/data_0", "EBWebView/Default/GPUCache/data_0",
                   "EBWebView/Profile 1/DawnWebGPUCache/data_0", "EBWebView/Temp/session.tmp",
                   "EBWebView/Default/LOCK", "EBWebView/Default/Local Storage/leveldb/LOCK"]
        valuable = ["EBWebView/Local State", "EBWebView/Default/Preferences",
                    "EBWebView/Default/Local Storage/leveldb/000003.log",
                    "EBWebView/Default/IndexedDB/origin.indexeddb.leveldb/000003.ldb",
                    "EBWebView/Default/Network/Cookies", "EBWebView/Default/Network/Cookies-wal",
                    "EBWebView/Default/Service Worker/Database/000003.log",
                    "EBWebView/Default/Service Worker/CacheStorage/cache/body",
                    "EBWebView/Default/Session Storage/000003.log",
                    "EBWebView/Default/Local Storage/Cache/important",
                    "other/Cache/important", "EBWebView/Default/Network/Cookies-journal"]
        for name in runtime + valuable:
            node = source / name
            node.parent.mkdir(parents=True, exist_ok=True)
            node.write_bytes(name.encode())
        real_copy = shutil.copy2

        def copy_nonruntime(original, destination):
            self.assertNotIn(original.relative_to(source).as_posix(), runtime)
            return real_copy(original, destination)

        targets = self.targets()
        self.storage.schedule(targets)
        with patch("desktop.storage.shutil.copy2", side_effect=copy_nonruntime):
            self.storage.apply_pending()
        destination = Path(targets["browser"])
        for name in valuable:
            self.assertEqual((destination / name).read_bytes(), name.encode())
        for name in runtime:
            self.assertFalse((destination / name).exists())
        for name in runtime + valuable:
            self.assertEqual((source / name).read_bytes(), name.encode())

    def test_browser_retries_temporary_site_data_lock(self):
        source = self.storage.paths["browser"] / "EBWebView/Default/Network/Cookies"
        source.parent.mkdir(parents=True)
        source.write_bytes(b"retained cookies")
        real_copy = shutil.copy2
        attempts = []

        def busy_once(original, destination):
            attempts.append(original)
            if len(attempts) < 3:
                raise PermissionError("previous WebView2 is closing")
            return real_copy(original, destination)

        targets = self.targets()
        self.storage.schedule(targets)
        with patch("desktop.storage.shutil.copy2", side_effect=busy_once), patch("desktop.storage.time.sleep"):
            self.storage.apply_pending()
        self.assertEqual(len(attempts), 3)
        self.assertEqual((Path(targets["browser"]) / "EBWebView/Default/Network/Cookies").read_bytes(), source.read_bytes())

    def test_browser_restarts_snapshot_when_wal_is_checkpointed_while_copying(self):
        source = self.storage.paths["browser"]
        database = source / "EBWebView/Default/Network/Cookies"
        wal = database.with_name("Cookies-wal")
        database.parent.mkdir(parents=True)
        database.write_bytes(b"old database")
        wal.write_bytes(b"pending transaction")
        real_copy = shutil.copy2
        changed = []

        def checkpoint(original, destination):
            if original == wal and not changed:
                changed.append(True)
                wal.unlink()
                database.write_bytes(b"checkpointed transaction")
            return real_copy(original, destination)

        targets = self.targets()
        self.storage.schedule(targets)
        with patch("desktop.storage.shutil.copy2", side_effect=checkpoint), patch("desktop.storage.time.sleep"):
            self.storage.apply_pending()
        copied = Path(targets["browser"]) / database.relative_to(source)
        self.assertEqual(copied.read_bytes(), b"checkpointed transaction")
        self.assertFalse(copied.with_name("Cookies-wal").exists())
        self.assertEqual(database.read_bytes(), b"checkpointed transaction")

    def test_browser_restarts_snapshot_when_already_copied_file_changes(self):
        source = self.storage.paths["browser"]
        early = source / "EBWebView/Default/Local Storage/leveldb/000001.ldb"
        late = early.with_name("CURRENT")
        early.parent.mkdir(parents=True)
        early.write_bytes(b"old state")
        late.write_bytes(b"metadata")
        real_copy = shutil.copy2
        changed = []

        def change_earlier(original, destination):
            result = real_copy(original, destination)
            if original == late and not changed:
                changed.append(True)
                early.write_bytes(b"new committed state")
            return result

        targets = self.targets()
        self.storage.schedule(targets)
        with patch("desktop.storage.shutil.copy2", side_effect=change_earlier), patch("desktop.storage.time.sleep"):
            self.storage.apply_pending()
        self.assertEqual((Path(targets["browser"]) / early.relative_to(source)).read_bytes(), b"new committed state")

    def test_browser_restarts_snapshot_when_new_persistent_wal_appears(self):
        source = self.storage.paths["browser"]
        database = source / "EBWebView/Default/Network/Cookies"
        wal = database.with_name("Cookies-wal")
        database.parent.mkdir(parents=True)
        database.write_bytes(b"database")
        real_copy = shutil.copy2
        changed = []

        def add_wal(original, destination):
            result = real_copy(original, destination)
            if original == database and not changed:
                changed.append(True)
                wal.write_bytes(b"new transaction")
            return result

        targets = self.targets()
        self.storage.schedule(targets)
        with patch("desktop.storage.shutil.copy2", side_effect=add_wal), patch("desktop.storage.time.sleep"):
            self.storage.apply_pending()
        self.assertEqual((Path(targets["browser"]) / wal.relative_to(source)).read_bytes(), b"new transaction")

    def test_browser_continuously_changing_profile_fails_without_publishing(self):
        source = self.storage.paths["browser"] / "EBWebView/Default/Network/Cookies"
        source.parent.mkdir(parents=True)
        source.write_bytes(b"database")
        real_copy = shutil.copy2

        def still_writing(original, destination):
            result = real_copy(original, destination)
            original.write_bytes(original.read_bytes() + b"new transaction")
            return result

        targets = self.targets()
        self.storage.schedule(targets)
        with patch("desktop.storage.shutil.copy2", side_effect=still_writing), \
                patch.object(Storage, "_BROWSER_RETRY_SECONDS", 0):
            self.storage.try_apply_pending()
        self.assertIn("发生变化", self.storage.error)
        self.assertTrue(self.storage.pending)
        self.assertEqual(Storage(self.home).paths, self.storage.paths)
        self.assertEqual(source.read_bytes(), b"databasenew transaction")
        self.assertFalse(any(Path(path).exists() for path in targets.values()))
        self.assertFalse(list((self.root / "new").glob(".airead-relocate-*")))

    @unittest.skipUnless(os.name == "nt", "requires Windows file sharing locks")
    def test_real_windows_cache_lock_does_not_block_migration(self):
        import ctypes
        from ctypes import wintypes
        cache = self.storage.paths["browser"] / "EBWebView/GrShaderCache/data_0"
        cache.parent.mkdir(parents=True)
        cache.write_bytes(b"rebuildable cache")
        valuable = self.storage.paths["browser"] / "EBWebView/Default/Network/Cookies"
        valuable.parent.mkdir(parents=True)
        valuable.write_bytes(b"persistent cookies")
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                      wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
        kernel.CreateFileW.restype = wintypes.HANDLE
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel.CreateFileW(str(cache), 0x80000000, 0, None, 3, 0x80, None)
        self.assertNotEqual(handle, ctypes.c_void_p(-1).value)
        try:
            with self.assertRaises(PermissionError):
                cache.read_bytes()
            targets = self.targets()
            self.storage.schedule(targets)
            self.storage.apply_pending()
            self.assertEqual((Path(targets["browser"]) / valuable.relative_to(self.home / "browser")).read_bytes(), b"persistent cookies")
            self.assertFalse((Path(targets["browser"]) / "EBWebView/GrShaderCache/data_0").exists())
        finally:
            kernel.CloseHandle(handle)
        self.assertEqual(cache.read_bytes(), b"rebuildable cache")

    def test_browser_persistent_site_data_lock_aborts_without_loss(self):
        source = self.storage.paths["browser"] / "EBWebView/Default/IndexedDB/database/000003.ldb"
        source.parent.mkdir(parents=True)
        source.write_bytes(b"valuable database")
        targets = self.targets()
        self.storage.schedule(targets)
        with patch("desktop.storage.shutil.copy2", side_effect=PermissionError("database busy")), \
                patch.object(Storage, "_BROWSER_RETRY_SECONDS", 0):
            self.storage.try_apply_pending()
        self.assertIn("database busy", self.storage.error)
        self.assertTrue(self.storage.pending)
        self.assertEqual(Storage(self.home).paths, self.storage.paths)
        self.assertEqual(source.read_bytes(), b"valuable database")
        self.assertFalse(any(Path(path).exists() for path in targets.values()))
        self.assertFalse(list((self.root / "new").glob(".airead-relocate-*")))

    def test_workspace_cache_is_never_filtered(self):
        source = self.storage.paths["workspace"] / "EBWebView/Default/Cache/book.txt"
        source.parent.mkdir(parents=True)
        source.write_bytes(b"book data")
        targets = self.targets()
        self.storage.schedule(targets)
        self.storage.apply_pending()
        self.assertEqual((Path(targets["workspace"]) / "EBWebView/Default/Cache/book.txt").read_bytes(), b"book data")

    def test_changed_log_membership_aborts_without_publishing_stale_files(self):
        source = self.storage.paths["logs"] / "desktop.log"
        source.parent.mkdir(parents=True)
        source.write_bytes(b"final log")
        rotated = self.root / "rotated-log.outside-source"
        real_copytree = shutil.copytree

        def rotate_after_copy(original, destination, *args, **kwargs):
            result = real_copytree(original, destination, *args, **kwargs)
            if original == source.parent:
                source.rename(rotated)
            return result

        targets = self.targets()
        self.storage.schedule(targets)
        with patch("desktop.storage.shutil.copytree", side_effect=rotate_after_copy):
            self.storage.try_apply_pending()
        self.assertIn("发生变化", self.storage.error)
        self.assertTrue(self.storage.pending)
        self.assertEqual(rotated.read_bytes(), b"final log")
        self.assertFalse(any(Path(path).exists() for path in targets.values()))
        self.assertFalse(list((self.root / "new").glob(".airead-relocate-*")))


if __name__ == "__main__":
    unittest.main()
