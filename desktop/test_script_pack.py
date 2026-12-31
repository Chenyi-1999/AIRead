"""Offline package validation, isolated persistence and loopback API regressions."""
import array
import copy
import hashlib
import http.client
import io
import json
import math
import os
from pathlib import Path
import stat
import tempfile
import threading
from types import SimpleNamespace
import unittest
import warnings
from unittest.mock import patch
from urllib.parse import quote
import wave
import zipfile

from desktop.launcher import DesktopServer, RESOURCES
from desktop.script_pack import MANIFEST_LIMIT, PACK_LIMIT, ScriptPack
from desktop.workspace import Workspace
from studio import engine
from studio.library import Book, DESKTOP_MANIFEST_LIMIT
from studio.server import APIError, Studio, validate_state


def audio(rate=24000, channels=1, silent=False):
    out = io.BytesIO()
    with wave.open(out, "wb") as wav:
        wav.setnchannels(channels)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(array.array("h", (0 if silent else int(4000 * math.sin(i / 15))
                                         for i in range(rate * channels))).tobytes())
    return out.getvalue()


def fixture():
    roles = [{"id": "narrator", "name": "旁白", "gender": "男", "voice": "中年男声",
              "traits": "平静", "speed": 1, "gain": 0, "pause": 100, "seed": 42, "color": "#aaa"}]
    roles += [dict(roles[0], id="guest", name="刘姨", voice="温和女声", gender="女")]
    roles += [dict(roles[0], id="new-role", name="新角色", voice="清澈少年声")]
    voices, files = [], {}
    # The guest is not used in this chapter, but its approved reference imports.
    for role in roles[:2]:
        identity = engine._identity(role)[0]
        raw = audio()
        name = f"voices/{identity}.wav"
        voices.append({"roleId": role["id"], "identity": identity, "sha256": hashlib.sha256(raw).hexdigest(),
                       "text": "这是准确的声线参考原文。", "file": name})
        files[name] = raw
    chapter = {"id": "ls-0390", "name": "第三百九十章", "text": "夜色深了。\n新的故事开始。",
               "lines": [{"id": "ls390-001", "role": "narrator", "text": "夜色深了。", "direction": "轻声"},
                         {"id": "ls390-002", "role": "narrator", "text": "新的故事开始。", "direction": "平静"}]}
    return {"format": "airead-script-pack", "version": 1,
            "book": {"id": "laoshiren", "title": "捞尸人", "model": "qwen3", "roles": roles, "chapters": [chapter]},
            "voices": voices}, files


def pack(value, files, extra=()):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("manifest.json", json.dumps(value, ensure_ascii=False))
        for name, raw in files.items():
            archive.writestr(name, raw)
        for name, raw in extra:
            archive.writestr(name, raw)
    return out.getvalue()


def full_cast_fixture(count=66):
    value, _ = fixture()
    template = value["book"]["roles"][0]
    roles = [dict(template, id=f"role-{i}", name=f"角色{i}", seed=i) for i in range(count)]
    value["book"]["roles"] = roles
    value["voices"] = []
    files, raw = {}, audio()
    for role in roles:
        identity = engine._identity(role)[0]
        name = f"voices/{identity}.wav"
        value["voices"].append({"roleId": role["id"], "identity": identity,
            "sha256": hashlib.sha256(raw).hexdigest(), "text": "这是准确的声线参考原文。", "file": name})
        files[name] = raw
    for line in value["book"]["chapters"][0]["lines"]:
        line["role"] = roles[-1]["id"]
    return value, files


class ValidationTests(unittest.TestCase):
    def test_optional_chapter_models_are_validated_and_preserved(self):
        for model in ("qwen3", "indextts2", "indextts25", "cosyvoice3", "voxcpm1"):
            value, files = fixture()
            value["book"]["chapters"][0]["model"] = model
            parsed = ScriptPack(pack(value, files))
            self.assertEqual(parsed.book["chapters"][0]["model"], model)
        for model in (None, {}, "script", "unknown", "q8"):
            value, files = fixture()
            value["book"]["chapters"][0]["model"] = model
            with self.assertRaises(ValueError):
                ScriptPack(pack(value, files))
            with tempfile.TemporaryDirectory() as directory:
                manifest = Path(directory) / "book.json"
                manifest.write_text(json.dumps(value["book"]), encoding="utf-8")
                with self.assertRaises(ValueError):
                    Book(manifest)

    def test_desktop_full_cast_and_default_remote_role_boundaries(self):
        value, files = full_cast_fixture()
        parsed = ScriptPack(pack(value, files))
        self.assertEqual(len(parsed.voices), 66)
        state = dict(rev=0, title="全书", chapter="第一章", model="qwen3",
                     roles=parsed.book["roles"], lines=parsed.book["chapters"][0]["lines"])
        # An environment variable never expands the default remote validator.
        with patch.dict(os.environ, {"AIREAD_DESKTOP": "1"}), self.assertRaises(APIError):
            validate_state(state)
        for count in (128, 129):
            state["roles"] = [dict(state["roles"][0], id=f"role-{i}") for i in range(count)]
            if count == 128:
                self.assertEqual(len(validate_state(state, desktop_mode=True)["roles"]), 128)
            else:
                with self.assertRaises(APIError):
                    validate_state(state, desktop_mode=True)

    def test_full_book_manifest_and_aggregate_line_limits_are_bounded(self):
        self.assertEqual(MANIFEST_LIMIT, 128 * 1024 * 1024)
        self.assertEqual(PACK_LIMIT, 256 * 1024 * 1024)
        value, files = fixture()
        value["book"]["chapters"].append(dict(value["book"]["chapters"][0], id="second"))
        with patch("desktop.script_pack.TOTAL_LINE_LIMIT", 4):
            ScriptPack(pack(value, files))
        with patch("desktop.script_pack.TOTAL_LINE_LIMIT", 3), self.assertRaisesRegex(ValueError, "整部作品"):
            ScriptPack(pack(value, files))
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "book.json"
            path.write_text(json.dumps(value["book"], ensure_ascii=False), encoding="utf-8")
            with patch.object(Path, "stat", return_value=SimpleNamespace(st_size=65 * 1024 * 1024)):
                with self.assertRaises(ValueError):
                    Book(path)
                self.assertEqual(len(Book(path, max_bytes=DESKTOP_MANIFEST_LIMIT).chapters), 2)
            with patch.object(Path, "stat", return_value=SimpleNamespace(st_size=DESKTOP_MANIFEST_LIMIT + 1)):
                with self.assertRaises(ValueError):
                    Book(path, max_bytes=DESKTOP_MANIFEST_LIMIT)

    def test_manifest_larger_than_old_single_volume_limit_imports(self):
        value, files = fixture()
        # Preserve existing v1 extension metadata while exercising real ZIP
        # expansion and JSON parsing beyond the former 16 MiB ceiling.
        value["sourceMetadata"] = "原" * (6 * 1024 * 1024)
        raw = pack(value, files)
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            self.assertGreater(archive.getinfo("manifest.json").file_size, 16 * 1024 * 1024)
        self.assertEqual(ScriptPack(raw).book["chapters"], value["book"]["chapters"])

    def test_valid_pack_preserves_all_editable_fields_and_unused_voices(self):
        value, files = fixture()
        parsed = ScriptPack(pack(value, files))
        self.assertEqual(parsed.book, value["book"])
        self.assertEqual(len(parsed.voices), 2)
        self.assertEqual(parsed.voices[1]["roleId"], "guest")

    def test_missing_voices_are_valid_for_automatic_design(self):
        value, _ = fixture()
        value["voices"] = []
        self.assertEqual(ScriptPack(pack(value, {})).voices, [])

    def test_explicit_speaker_labels_are_not_required_in_spoken_text(self):
        value, files = fixture()
        value["book"]["chapters"][0]["text"] = "旁白：夜色深了。\n刘姨：新的故事开始。"
        value["book"]["chapters"][0]["lines"][1]["role"] = "guest"
        ScriptPack(pack(value, files))

    def test_declared_alias_label_preserves_prose_and_binds_all_its_lines(self):
        value, files = fixture()
        value["book"]["roles"][1]["aliases"] = ["主母"]
        chapter = value["book"]["chapters"][0]
        chapter["text"] = "主母：夜色深了。\n新的故事开始。"
        chapter["lines"][0]["role"] = "guest"
        chapter["nonSpoken"] = [{"paragraph": 0, "start": 0, "end": 3, "text": "主母：",
                                 "reason": "speaker_label", "role": "guest"}]
        parsed = ScriptPack(pack(value, files))
        self.assertEqual(parsed.book, value["book"])
        corruptions = [
            (("nonSpoken", 0, "paragraph"), 1),
            (("nonSpoken", 0, "paragraph"), False),
            (("nonSpoken", 0, "start"), 1),
            (("nonSpoken", 0, "end"), 4),
            (("nonSpoken", 0, "text"), "主母：夜"),
            (("nonSpoken", 0, "role"), "narrator"),
            (("nonSpoken", 0, "reason"), "skip_prose"),
            (("lines", 0, "role"), "narrator"),
            (("lines", 0, "text"), "色深了。"),
        ]
        for path, replacement in corruptions:
            changed = copy.deepcopy(value)
            target = changed["book"]["chapters"][0]
            for key in path[:-1]:
                target = target[key]
            target[path[-1]] = replacement
            with self.subTest(path=path), self.assertRaises(ValueError):
                ScriptPack(pack(changed, files))
        for replacement in ([], ["其他人物"], ["主母", "主母"], ["主母："], "主母"):
            changed = copy.deepcopy(value)
            changed["book"]["roles"][1]["aliases"] = replacement
            with self.subTest(aliases=replacement), self.assertRaises(ValueError):
                ScriptPack(pack(changed, files))
        changed = copy.deepcopy(value)
        changed["book"]["chapters"][0]["nonSpoken"].append(copy.deepcopy(chapter["nonSpoken"][0]))
        with self.assertRaises(ValueError):
            ScriptPack(pack(changed, files))

    def test_dirty_manifests_are_rejected(self):
        def mutate(path, replacement):
            value, files = fixture()
            node = value
            for key in path[:-1]:
                node = node[key]
            node[path[-1]] = replacement
            return value, files
        changes = [
            (("version",), True), (("format",), "zip"), (("book", "id"), "../bad"),
            (("book", "model"), "q8"), (("book", "roles", 0, "speed"), False),
            (("book", "roles", 0, "id"), "../role"),
            (("book", "chapters", 0, "lines", 0, "role"), "missing"),
            (("book", "chapters", 0, "lines", 0, "id"), "../line"),
            (("book", "chapters", 0, "lines", 1, "id"), "ls390-001"),
            (("book", "chapters", 0, "lines", 0, "text"), "替换的正文。"),
            (("book", "chapters", 0, "lines", 0, "direction"), "演" * 301),
            (("voices", 0, "identity"), "a" * 64),
            (("voices", 0, "roleId"), ["narrator"]),
            (("voices", 0, "sha256"), "b" * 64),
            (("voices", 0, "file"), "../outside.wav"),
            (("voices", 0, "text"), ""),
        ]
        for path, replacement in changes:
            with self.subTest(path=path):
                value, files = mutate(path, replacement)
                with self.assertRaises(ValueError):
                    ScriptPack(pack(value, files))
        value, files = fixture()
        value["book"]["chapters"][0]["lines"].pop()
        with self.assertRaises(ValueError):
            ScriptPack(pack(value, files))
        value, files = fixture()
        del value["book"]["roles"][0]["traits"]
        with self.assertRaises(ValueError):
            ScriptPack(pack(value, files))

    def test_traversal_duplicate_symlink_unlisted_missing_and_oversize_members(self):
        value, files = fixture()
        for name in ("../outside", "C:/outside", "voices\\bad.wav", "extra.json", "manifest.json"):
            with self.subTest(name=name), self.assertRaises(ValueError), warnings.catch_warnings():
                warnings.simplefilter("ignore", UserWarning)
                ScriptPack(pack(value, files, [(name, b"bad")]))
        link = zipfile.ZipInfo("voices/" + "a" * 64 + ".wav")
        link.create_system = 3
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        with self.assertRaises(ValueError):
            ScriptPack(pack(value, files, [(link, b"outside")]))
        with self.assertRaises(ValueError):
            ScriptPack(pack(value, {}))
        with patch("desktop.script_pack.PACK_LIMIT", 100):
            with self.assertRaises(ValueError):
                ScriptPack(pack(value, files))
        with patch("desktop.script_pack.MANIFEST_LIMIT", 100):
            with self.assertRaises(ValueError):
                ScriptPack(pack(value, files))
        with self.assertRaises(ValueError):
            ScriptPack(b"not a zip")

    def test_wav_format_silence_and_truncation(self):
        for raw in (audio(rate=22050), audio(channels=2), audio(silent=True), audio()[:-300], b"RIFFbroken"):
            value, files = fixture()
            voice = value["voices"][0]
            voice["sha256"] = hashlib.sha256(raw).hexdigest()
            files[voice["file"]] = raw
            with self.subTest(size=len(raw)), self.assertRaises(ValueError):
                ScriptPack(pack(value, files))


class PersistenceTests(unittest.TestCase):
    def test_imported_chapter_schedule_and_role_model_priority_survive_explicit_override(self):
        from desktop.batch import DesktopBatch
        from desktop.test_batch import ReadyModels
        from desktop.voice_cast import VoiceCast, role_bindings
        from studio.tests.approved_cast import approve_cast
        value, files = fixture()
        first = value["book"]["chapters"][0]
        first["model"] = "cosyvoice3"
        first["lines"][1]["role"] = "guest"
        second = copy.deepcopy(first)
        second.update(id="second", name="第二章", model="indextts25")
        for line in second["lines"]:
            line["id"] = "second-" + line["id"]
        value["book"]["chapters"].append(second)
        self.work.import_book(pack(value, files), "scheduled.airead")
        key, studio = self.work.config["active"], self.work.studio
        self.assertEqual(studio.store["state"]["model"], "qwen3")
        self.assertEqual(studio._read_chapter("ls-0390")[0]["model"], "cosyvoice3")
        self.assertEqual(studio._read_chapter("second")[0]["model"], "indextts25")
        calls = []
        def render(snapshot, kind, line_id, directory, progress):
            calls.append(copy.deepcopy(snapshot))
            (directory / "audio.mp3").write_bytes(b"isolated scheduled production")
            return {"duration": 1}
        studio.renderer = render
        available = [{"id": model, "available": True} for model in
                     ("qwen3", "indextts2", "indextts25", "cosyvoice3", "voxcpm1")]
        with patch.object(studio, "models", return_value=available):
            approve_cast(studio)
            cast = VoiceCast(self.work, lambda model: True)
            cast.start(key, "voxcpm1", role_ids=["guest"], only_missing=False)
            cast._thread.join(15)
            self.assertFalse(cast._thread.is_alive())
            self.assertEqual(cast.status()["phase"], "done", cast.status())
            candidate = cast.status()["candidates"][-1]
            cast.adopt(key, [candidate["id"]])
            self.assertEqual(role_bindings(studio.data_dir)["guest"]["model"], "voxcpm1")
            calls.clear()
            batch = DesktopBatch(self.work, ReadyModels(), model_ready=lambda model: True)
            batch.start(key, {"startChapterId": "ls-0390", "endChapterId": "second"}, generation_model="script")
            batch._thread.join(15)
            self.assertEqual(batch.status()["phase"], "done", batch.status())
            self.assertEqual([call["model"] for call in calls], ["cosyvoice3", "indextts25"])
            self.assertTrue(all(call["roleBindings"]["guest"]["model"] == "voxcpm1" for call in calls))
            self.assertTrue(all("narrator" not in call["roleBindings"] for call in calls))
            self.assertEqual(studio.store["state"]["model"], "qwen3")
            ticket = studio.create_job({"kind": "chapter", "rev": studio.store["state"]["rev"],
                                        "generationModel": "qwen3"})
            studio.queue.join()
            forced = next(job for job in studio.store["jobs"] if job["id"] == ticket["id"])
            self.assertEqual(forced["status"], "done", forced)
            self.assertEqual(forced["model"], "qwen3")
            self.assertEqual(forced["snapshot"]["roleBindings"]["guest"]["model"], "qwen3")
            self.assertFalse(studio.chapter_detail("ls-0390", {})["chapter"]["preview"]["stale"])
            self.assertEqual(studio._read_chapter("ls-0390")[0]["model"], "cosyvoice3")
            self.assertEqual(studio.store["state"]["model"], "qwen3")
        studio.close_worker()
        self.work = Workspace(self.root / "home", RESOURCES)
        self.assertEqual(self.work.studio._read_chapter("second")[0]["model"], "indextts25")
        self.assertEqual(self.work.studio.store["state"]["model"], "qwen3")

    def test_full_cast_edit_switch_restart_and_batch_target(self):
        value, files = full_cast_fixture()
        value["book"]["chapters"].append(dict(value["book"]["chapters"][0], id="last-chapter"))
        self.work.import_book(pack(value, files), "full.airead")
        key = self.work.config["active"]
        studio = self.work.studio
        payload = studio.state()
        payload["lines"][0]["direction"] = "修改后保持"
        studio.put_state(payload)
        studio.open_chapter({"chapterId": "last-chapter", "rev": studio.state()["rev"]})
        self.work.activate("draft")
        self.work.activate(key)
        studio = self.work.studio
        self.assertEqual(studio.state()["chapterId"], "last-chapter")
        self.assertEqual(len(studio.state()["roles"]), 66)
        studio.open_chapter({"chapterId": "ls-0390", "rev": studio.state()["rev"]})
        self.assertEqual(studio.state()["lines"][0]["direction"], "修改后保持")
        studio.close_worker()
        self.work = Workspace(self.root / "home", RESOURCES)
        studio = self.work.studio
        self.assertEqual(len(studio.state()["roles"]), 66)
        # Test the batch's nonselected chapter validation without running TTS.
        with patch.object(studio, "_require_confirmed_voices"), \
                patch.object(studio, "models", return_value=[{"id": "qwen3", "available": True}]), \
                patch.object(studio.queue, "put"):
            studio.create_job({"kind": "chapter", "rev": studio.state()["rev"]}, target_chapter_id="last-chapter")
        self.assertEqual(len(studio.store["jobs"][-1]["snapshot"]["roles"]), 66)
        studio.store["jobs"][-1]["status"] = "failed"

    def test_transient_windows_reader_releases_atomic_target(self):
        from studio import server
        locked = PermissionError("shared read")
        locked.winerror = 32
        with patch.object(server, "_WINDOWS", True), patch.object(server.time, "sleep") as sleep, \
                patch.object(server.os, "replace", side_effect=[locked, None]) as replace:
            server.replace_state_file("pending", "current")
        self.assertEqual(replace.call_count, 2)
        sleep.assert_called_once()

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.env = patch.dict(os.environ, {"AIREAD_DESKTOP": "1"})
        self.env.start()
        self.addCleanup(self.env.stop)
        model_patch = patch.object(Studio, "models", return_value=[{"id": "qwen3", "available": False}])
        model_patch.start()
        self.addCleanup(model_patch.stop)
        self.work = Workspace(self.root / "home", RESOURCES)
        self.addCleanup(lambda: self.work.studio.close_worker())
        self.value, self.files = fixture()
        self.raw = pack(self.value, self.files)

    def test_import_duplicate_edit_restart_and_engine_reference_compatibility(self):
        original = self.work.studio.store_path.read_bytes()
        self.work.import_book(self.raw, "example.airead")
        first = self.work.config["active"]
        self.assertEqual(self.work.config["books"][first], "捞尸人")
        self.assertEqual(self.work.studio.state()["chapterId"], "ls-0390")
        self.assertEqual(self.work.studio.store["state"]["lines"], self.value["book"]["chapters"][0]["lines"])
        role = self.work.studio.store["state"]["roles"][0]
        anchor = engine._load_anchor(role)
        self.assertIsNotNone(anchor)
        self.assertTrue(engine._qwen_voice(role, anchor))
        # Imported anchors skip automatic voice design; missing roles may design.
        with patch.object(self.work.studio.desktop_renderer.tts, "synthesize", side_effect=AssertionError("must reuse")):
            self.assertEqual(self.work.studio.desktop_renderer.anchor(role, anchor, self.root, 0), anchor)
        self.work.studio.store["state"]["lines"][0].update(direction="用户后来修改", role="guest")
        self.work.studio._retain_active()
        self.work.studio._save()
        edited = self.work.studio.store_path.read_bytes()
        self.work.import_book(self.raw, "example.airead")
        second = self.work.config["active"]
        self.assertNotEqual(first, second)
        self.assertEqual((self.work.directory("draft") / "studio.json").read_bytes(), original)
        self.assertEqual((self.work.directory(first) / "studio.json").read_bytes(), edited)
        self.work.activate(first)
        self.assertEqual(self.work.studio.store["state"]["lines"][0]["direction"], "用户后来修改")
        self.work.studio.close_worker()
        self.work = Workspace(self.root / "home", RESOURCES)
        self.assertEqual(self.work.config["active"], first)
        self.assertEqual(self.work.studio.state()["lines"][0]["role"], "guest")
        self.assertTrue(engine._qwen_voice(role, engine._load_anchor(role)))

    def test_failed_activation_or_write_rolls_back_everything(self):
        config = copy.deepcopy(self.work.config)
        index = self.work.index.read_bytes()
        active = self.work.studio
        existing = {item.name for item in self.work.storage.paths["workspace"].iterdir()}
        for target in ("desktop.workspace.write_json", "desktop.workspace.Workspace._open"):
            with self.subTest(target=target):
                # The former fails while writing the staged manifest; the latter
                # fails after all voice files have been written.
                with patch(target, side_effect=OSError("injected disk failure")):
                    with self.assertRaises(OSError):
                        self.work.import_book(self.raw, "example.airead")
                self.assertEqual(self.work.config, config)
                self.assertEqual(self.work.index.read_bytes(), index)
                self.assertIs(self.work.studio, active)
                self.assertEqual(os.environ["AIREAD_DATA"], str(active.data_dir))
                self.assertEqual({item.name for item in self.work.storage.paths["workspace"].iterdir()}, existing)
                self.assertFalse(active.closed)

    def test_index_failure_restores_old_worker_and_removes_new_work(self):
        from desktop.workspace import write_json
        active = self.work.studio
        existing = {item.name for item in self.work.storage.paths["workspace"].iterdir()}
        def failing(path, value):
            if path == self.work.index:
                raise OSError("index full")
            return write_json(path, value)
        with patch("desktop.workspace.write_json", side_effect=failing):
            with self.assertRaises(OSError):
                self.work.import_book(self.raw, "example.airead")
        self.assertIs(self.work.studio, active)
        self.assertFalse(active.closed)
        self.assertEqual(os.environ["AIREAD_DATA"], str(active.data_dir))
        self.assertEqual(len(self.work.config["books"]), 1)
        self.assertEqual({item.name for item in self.work.storage.paths["workspace"].iterdir()}, existing)

    def test_running_job_blocks_import_before_writing(self):
        self.work.studio.store["jobs"].append({"status": "running"})
        try:
            with self.assertRaises(APIError) as error:
                self.work.import_book(self.raw, "example.airead")
            self.assertEqual(error.exception.status, 409)
        finally:
            self.work.studio.store["jobs"].clear()
        self.assertEqual(len(self.work.config["books"]), 1)

    def test_concurrent_imports_are_serialized_and_keep_both_copies(self):
        errors = []
        def run():
            try:
                self.work.import_book(self.raw, "same.airead")
            except Exception as error:
                errors.append(error)
        threads = [threading.Thread(target=run) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10)
            self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(len(self.work.config["books"]), 3)
        for key in self.work.config["books"]:
            self.assertTrue((self.work.directory(key) / "studio.json").is_file())
        self.assertEqual(json.loads(self.work.index.read_text(encoding="utf-8")), self.work.config)

    def test_imported_voice_is_used_in_real_render_pipeline(self):
        from studio.tests.test_desktop_render import FakeTTS, ffmpeg
        binary = ffmpeg()
        if not binary:
            self.skipTest("FFmpeg is unavailable")
        self.value, self.files = full_cast_fixture()
        self.work.import_book(pack(self.value, self.files), "same.airead")
        state = self.work.studio.store["state"]
        tts = FakeTTS()
        renderer = self.work.studio.desktop_renderer
        renderer._tts = tts
        directory = self.work.studio.data_dir / "render-check"
        with patch.dict(os.environ, {"AIREAD_FFMPEG": binary}):
            result = renderer(state, "line", state["lines"][0]["id"], directory, lambda *args: None)
        self.assertGreater(result["duration"], 0)
        self.assertTrue((directory / "audio.mp3").is_file())
        self.assertEqual(len(tts.calls), 1)  # Clone the cue; no new voice design.
        self.assertEqual(len(state["roles"]), 66)
        self.assertEqual(tts.calls[0][1]["role"]["id"], "role-65")
        self.assertEqual(tts.calls[0][1]["reference_text"], self.value["voices"][-1]["text"])
        self.assertEqual(hashlib.sha256(tts.calls[0][1]["reference"].read_bytes()).hexdigest(), self.value["voices"][-1]["sha256"])

    def test_raw_http_import_and_existing_txt_epub_contract(self):
        class Models:
            def status(self):
                return {"ready": False}
        service = DesktopServer(self.work, Models())
        thread = threading.Thread(target=service.serve_forever, daemon=True)
        thread.start()
        try:
            epub = io.BytesIO()
            with zipfile.ZipFile(epub, "w") as archive:
                archive.writestr("META-INF/container.xml", '<container><rootfiles><rootfile full-path="book.opf"/></rootfiles></container>')
                archive.writestr("book.opf", '<package><metadata><title>EPUB测试</title></metadata><manifest><item id="ch" href="ch.xhtml" media-type="application/xhtml+xml"/></manifest><spine><itemref idref="ch"/></spine></package>')
                archive.writestr("ch.xhtml", "<html><body><h1>第一章</h1><p>完整的电子书正文。</p></body></html>")
            full_value, full_files = full_cast_fixture()
            for name, raw in (("全书.airead", pack(full_value, full_files)), ("单章.airead", self.raw), ("普通.txt", "第一章\n原有文本导入。".encode()), ("普通.epub", epub.getvalue())):
                # Match the desktop upload timeout. A 66-voice pack performs
                # 198 durable file flushes and can exceed 10s on a hard disk.
                connection = http.client.HTTPConnection("127.0.0.1", service.server_port, timeout=120)
                try:
                    connection.request("POST", "/desktop/books/import?name=" + quote(name), raw,
                                       {"Cookie": f"{service.cookie}={service.secret}", "Origin": f"http://{service.netloc}",
                                        "Content-Type": "application/octet-stream"})
                    response = connection.getresponse()
                    body = json.loads(response.read())
                finally:
                    connection.close()
                self.assertEqual(response.status, 200, body)
                self.assertEqual(service.studio, self.work.studio)
                self.assertEqual(body["active"], self.work.config["active"])
                self.assertIn("books", body)
            self.assertEqual(len(self.work.config["books"]), 5)
        finally:
            service.shutdown()
            service.server_close()
            thread.join(3)


if __name__ == "__main__":
    unittest.main()
