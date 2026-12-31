"""Check decisions and the real EPUB → edition → review → import round trip."""
import csv
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from zipfile import ZipFile

from acting import annotate
from director import packets, perspective_rows, validate_perspectives
from make_script import check_edits, read_reviews
from prepare_source import merge_chapters, select_chapters

SCRIPTS = Path(__file__).resolve().parent
ROOT = SCRIPTS.parents[2]
ROLE = dict(voice="中年男声", gender="男", traits="沉稳", speed=1, gain=0, pause=100, seed=42, color="#abc")
CAST = {k: dict(ROLE, id=k, name=name) for k, name in
        [("n", "旁白"), ("a", "陆川"), ("b", "老吴"), ("s", "通用配角")]}


def line(key, role, text, **kw):
    return dict(dict(id=key, role=role, text=text, direction=""), **kw)


def chapter(cid, lines):
    return dict(id=cid, name="第一章", lines=lines, text="\n".join(l["text"] for l in lines))


def edit(target, listener="b"):
    return dict(line=target["id"], text=target["text"], evidence=[target["id"]],
                note="对方刚刚打断问话，先听回答。", direction="把‘谁’字读清，收声等回答。",
                perspective=dict(listener=listener, intent="试探", inner="存疑", outward="平静", knowledge=[]))


class ReviewTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.d = Path(self.tmp.name)
        self.one = chapter("a", [line("l", "a", "陆川已看过来信。")])
        self.two = chapter("b", [line("l", "a", "“是谁？”"), line("m", "b", "“我。”")])
        self.entry = edit(self.two["lines"][0])
        self.reviews = {"b": {"entries": [self.entry]}}

    def validate(self):
        validate_perspectives([self.one, self.two], CAST, self.reviews)

    def test_source_bound_no_future_knowledge_but_later_attribution_allowed(self):
        self.entry["evidence"] = ["m"]
        ref = dict(chapter="a", line="l", text=self.one["text"], via="陆川亲自读信")
        self.entry["perspective"]["knowledge"] = [ref]
        self.validate()
        for bad in [dict(ref, text="错版"), dict(ref, via=""),
                    dict(ref, chapter="b", line="m", text="“我。”"),
                    dict(ref, chapter="b", line="l", text="“是谁？”")]:
            self.entry["perspective"]["knowledge"] = [bad]
            with self.assertRaises(ValueError):
                self.validate()

    def test_listener_and_missing_context(self):
        for wrong in ("unknown", "a", 0):
            self.entry["perspective"]["listener"] = wrong
            with self.assertRaises(ValueError):
                self.validate()
        self.entry["perspective"]["listener"] = None
        self.validate()
        self.entry["evidence"] = []
        with self.assertRaises(ValueError):
            self.validate()

    def test_relationship_direction_shared_roles_and_unknown_listeners(self):
        history = {}
        def prior(speaker, listener):
            row = chapter("b", [line("l", speaker, "“是谁？”")])
            events = [dict(start=0, end=0, id="event")]
            return next(perspective_rows(2, row, CAST, events, {"l": edit(row["lines"][0], listener)}, history))[-3]
        for pair in [("a", "b"), ("b", "a"), ("s", "a"), ("s", "a"), ("b", None), ("b", None)]:
            self.assertEqual(prior(*pair), "")
        self.assertEqual(prior("a", "b"), "b/l")

    def test_unreviewed_speaker_annotation_not_silently_resolved(self):
        target = self.two["lines"][0]
        target["direction"] = "发言人待复核。"
        with self.assertRaises(ValueError):
            self.validate()
        fixed = check_edits(self.two, self.reviews["b"], CAST)
        self.assertIn("待复核", fixed["l"]["direction"])
        self.entry["speaker_confirmed"] = True
        self.validate()
        self.assertNotIn("待复核", check_edits(self.two, self.reviews["b"], CAST)["l"]["direction"])
        self.entry["evidence"] = []
        with self.assertRaises(ValueError):
            check_edits(self.two, self.reviews["b"], CAST)

    def test_no_cross_contamination_of_editorial_word_or_false_alarm(self):
        lines = [line("l", "a", "“是谁？”", delivery="turn"), line("m", "a", "“知道了。”"),
                 line("q", "b", "“他当年喊过‘救命！’”")]
        event = dict(start=0, end=2, id="event", phase="neutral", evidence=["l"])
        self.entry["after"] = "暂时观望"
        c = dict(chapter("b", lines), _editorial={"l": self.entry})
        result, changes = annotate(c, [event], CAST, {})
        self.assertEqual(result[0]["delivery"], "turn")
        self.assertNotIn("‘谁’", result[1]["direction"])
        self.assertNotEqual(result[2]["delivery"], "urgent")
        self.assertEqual([r["speaker"] for r in changes], ["a"])

    def test_locked_line_preserved_and_explicit_emotion_validated(self):
        target = self.two["lines"][0]
        target["storyLocked"] = True
        events = [dict(start=0, end=1, id="event", phase="neutral", evidence=["l"])]
        self.assertEqual(annotate(self.two, events, CAST, {})[0][0], target)
        with self.assertRaises(ValueError):
            check_edits(self.two, self.reviews["b"], CAST)
        target.pop("storyLocked")
        for bad in (True, -1, 101, 2.3, None):
            self.entry.update(emotion="calm", intensity=bad)
            with self.assertRaises(ValueError):
                check_edits(self.two, self.reviews["b"], CAST)

    def test_packet_has_bounded_context_and_preserves_source(self):
        self.one["lines"].append(line("s", "s", "“好。”"))
        self.two["lines"][0]["direction"] = "角色待复核"
        third = chapter("c", [line("l", "b", "“你可听说了？”")])
        book = dict(chapters=[self.one, self.two, third], roles=list(CAST.values()))
        [item] = packets(book, 2, 2)
        self.assertEqual(item["previous_turns"]["a"]["chapter"], "a")
        self.assertNotIn("s", item["previous_turns"])
        self.assertEqual(item["next_head_for_attribution_only"], third["lines"])
        self.assertIn("说话人待复核", item["lines"][0]["hints"])
        self.assertNotIn("hints", self.two["lines"][0])
        with self.assertRaises(ValueError):
            list(packets(book, 2, 4))

    def test_merge_refuses_duplicate_and_missing_ids_or_changed_text(self):
        f = self.d/"c.jsonl"
        for rows in [[self.one], [self.one, self.one], [self.one, dict(self.two, text="丢字")]]:
            f.write_text("\n".join(map(json.dumps, rows)), encoding="utf8")
            with self.assertRaises(ValueError):
                merge_chapters([self.one, self.two], [f])

    def test_selector_uses_original_entry_numbers_and_rejects_overlap(self):
        chapters = [self.one, self.two, chapter("d", [])]
        self.assertEqual(select_chapters(chapters, "1,3"), [chapters[0], chapters[2]])
        self.assertEqual(select_chapters(chapters, "2-3"), chapters[1:])
        for bad in ("1,1", "1-2,2", "2-1", "3,2", "0", "3-4", ""):
            with self.assertRaises(ValueError):
                select_chapters(chapters, bad)

    def test_review_fingerprint_and_duplicate_key(self):
        f = self.d/"draft.json"
        for raw in ['{"source_sha256":"other","chapters":{}}', '{"chapters":{"b":{},"b":{}}}']:
            f.write_text(raw, encoding="utf8")
            with self.assertRaises(ValueError):
                read_reviews([f], "current")

    def invoke(self, script, *args, ok=True):
        proc = subprocess.run([sys.executable, "-B", "-X", "utf8", str(SCRIPTS/script), *map(str, args),
                               "--studio-root", str(ROOT)], cwd=self.d, capture_output=True,
                              encoding="utf-8", timeout=45)
        self.assertEqual(proc.returncode == 0, ok, proc.stderr[-1200:])
        return proc

    @unittest.skipUnless((ROOT/"desktop/script_pack.py").exists(), "needs AIRead source")
    def test_epub_two_batches_repeated_titles_review_locks_and_real_import(self):
        with ZipFile(self.d/"book.epub", "w") as epub:
            epub.writestr("META-INF/container.xml", '<container><rootfile full-path="b.opf"/></container>')
            epub.writestr("b.opf", '<package><metadata><title>旧桥</title></metadata><manifest>'
                          '<item id="p" href="1.xhtml" media-type="application/xhtml+xml"/>'
                          '<item id="q" href="2.xhtml" media-type="application/xhtml+xml"/>'
                          '</manifest><spine><itemref idref="p"/><itemref idref="q"/></spine></package>')
            epub.writestr("1.xhtml", "<h1>第一章</h1><p>陆川已看过来信。</p>")
            epub.writestr("2.xhtml", "<h1>第一章</h1><p>“是谁？”</p><p>“我。”</p>")
        self.invoke("prepare_source.py", "extract", "book.epub", "rows")
        a, b = map(json.loads, (self.d/"rows").read_text(encoding="utf8").splitlines())
        a.update(lines=[dict(self.one["lines"][0], storyLocked=True)], model="indextts25")
        b.update(lines=self.two["lines"])
        b["lines"][0]["direction"] = "人物待复核。"
        for file, data in [("a", a), ("b", b), ("cast.json", {"roles": list(CAST.values())})]:
            (self.d/file).write_text(json.dumps(data), encoding="utf8")
        self.invoke("prepare_source.py", "pack", "book.epub", "base.airead", "--cast", "cast.json",
                    "--lines", "b", "--lines", "a", "--model", "indextts2")
        self.invoke("prepare_source.py", "pack", "book.epub", "only.airead", "--cast", "cast.json",
                    "--lines", "b", "--select", "2")
        self.invoke("make_script.py", "only.airead", "single", "--epub", "book.epub")
        single = json.loads((self.d/"single/制作核验.json").read_text(encoding="utf-8"))
        self.assertEqual((single["epub_total_entries"], single["epub_verified_indices"]), (2, [2]))
        self.invoke("director.py", "base.airead", "batch", "--start", "2")
        review = json.loads((self.d/"batch/校读.json").read_text(encoding="utf8"))
        self.assertEqual(list(review["chapters"]), ["ch-0002"])
        self.assertEqual(review["source_sha256"], hashlib.sha256((self.d/"base.airead").read_bytes()).hexdigest())
        result = self.invoke("make_script.py", "base.airead", "blocked", "--require-resolved", ok=False)
        self.assertIn("说话人待核", result.stderr)
        self.assertFalse((self.d/"blocked").exists())
        self.entry.update(speaker_confirmed=True, emotion="calm", intensity=32)
        review["chapters"]["ch-0002"]["entries"] = [self.entry]
        (self.d/"review").write_text(json.dumps(review), encoding="utf8")
        self.invoke("make_script.py", "base.airead", "done", "--require-resolved", "--epub", "book.epub",
                    "--review", "review")
        with ZipFile(self.d/"done/全书情节版.airead") as package:
            book = json.loads(package.read("manifest.json"))["book"]
        first, second = book["chapters"]
        self.assertEqual([first["model"], second["model"]], ["indextts25", "indextts2"])
        self.assertEqual(first["lines"], a["lines"])
        self.assertEqual(second["lines"][0]["intensity"], 32)
        self.assertNotIn("perspective", second["lines"][0])
        with (self.d/"done/人物视角.csv").open(encoding="utf-8-sig") as ledger:
            [row] = csv.DictReader(ledger)
        self.assertEqual((row["人物"], row["听话人"], row["内心"]), ("陆川", "老吴", "存疑"))
        report = json.loads((self.d/"done/制作核验.json").read_text(encoding="utf8"))
        self.assertTrue(report["studio_import_verified"])
        self.assertEqual((report["perspective_lines"], report["editorial_lines"], report["automatic_lines"],
                          report["locked_lines"], report["pending_speaker_lines"]), (1, 1, 1, 1, 0))
