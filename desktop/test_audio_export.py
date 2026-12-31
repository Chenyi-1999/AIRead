"""Publication is independent from the immutable working-library audio."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from desktop.audio_export import default_directory, output_directory, publish_chapter
from desktop.storage import Storage
from studio.audio_names import audio_names


class ChapterOutputTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.file = self.root / "audio.mp3"
        self.file.write_bytes(b"chapter-one")
        self.out = self.root / "成品"
        self.job = {"kind": "chapter", "snapshot": {"title": "绍宋 · 第一章 明道宫", "chapter": "第一章 明道宫"}}

    def test_readable_names_and_folders(self):
        self.assertEqual(audio_names(self.job), ("绍宋", "绍宋 - 第001章 明道宫.mp3"))
        job = {"kind": "line", "lineId": "b", "model": "indextts25",
               "snapshot": {"title": "书名 · 第12–99章", "chapter": "第二十四回：出门/回家",
                            "lines": [{"id": "a"}, {"id": "b", "role": "r"}], "roles": [{"id": "r", "name": "旁白"}]}}
        self.assertEqual(audio_names(job), ("书名", "书名 - 第024回 出门 回家 - 第002句 旁白 - IndexTTS2.5.mp3"))
        self.assertEqual(audio_names(dict(self.job, chapter="序章"))[1], "绍宋 - 序章.mp3")
        for title in ("", "NUL", "cOn.txt", "AUX.", "..", "../bad/../../", r"\\?\D:\other", "A" * 500):
            job = {"kind": "chapter", "snapshot": {"title": title, "chapter": r"音乐?*../:\章节"}}
            destination, _ = publish_chapter(self.out, job, self.file)
            self.assertEqual(destination.resolve().parent.parent, self.out)
            self.assertNotRegex(destination.name, r'[<>:"/\\|?*]')

    def test_duplicate_is_idempotent_and_different_content_adds_version(self):
        original, created = publish_chapter(self.out, self.job, self.file)
        self.assertTrue(created)
        self.assertEqual(publish_chapter(self.out, self.job, self.file), (original, False))
        self.file.write_bytes(b"chapter-two")
        later, created = publish_chapter(self.out, self.job, self.file)
        self.assertTrue(created)
        self.assertEqual(later.name, "绍宋 - 第001章 明道宫（第2版）.mp3")
        self.assertEqual(original.read_bytes(), b"chapter-one")
        self.assertEqual(publish_chapter(self.out, self.job, self.file), (later, False))
        self.assertEqual(set(original.parent.iterdir()), {original, later})

    def test_publisher_cleans_incomplete_files_and_never_publishes_auditions(self):
        with patch("desktop.audio_export.shutil.copyfileobj", side_effect=OSError("full")):
            with self.assertRaises(OSError):
                publish_chapter(self.out, self.job, self.file)
        with self.assertRaises(ValueError):
            publish_chapter(self.out, dict(self.job, kind="line"), self.file)
        self.assertFalse(any(path.is_file() for path in self.out.rglob("*")))
        self.assertEqual(self.file.read_bytes(), b"chapter-one")

    def test_custom_output_is_immediate_and_independent_of_pending_relocation(self):
        home = self.root / "Data" / "AIReadStudio-Preview"
        home.mkdir(parents=True)
        models = self.root / "Models"
        models.mkdir()
        self.assertEqual(default_directory(home), self.out)
        with patch.dict(os.environ, {"AIREAD_MODELS": str(models)}):
            storage = Storage(home)
            output = self.root / "成片"
            storage.schedule(storage.status()["paths"], output=str(output))
            self.assertEqual(Storage(home).output_directory(), output)
            self.assertFalse(storage.status()["pendingRestart"])
            self.assertTrue(output.is_dir())
            for invalid in ("", ".", str(self.root), str(models / "内嵌"), str(self.file),
                            str(home / "books" / "child"), str(self.root / ".." / "outside")):
                with self.assertRaises(ValueError):
                    output_directory(invalid, storage.paths.values())
            storage.schedule(None)
            self.assertEqual(Storage(home).output_directory(), output)


if __name__ == "__main__":
    unittest.main()
