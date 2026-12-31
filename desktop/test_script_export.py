"""Round-trip edited scripts without modifying the original book or its voices."""
import copy
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from desktop import script_export
from desktop.launcher import RESOURCES
from desktop.script_export import export_script
from desktop.script_pack import ScriptPack
from desktop.test_script_pack import fixture, pack
from desktop.test_story_http import NOVEL
from desktop.workspace import Workspace
from studio.server import APIError


class ExportTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.work = Workspace(Path(temp.name), RESOURCES)
        self.addCleanup(lambda: self.work.studio.close_worker())

    def load(self, raw=None):
        if raw is None:
            self.work.import_book(NOVEL.encode(), "雾港.txt")
        else:
            self.work.import_book(raw, "剧本.airead")
        return self.work.studio

    def target(self, **extra):
        status = self.work.studio.story.status(compact=True)
        return dict({key: status[key] for key in ("bookId", "chapterId", "rev")}, **extra)

    def test_edited_text_acting_and_cast_survive_reimport_as_independent_work(self):
        studio = self.load()
        edited = copy.deepcopy(studio.store["state"])
        edited["lines"][0].update(storyLocked=True, emotion="afraid", intensity=86,
                                  text="风向变了！", direction="几乎是耳语")
        edited["roles"][0]["aliases"] = [f"讲述者{index}" for index in range(64)]
        studio.put_state(edited)
        studio.store["state"]["roleBindings"] = {"x": "PRIVATE_REFERENCE"}
        studio.store["state"]["comparisonReferences"] = {"x": "PRIVATE_REFERENCE"}
        before = copy.deepcopy(studio.store)
        source = studio.book.id
        raw, chapters, lines = export_script(studio, self.target(chapterRange=None))
        self.assertEqual(studio.store, before)
        self.assertEqual(chapters, 2)
        self.assertNotIn("PRIVATE_REFERENCE", str(ScriptPack(raw).book))
        self.assertEqual(ScriptPack(raw).voices, [])
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            self.assertEqual(z.namelist(), ["manifest.json"])
        restored = self.load(raw)
        self.assertNotEqual(restored.book.id, source)
        self.assertIn(source, self.work.config["books"])
        self.assertEqual(restored.store["state"]["lines"], edited["lines"])
        self.assertEqual(restored.store["state"]["roles"], edited["roles"])
        self.assertEqual(lines, sum(len(c["lines"]) for c in restored.book.chapters.values()))
        self.assertIn("风向变了！", next(iter(restored.book.chapters.values()))["text"])

    def test_directed_text_model_and_silent_alias_only_if_still_exact(self):
        data, files = fixture()
        data["book"]["roles"][1]["aliases"] = ["主母"]
        chapter = data["book"]["chapters"][0]
        chapter.update(text="主母：夜色深了。\n新的故事开始。", model="indextts25",
                       nonSpoken=[{"paragraph": 0, "start": 0, "end": 3, "text": "主母：",
                                   "reason": "speaker_label", "role": "guest"}])
        chapter["lines"][0]["role"] = "guest"
        studio = self.load(pack(data, files))
        raw, _, _ = export_script(studio, self.target())
        result = ScriptPack(raw)
        self.assertEqual(result.voices, [])
        self.assertEqual(result.book["chapters"][0], chapter)
        edited = copy.deepcopy(studio.store["state"])
        edited["lines"][0]["role"] = "new-role"
        studio.put_state(edited)
        raw, _, _ = export_script(studio, self.target())
        changed = ScriptPack(raw).book["chapters"][0]
        self.assertNotIn("nonSpoken", changed)
        self.assertNotIn("主母：", changed["text"])
        self.assertEqual(changed["lines"], edited["lines"])
        self.assertEqual(changed["model"], "indextts25")

    def test_range_order_stale_revision_and_lazy_chapters(self):
        studio = self.load()
        first, last = studio.book.chapters
        for extra in ({"bookId": "elsewhere"}, {"chapterId": last}, {"rev": True}, {"rev": -1},
                      {"chapterRange": {}}, {"includeAudio": True},
                      {"chapterRange": {"startChapterId": last, "endChapterId": first}}):
            with self.subTest(extra=extra), self.assertRaises(APIError):
                export_script(studio, self.target(**extra))
        before = copy.deepcopy(studio.store)
        raw, count, _ = export_script(studio, self.target(
            chapterRange={"startChapterId": last, "endChapterId": last}))
        self.assertEqual(count, 1)
        self.assertEqual(ScriptPack(raw).book["chapters"][0]["id"], last)
        self.assertEqual(studio.store, before)
        self.assertEqual(ScriptPack(export_script(studio, self.target())[0]).book["chapters"][0]["id"], first)

    def test_partial_or_oversize_results_are_never_sent(self):
        studio = self.load()
        for attr in ("MANIFEST_LIMIT", "TOTAL_LINE_LIMIT"):
            with patch.object(script_export, attr, 1), self.assertRaises(APIError) as caught:
                export_script(studio, self.target(chapterRange=None))
            self.assertEqual(caught.exception.status, 413)
        for text in ("字" * 2401, ""):
            current = copy.deepcopy(studio.store["state"])
            current["lines"] = [dict(current["lines"][0], text=text)]
            studio.put_state(current)
            with self.assertRaisesRegex(APIError, "无法导出"):
                export_script(studio, self.target())

    def test_interleaved_edit_rejects_entire_package(self):
        studio = self.load()
        original = script_export._chapter

        def change(*args):
            studio.put_state(copy.deepcopy(studio.store["state"]))
            return original(*args)

        with patch.object(script_export, "_chapter", change), self.assertRaises(APIError) as caught:
            export_script(studio, self.target())
        self.assertEqual(caught.exception.status, 409)
