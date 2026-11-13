"""Model-free regressions for the native chapter producer and resume receipts."""
import contextlib
import copy
import json
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import patch
import wave

sys.path.insert(0, str(Path(__file__).resolve().parent))
import record_qwen_chapter as recording


ENGINE = types.SimpleNamespace(
    _spoken_text=lambda text: text.replace("2", "二"),
    _has_speech=lambda text: any(char.isalnum() for char in text),
    _wave_stats=lambda path: recording.wav_info(path)["duration"],
)
STATE = {"model": "qwen3", "roles": [{"id": "actor", "seed": 42}], "lines": [
    {"id": "ls0208-001", "role": "actor", "text": "第2句。", "direction": "平静"},
    {"id": "ls0208-002", "role": "actor", "text": "……", "direction": "转场"},
    {"id": "ls0208-003", "role": "actor", "text": "明白！", "direction": "坚定"},
]}


def write_wav(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as output:
        output.setparams((1, 2, 24000, 0, "NONE", "not compressed"))
        output.writeframes(b"\x10\x00" * 1920)


class FakeOffline:
    def __init__(self, receipt=True, generated=2):
        self.receipt = receipt
        self.generated = generated
        self.calls = []

    def manifest(self, path):
        return recording.read(path)

    def locked(self, staging):
        staging.mkdir(parents=True, exist_ok=True)
        return contextlib.nullcontext()

    def execute(self, phase, manifest, binary, staging, runner):
        self.calls.append(phase)
        if phase == "decode":
            for item in manifest["segments"]:
                write_wav(staging / "segments" / item["id"] / "audio.wav")
        return 0

    def bind(self, manifest, binary, staging):
        return "bound-native-inputs"

    def codes_receipt(self, manifest, item, output, identity):
        return {"T": self.generated + 3, "seed_frames": 3}

    def audio_receipt(self, item, output, identity, meta):
        return self.receipt


class RecorderTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.work = self.root / "private"
        self.work.mkdir()
        recording.atomic(self.work / "state.json", STATE)
        self.recorder = recording.Recorder.__new__(recording.Recorder)
        producer = self.recorder
        producer.root = self.root
        producer.work = self.work
        producer.data = self.root / "studio/data"
        producer.qwen = self.root / "studio/qwen-cpu"
        producer.binary = producer.qwen / "build/qwen-offline"
        producer.model = producer.qwen / "model.gguf"
        producer.codec = producer.qwen / "codec.gguf"
        producer.state = copy.deepcopy(STATE)
        producer.state_sha = recording.sha(self.work / "state.json")
        producer.roles = {"actor": STATE["roles"][0]}
        producer.batch_size = 2
        producer.inputs = {}
        producer.engine = ENGINE
        producer.offline = FakeOffline()
        producer.refs = {"actor": {"profileIdentity": "profile-a", "referenceSha256": "voice-a",
                                   "text": "这是参考音。", "directory": self.work / "references"}}
        producer.model_lock = lambda: contextlib.nullcontext(7)
        producer.unchanged = lambda: None
        producer.recover_stale_lock = lambda staging: None

    def jobs(self, retry=None):
        return [self.recorder.bind_job(job) for job in recording.requests(STATE, ENGINE, retry)]

    def test_normalized_request_keeps_source_text_and_direction(self):
        jobs = self.jobs()
        self.assertEqual(len(jobs), 2)
        self.assertEqual(jobs[0]["text"], "第2句。")
        self.assertEqual(jobs[0]["spokenText"], "第二句。")
        self.assertEqual(jobs[0]["direction"], "平静")
        self.assertEqual(jobs[0]["seed"], 42)
        self.assertEqual(jobs[1]["index"], 2)

    def test_retry_selects_only_requested_lines_and_offsets(self):
        job = self.jobs([{"lineId": "ls0208-003", "seedOffset": 100}])[0]
        self.assertEqual((job["key"], job["seed"]), ("ls0208-003-r100", 142))
        self.assertEqual(self.jobs(["ls0208-001"])[0]["seed"], 413)
        for bad in [["../escape"], ["ls0208-001", "ls0208-001"],
                    [{"lineId": "ls0208-001", "seedOffset": -1}]]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.jobs(bad)

    def test_voice_profile_and_direction_change_receipt_fingerprint(self):
        first = self.jobs()[0]
        self.recorder.refs["actor"]["referenceSha256"] = "voice-b"
        second = self.jobs()[0]
        self.assertNotEqual(first["fingerprint"], second["fingerprint"])
        self.assertEqual(second["referenceSha256"], "voice-b")

    def test_only_verified_native_audio_commits_and_resume_reuses(self):
        jobs = self.jobs()
        self.recorder.batch(jobs)
        self.assertEqual(self.recorder.offline.calls, ["ar", "decode"])
        for job in jobs:
            self.assertTrue(self.recorder.existing(job))
            metadata = recording.read(self.work / "native" / (job["key"] + ".json"))
            self.assertEqual(metadata["referenceSha256"], "voice-a")
            self.assertEqual(metadata["stageIdentity"], "bound-native-inputs")
        self.recorder.record()
        self.assertEqual(self.recorder.offline.calls, ["ar", "decode"])
        self.assertEqual(recording.read(self.work / "recorded.json")["count"], 2)
        self.assertEqual(len(recording.read(self.work / "index.json")["takes"]), 2)

    def test_missing_audio_receipt_and_token_limit_never_commit(self):
        for backend in [FakeOffline(receipt=False), FakeOffline(generated=128)]:
            with self.subTest(backend=backend):
                self.recorder.offline = backend
                with self.assertRaises(ValueError):
                    self.recorder.batch(self.jobs())
                self.assertFalse((self.work / "native").exists())

    def test_changed_or_corrupt_committed_sources_are_rejected(self):
        job = self.jobs()[0]
        self.recorder.batch([job])
        altered = dict(job, referenceSha256="other-actor")
        with self.assertRaisesRegex(ValueError, "source differs"):
            self.recorder.existing(altered)
        entry = recording.read(self.work / "native" / (job["key"] + ".json"))
        source = Path(entry["source"])
        source.write_bytes(source.read_bytes() + b"corruption")
        with self.assertRaisesRegex(ValueError, "corrupted"):
            self.recorder.existing(job)

    def test_stale_offline_lock_requires_dead_same_host_owner(self):
        stage = self.work / "stage"
        lock = stage / ".offline-lock"
        recording.atomic(lock / "owner.json", {"host": "test-host", "pid": 123})
        uname = types.SimpleNamespace(nodename="test-host")
        with patch.object(recording.os, "uname", return_value=uname, create=True):
            with patch.object(recording.os, "kill"):
                with self.assertRaisesRegex(ValueError, "still alive"):
                    recording.Recorder.recover_stale_lock(self.recorder, stage)
            self.assertTrue(lock.exists())
            with patch.object(recording.os, "kill", side_effect=ProcessLookupError):
                recording.Recorder.recover_stale_lock(self.recorder, stage)
        self.assertFalse(lock.exists())

    def lexicon(self):
        path = self.root / "lexicon.txt"
        path.write_text("\n".join([
            "阴 y0 in1", "音 y0 in1", "频 p0 in2", "贫 p0 in2", "品 p0 in3",
            "咧 l0 ie3", "列 l0 ie4", "大大咧咧 d0 a4 d0 a4 l0 ie1 l0 ie1",
            "么 m0 e5", "麼 m0 e5", "幺么 y0 ao1 y0 ao1", "吗 m0 a5",
            "行 x0 ing2", "刑 x0 ing2", "行业 h0 ang2 y0 e4",
        ]), encoding="utf-8")
        return path

    def retry_text(self, original, replacement, ident="ls0208-001", lexicon=None):
        state = copy.deepcopy(STATE)
        state["lines"] = [dict(state["lines"][0], id=ident, text=original)]
        return recording.requests(state, ENGINE, [{"lineId": ident, "seedOffset": 800,
                                                   "spokenText": replacement}], lexicon)[0]

    def test_explicit_homophones_keep_original_and_bind_actual_spoken_text(self):
        lexicon = self.lexicon()
        job = self.retry_text("阴萌的步频。", "音萌的步贫。", lexicon=lexicon)
        self.assertEqual(job["text"], "阴萌的步频。")
        self.assertEqual(job["spokenText"], "音萌的步贫。")
        self.assertEqual(job["direction"], "平静")
        self.assertEqual(job["seed"], 842)
        self.assertEqual(job["spokenTextChanges"], [
            {"index": 0, "from": "阴", "to": "音", "kind": "homophone", "phones": ["y0", "in1"]},
            {"index": 4, "from": "频", "to": "贫", "kind": "homophone", "phones": ["p0", "in2"]},
        ])
        self.assertEqual(job["pronunciationLexiconSha256"], recording.sha(lexicon))
        first = self.recorder.bind_job(job)
        altered = dict(job, spokenText="阴萌的步贫。")
        self.assertNotEqual(first["fingerprint"], self.recorder.bind_job(altered)["fingerprint"])

    def test_punctuation_replacement_needs_no_dictionary(self):
        job = self.retry_text("明白！", "明白。")
        self.assertEqual(job["spokenTextChanges"], [
            {"index": 2, "from": "！", "to": "。", "kind": "punctuation"}])
        self.assertNotIn("pronunciationLexiconSha256", job)

    def test_pause_insertions_preserve_every_source_character_and_record_indices(self):
        cases = [
            ("你信成仙么？", "你信，成仙么？", "ls208-067"),
            ("既是不信成仙，那还不快跑。", "既是，不信成仙，那还不快跑。", "ls208-079"),
            ("阴萌会意，甩出驱魔鞭。", "阴萌会意，甩出，驱魔鞭。", "ls208-102"),
        ]
        with patch.object(recording, "toned_lexicon", side_effect=AssertionError("unexpected dictionary load")):
            for original, spoken, ident in cases:
                with self.subTest(ident=ident):
                    job = self.retry_text(original, spoken, ident)
                    self.assertEqual(job["text"], original)
                    self.assertEqual(job["spokenText"], spoken)
                    self.assertEqual(job["direction"], "平静")
                    self.assertEqual(recording.semantic_characters(original), recording.semantic_characters(spoken))
                    self.assertTrue(all(row["kind"] == "punctuation-layout" for row in job["spokenTextChanges"]))
                    self.assertTrue(any(row["from"] == "" and row["to"] == "，" for row in job["spokenTextChanges"]))
                    self.assertNotIn("pronunciationLexiconSha256", job)
        job = self.retry_text("你信成仙么？", "你信，成仙么？", "ls208-067")
        self.assertEqual(job["spokenTextChanges"], [
            {"index": 2, "replacementIndex": 2, "from": "", "to": "，", "kind": "punctuation-layout"}])

    def test_pause_deletion_movement_and_spaces_keep_an_exact_unicode_skeleton(self):
        for original, spoken in [("你信，成仙么？", "你信成仙么？"),
                                 ("你信，成仙么？", "你信成仙，么？"),
                                 ("阴萌。", "阴 萌。"), ("阴 萌。", "阴，萌。"),
                                 ("阴萌。", "阴\u3000萌。"), ("A₁+β。", "A₁ + β。")]:
            with self.subTest(spoken=spoken):
                job = self.retry_text(original, spoken)
                self.assertEqual(job["spokenText"], spoken)
                self.assertEqual(recording.semantic_characters(original), recording.semantic_characters(spoken))
                self.assertNotIn("pronunciationLexiconSha256", job)

    def test_pause_edits_change_the_bound_fingerprint_and_actual_native_input(self):
        first = self.retry_text("你信成仙么？", "你信，成仙么？", "ls208-067")
        second = self.retry_text("你信成仙么？", "你信成仙，么？", "ls208-067")
        first = self.recorder.bind_job(first)
        second = self.recorder.bind_job(second)
        self.assertNotEqual(first["fingerprint"], second["fingerprint"])
        self.recorder.batch([first])
        metadata = recording.read(self.work / "native" / (first["key"] + ".json"))
        self.assertEqual(metadata["spokenText"], "你信，成仙么？")
        self.assertEqual(metadata["text"], "你信成仙么？")
        self.assertEqual(metadata["spokenTextChanges"], first["spokenTextChanges"])
        manifest = next((self.work / "batches").glob("*/manifest.json"))
        self.assertEqual(recording.read(manifest)["segments"][0]["text"], "你信，成仙么？")

    def test_pause_edits_reject_mixed_words_instructions_controls_and_fullwidth_aliases(self):
        lexicon = self.lexicon()
        cases = [("阴萌。", "音，萌。"), ("阴萌。", "阴。"),
                 ("你好。", "你好，请大笑。"), ("笑", "[笑]"), ("笑", "［笑］"),
                 ("你好", "你\u200b好"), ("你好", "你\u202e好"), ("你好", "你\x1c好"),
                 ("A。", "Ａ。"), ("１。", "1。"), ("笑🙂", "笑"),
                 ("A+B", "AB"), ("e\u0301。", "é。"), ("1.3", "13"),
                 ("你好", "你" + "，" * 65 + "好"),
                 ("你好", "你" + "，" * recording.MAX_SPOKEN_TEXT + "好")]
        for original, spoken in cases:
            with self.subTest(spoken=repr(spoken)), self.assertRaises(ValueError):
                self.retry_text(original, spoken, lexicon=lexicon)

    def test_rewrite_rejects_insert_delete_tone_change_and_missing_dictionary(self):
        lexicon = self.lexicon()
        cases = [("阴萌。", "音萌啊。"), ("阴萌。", "音。"), ("步频。", "步品。"),
                 ("咧。", "列。"), ("行。", "刑。"), ("A。", "音。"),
                 ("1。", "音。"), ("阴。", "🙂。"), ("阴 萌。", "音，萌。"),
                 ("阴萌。", "明萌。")]
        for before, after in cases:
            with self.subTest(before=before, after=after), self.assertRaises(ValueError):
                self.retry_text(before, after, lexicon=lexicon)
        with self.assertRaisesRegex(ValueError, "toned lexicon"):
            self.retry_text("阴萌。", "音萌。")

    def test_polyphonic_word_entries_block_single_default_guess(self):
        lexicon = recording.toned_lexicon(self.lexicon())
        self.assertEqual(lexicon["行"], {("x0", "ing2"), ("h0", "ang2")})
        self.assertEqual(lexicon["么"], {("m0", "e5"), ("y0", "ao1")})
        self.assertEqual(recording.toned_lexicon(self.lexicon(), single_only=True)["么"], {("m0", "e5")})

    def test_sentence_final_me_exception_is_exactly_line_and_phrase_scoped(self):
        lexicon = self.lexicon()
        for ident, phrase in recording.FINAL_ME_PHRASES.items():
            before = "这是" + phrase + "？"
            job = self.retry_text(before, before.replace("么", "麼"), ident, lexicon)
            proof = job["spokenTextChanges"][0]
            self.assertEqual((proof["kind"], proof["lineId"], proof["phrase"]),
                             ("contextual-homophone", ident, phrase))
            self.assertEqual(proof["phones"], ["m0", "e5"])
            self.assertEqual(proof["dictionaryEntries"], {"么": [["m0", "e5"]], "麼": [["m0", "e5"]]})
            self.assertEqual(job["text"], before)
        cases = [("ls208-008", "虞妙妙么？"), ("ls208-007", "成仙么？"),
                 ("ls208-067", "成仙么还不知道。"), ("ls208-067", "成仙么?  "),
                 ("ls208-353", "什么？"), ("ls208-353", "因为侥幸么还好。")]
        for ident, text in cases:
            with self.subTest(ident=ident, text=text), self.assertRaises(ValueError):
                self.retry_text(text, text.replace("么", "麼"), ident, lexicon)
        with self.assertRaises(ValueError):
            self.retry_text("你信成仙么？", "你信成仙吗？", "ls208-067", lexicon)

    def test_me_exception_requires_both_single_character_tone_entries(self):
        lexicon = self.lexicon()
        for changed in ["麼 m0 o2", "麼 m0 e5\n麼 m0 o2", "unknown m0 e5"]:
            source = lexicon.read_text(encoding="utf-8")
            lexicon.write_text(source.replace("麼 m0 e5", changed), encoding="utf-8")
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                self.retry_text("成仙么？", "成仙麼？", "ls208-067", lexicon)
            self.lexicon()

    def test_ordinary_jobs_and_same_text_retry_keep_legacy_request_identity(self):
        with patch.object(recording, "toned_lexicon", side_effect=AssertionError("unexpected dictionary load")):
            regular = recording.requests(STATE, ENGINE, ["ls0208-001"])[0]
            explicit = recording.requests(STATE, ENGINE, [{"lineId": "ls0208-001", "seedOffset": 371,
                                                         "spokenText": "第二句。"}])[0]
            self.assertEqual(regular, explicit)
            self.assertEqual(self.recorder.bind_job(regular)["fingerprint"],
                             self.recorder.bind_job(explicit)["fingerprint"])
            self.assertNotIn("spokenTextChanges", regular)
            self.assertEqual(recording.requests(STATE, ENGINE)[0]["seed"], 42)


if __name__ == "__main__":
    unittest.main()
