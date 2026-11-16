"""Chapter 390 annotation and actual-source import regressions.

No literary text is stored in these tests. Actual-source cases use the user's
local attachment (or AIREAD_LAOSHI_EPUB), and skip when it is unavailable.
"""
import collections
import copy
import io
import json
import os
from pathlib import Path
import sys
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from studio.book_import import Prose, decode
from studio.books import prepare_laoshiren_ch208 as chapter208
from studio.books import prepare_laoshiren_ch390 as chapter390
from desktop.script_pack import ScriptPack


class AnnotationTests(unittest.TestCase):
    def test_every_paragraph_has_a_reviewed_direction(self):
        rows = chapter390._directions()
        self.assertEqual(set(rows), set(range(1, 309)))
        self.assertTrue(all(value.strip() for values in rows.values() for value in values))

    def test_missing_direction_is_rejected(self):
        previous = chapter390._DIRECTIONS
        try:
            chapter390._DIRECTIONS = "\n".join(
                row for row in previous.splitlines() if not row.startswith("308 ")
            )
            with self.assertRaisesRegex(ValueError, "不完整"):
                chapter390._directions()
        finally:
            chapter390._DIRECTIONS = previous

    def test_another_source_edition_is_rejected(self):
        content = io.BytesIO()
        with zipfile.ZipFile(content, "w") as archive:
            archive.writestr(chapter390.ENTRY, "<p>different edition</p>")
        content.seek(0)
        with self.assertRaisesRegex(ValueError, "版本"):
            chapter390.build(content)


class ActualSourceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        configured = os.environ.get("AIREAD_LAOSHI_EPUB")
        epub = Path(configured) if configured else next((ROOT / ".codex-attachments").rglob("*.epub"), None)
        if epub is None or not epub.is_file():
            raise unittest.SkipTest("Local source EPUB is unavailable")
        cls.epub = epub
        cls.chapter = chapter390.build(epub)
        roles = json.loads((ROOT / "studio/books/laoshiren_cast.json").read_text(encoding="utf-8"))
        roles += chapter208.NEW_ROLES + chapter390.NEW_ROLES
        used = {line["role"] for line in cls.chapter["lines"]}
        cls.manifest = {
            "format": "airead-script-pack", "version": 1,
            "book": {"id": "laoshiren-390-regression", "title": "捞尸人", "model": "qwen3",
                     "roles": [role for role in roles if role["id"] in used], "chapters": [cls.chapter]},
            "voices": [],
        }

    def test_exact_independent_source_coverage(self):
        with zipfile.ZipFile(self.epub) as archive:
            raw = archive.read(chapter390.ENTRY)
        parser = Prose()
        parser.feed(decode(raw))
        parser.close()
        paragraphs = [part.strip() for part in "".join(parser.parts).splitlines() if part.strip()][1:]
        self.assertEqual("\n".join(paragraphs), self.chapter["text"])
        for item in self.chapter["nonSpoken"]:
            index = item["paragraph"]
            self.assertEqual(paragraphs[index][item["start"]:item["end"]], item["text"])
            self.assertEqual(item["start"], 0)
            paragraphs[index] = paragraphs[index][item["end"]:]
        self.assertEqual("".join(paragraphs), "".join(line["text"] for line in self.chapter["lines"]))

    def test_source_spans_cover_each_paragraph_exactly_once(self):
        paragraphs = self.chapter["text"].splitlines()
        spans = collections.defaultdict(list)
        for line in self.chapter["lines"]:
            note = self.chapter["lineNotes"][line["id"]]
            index = note["paragraph"] - 1
            spans[index].append((note["start"], note["end"]))
            self.assertEqual(paragraphs[index][note["start"]:note["end"]], line["text"])
        for item in self.chapter["nonSpoken"]:
            spans[item["paragraph"]].append((item["start"], item["end"]))
        for index, paragraph in enumerate(paragraphs):
            cursor = 0
            for start, end in sorted(spans[index]):
                self.assertEqual(start, cursor)
                cursor = end
            self.assertEqual(cursor, len(paragraph))

    def test_dialogue_and_continuations_use_reviewed_speakers(self):
        continuations = 0
        for line in self.chapter["lines"]:
            note = self.chapter["lineNotes"][line["id"]]
            if note["kind"] in {"dialogue", "continued_dialogue"}:
                self.assertEqual(line["role"], chapter390.DIALOGUE[note["paragraph"]])
                continuations += note["kind"] == "continued_dialogue"
            else:
                self.assertEqual(line["role"], "ls-nar")
        self.assertEqual(continuations, 8)
        self.assertEqual(collections.Counter(line["role"] for line in self.chapter["lines"]),
                         {"ls-nar": 289, "ls-liuyumei": 17, "ls-zhaoyi": 7,
                          "ls-liuting": 2, "ls-xiaoyuan": 2})

    def test_internal_reflections_and_sounds_are_not_dialogue(self):
        for index in (63, 70, 84, 93, 115, 168, 195, 203, 254, 258, 293):
            lines = self._paragraph_lines(index)
            self.assertTrue(lines)
            self.assertTrue(all(line["role"] == "ls-nar" for line in lines))
        for index in chapter390.SOUND_WORDS:
            self.assertTrue(all(self.chapter["lineNotes"][line["id"]]["kind"] == "onomatopoeia"
                                for line in self._paragraph_lines(index)))

    def test_actions_survive_and_only_five_exact_labels_are_omitted(self):
        self.assertEqual([item["paragraph"] for item in self.chapter["nonSpoken"]],
                         [111, 161, 163, 168, 240])
        self.assertEqual([item["text"] for item in self.chapter["nonSpoken"]],
                         list(chapter390.SPEAKER_LABELS.values()))
        for index in (158, 159, 163, 166):
            lines = self._paragraph_lines(index)
            self.assertEqual(lines[0]["role"], "ls-nar")
            self.assertTrue(lines[0]["text"].endswith("："))
            self.assertNotEqual(lines[1]["role"], "ls-nar")

    def test_every_line_has_individual_direction_and_stable_id(self):
        lines = self.chapter["lines"]
        self.assertEqual(self.chapter["id"], "ls-0390")
        self.assertEqual(len(lines), 317)
        self.assertEqual(len({line["id"] for line in lines}), 317)
        self.assertEqual(len({line["direction"] for line in lines}), 317)
        self.assertTrue(all(line["direction"].strip() and len(line["direction"]) <= 300 for line in lines))
        self.assertFalse(any(line["text"] == self.chapter["name"] for line in lines))
        required = {"id", "name", "gender", "voice", "traits", "speed", "pause", "gain", "seed", "color"}
        self.assertTrue(all(required <= role.keys() for role in self.chapter["newRoles"]))

    def test_actual_chapter_import_contract(self):
        book, voices = ScriptPack._manifest(copy.deepcopy(self.manifest))
        self.assertEqual(len(book["chapters"][0]["lines"]), 317)
        self.assertEqual(book["chapters"][0]["nonSpoken"], self.chapter["nonSpoken"])
        self.assertIn("主母", next(role for role in book["roles"] if role["id"] == "ls-liuyumei")["aliases"])
        self.assertEqual(voices, [])

    def test_wrong_alias_speaker_is_rejected(self):
        manifest = copy.deepcopy(self.manifest)
        manifest["book"]["chapters"][0]["nonSpoken"][-1]["role"] = "ls-zhaoyi"
        with self.assertRaises(ValueError):
            ScriptPack._manifest(manifest)

    def test_metadata_cannot_hide_a_literary_character(self):
        manifest = copy.deepcopy(self.manifest)
        omitted = manifest["book"]["chapters"][0]["nonSpoken"][0]
        omitted["end"] += 1
        omitted["text"] += self.chapter["text"].splitlines()[omitted["paragraph"]][omitted["end"] - 1]
        with self.assertRaises(ValueError):
            ScriptPack._manifest(manifest)

    def test_spoken_character_deletion_is_rejected(self):
        manifest = copy.deepcopy(self.manifest)
        line = manifest["book"]["chapters"][0]["lines"][0]
        line["text"] = line["text"][1:]
        with self.assertRaises(ValueError):
            ScriptPack._manifest(manifest)

    def _paragraph_lines(self, index):
        return [line for line in self.chapter["lines"]
                if self.chapter["lineNotes"][line["id"]]["paragraph"] == index]


if __name__ == "__main__":
    unittest.main()
