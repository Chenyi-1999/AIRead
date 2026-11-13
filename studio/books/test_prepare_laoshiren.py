"""Checked chapter scripts apply only to their exact source edition."""
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import prepare_laoshiren as prepare


class PreparedChapterTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.epub = self.root / "book.epub"
        self.source = '<html><body><h1>第两百零八章</h1><p>李追远：“走吧。”</p></body></html>'.encode()
        self.first_lines = [{"id": "ls01-001", "role": "ls-nar", "text": "首章正文。", "direction": "自然。"}]
        self.roles = [{"id": "ls-nar", "name": "旁白", "sample": "原参照。"}]
        self.additions = [{"id": "actor-" + str(i), "name": "角色" + str(i), "sample": "参照。"} for i in range(5)]
        self.prepared = {
            "id": "ls-0208", "name": "第两百零八章", "text": '李追远：“走吧。”',
            "source": {"epubEntry": "OEBPS/chapter208.html", "sha256": hashlib.sha256(self.source).hexdigest()},
            "newRoles": self.additions,
            "lines": [{"id": "ls208-001", "role": "actor-0", "text": "走吧。", "direction": "平静。"}],
        }
        (self.root / "laoshiren_cast.json").write_text(json.dumps(self.roles), encoding="utf-8")
        (self.root / "laoshiren_ch208.json").write_text(json.dumps(self.prepared), encoding="utf-8")
        self.here = patch.object(prepare, "HERE", self.root)
        self.here.start()
        self.addCleanup(self.here.stop)
        self.directed = patch.object(prepare, "directed", return_value=self.first_lines)
        self.first = self.directed.start()
        self.addCleanup(self.directed.stop)

    def write_book(self, chapter208):
        entries = [(0, "序"), (1, "第一章"), (208, "第两百零八章"), (209, "第两百零九章")]
        container = '<container><rootfiles><rootfile full-path="OEBPS/content.opf"/></rootfiles></container>'
        manifest = '<item id="toc" href="toc.ncx" media-type="application/x-dtbncx+xml"/>'
        manifest += "".join(f'<item id="c{i}" href="chapter{i}.html" media-type="application/xhtml+xml"/>' for i, _ in entries)
        spine = "".join(f'<itemref idref="c{i}"/>' for i, _ in entries)
        opf = f'<package><manifest>{manifest}</manifest><spine toc="toc">{spine}</spine></package>'
        points = "".join(f'<navPoint><navLabel><text>{name}</text></navLabel><content src="chapter{i}.html"/></navPoint>' for i, name in entries)
        with zipfile.ZipFile(self.epub, "w") as book:
            book.writestr("META-INF/container.xml", container)
            book.writestr("OEBPS/content.opf", opf)
            book.writestr("OEBPS/toc.ncx", f"<ncx><navMap>{points}</navMap></ncx>")
            for index, name in entries:
                content = chapter208 if index == 208 else f"<html><body><h1>{name}</h1><p>原文{index}。</p></body></html>".encode()
                book.writestr(f"OEBPS/chapter{index}.html", content)

    def test_exact_source_adds_roles_and_script_without_changing_other_chapters(self):
        self.write_book(self.source)
        result = prepare.build(self.epub)
        chapters = result["chapters"]
        self.assertEqual([row["id"] for row in chapters], ["ls-0000", "ls-0001", "ls-0208", "ls-0209"])
        self.assertEqual([row["text"] for row in chapters], ["原文0。", "原文1。", self.prepared["text"], "原文209。"])
        self.assertEqual(chapters[1]["lines"], self.first_lines)
        self.assertEqual(chapters[2]["lines"], self.prepared["lines"])
        self.assertEqual(len(result["roles"]), 6)
        self.assertTrue(all("sample" not in row for row in result["roles"]))
        self.first.assert_called_once_with(["原文1。"])

    def test_other_edition_neither_adds_roles_nor_applies_checked_script(self):
        self.write_book(self.source.replace("走吧".encode(), "留下".encode()))
        result = prepare.build(self.epub)
        chapter = result["chapters"][2]
        self.assertEqual(chapter["text"], '李追远：“留下。”')
        self.assertNotIn("lines", chapter)
        self.assertEqual(result["roles"], [{"id": "ls-nar", "name": "旁白"}])
        self.assertEqual(result["chapters"][1]["lines"], self.first_lines)

    def test_source_fingerprint_must_match_even_if_display_text_matches(self):
        self.write_book(self.source.replace(b"<body>", b'<body class="other-edition">'))
        result = prepare.build(self.epub)
        self.assertEqual(result["chapters"][2]["text"], self.prepared["text"])
        self.assertNotIn("lines", result["chapters"][2])
        self.assertEqual(len(result["roles"]), 1)


if __name__ == "__main__":
    unittest.main()
