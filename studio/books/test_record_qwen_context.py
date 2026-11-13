"""Model-free context recording and actual PCM boundary regressions."""
from array import array
import contextlib
import copy
import math
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import patch
import wave

sys.path.insert(0, str(Path(__file__).resolve().parent))
import record_qwen_chapter as recording
import record_qwen_context as context


def wav_fixture(path, silent=True):
    path.parent.mkdir(parents=True, exist_ok=True)
    samples = array("h")
    for index in range(24000):
        time = index / 24000
        quiet = silent and .28 < time < .48
        samples.append(0 if quiet else round(9000 * math.sin(2 * math.pi * 220 * time)))
    with wave.open(str(path), "wb") as wav:
        wav.setparams((1, 2, 24000, 0, "NONE", "not compressed"))
        wav.writeframes(samples.tobytes())


class ContextTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.work = Path(self.temp.name).resolve()
        self.state = {"model": "qwen3", "roles": [{"id": "narrator", "seed": 42}], "lines": [
            {"id": "short", "role": "narrator", "text": "塔底。", "direction": "正常朗读"},
            {"id": "neighbor", "role": "narrator", "text": "紫色锁链正在碰撞。", "direction": "正常朗读"},
            {"id": "other", "role": "other", "text": "这是另一位说话人。", "direction": "平静"}]}
        self.rec = recording.Recorder.__new__(recording.Recorder)
        self.rec.work = self.work
        self.rec.state = copy.deepcopy(self.state)
        self.rec.state_sha = "a" * 64
        self.rec.inputs = {"model": "b" * 64}
        self.rec.refs = {"narrator": {"profileIdentity": "c" * 64,
            "referenceSha256": "d" * 64, "text": "这是参考原文。", "directory": self.work / "ref"}}
        self.rec.engine = types.SimpleNamespace(_spoken_text=lambda text: text,
            _has_speech=lambda text: any(c.isalnum() for c in text),
            _wave_stats=lambda path: recording.wav_info(path)["duration"])
        self.rec.unchanged = lambda: None

    def request(self, target="short", neighbor="neighbor", offset=0):
        return context.context_request(self.rec, target, neighbor, offset)

    def full(self, request=None, silent=True):
        request = request or self.request()
        folder = self.work / "context-takes" / request["fingerprint"]
        wav = folder / "work/segments/context-fixture/audio.wav"
        wav_fixture(wav, silent)
        receipt = dict(request, source=str(wav), stageIdentity="e" * 64, **recording.wav_info(wav))
        return folder, receipt

    def recognition(self, heard="塔底紫色锁链正在碰撞"):
        stamps = [.08, .19, .52, .58, .64, .70, .76, .82, .88, .94]
        return {"heard": heard, "tokens": list(heard), "timestamps": stamps[:len(heard)]}

    def test_real_adjacency_same_speaker_short_target_and_original_order(self):
        request = self.request()
        self.assertEqual(request["spokenText"], "塔底。紫色锁链正在碰撞。")
        self.assertEqual(request["seed"], 42)
        self.assertEqual(request["targetPosition"], 0)
        self.assertEqual(request["target"]["spokenText"], "塔底。")
        self.assertEqual(self.request(offset=3)["seed"], 45)
        for target, neighbor in [("short", "other"), ("neighbor", "other")]:
            with self.subTest(target=target), self.assertRaises(ValueError):
                self.request(target, neighbor)
        self.rec.state["lines"][0]["text"] = "这是一句超过八个字的较长目标台词。"
        with self.assertRaisesRegex(ValueError, "1..8"):
            self.request()

    def test_target_after_neighbor_keeps_book_order(self):
        self.rec.state["lines"][:2] = [self.state["lines"][1], self.state["lines"][0]]
        request = self.request()
        self.assertEqual(request["texts"], ["紫色锁链正在碰撞。", "塔底。"])
        self.assertEqual(request["targetPosition"], 1)
        heard = {"heard": "紫色锁链正在碰撞塔底", "tokens": list("紫色锁链正在碰撞塔底"),
                 "timestamps": [.01, .04, .07, .10, .13, .16, .19, .23, .55, .72]}
        folder, full = self.full(request)
        native = context.crop_candidate(self.rec, request, folder, full,
            types.SimpleNamespace(hear=lambda pcm: heard))
        self.assertIsNotNone(native)
        self.assertGreater(native["context"]["cropStartFrame"], 0)

    def test_crop_is_only_a_bound_candidate_and_keeps_full_pcm(self):
        request = self.request()
        folder, full = self.full(request)
        original = Path(full["source"]).read_bytes()
        fake = types.SimpleNamespace(hear=lambda pcm: self.recognition())
        native = context.crop_candidate(self.rec, request, folder, full, fake)
        self.assertEqual(native["kind"], "context-crop")
        self.assertEqual(native["spokenText"], "塔底。")
        self.assertEqual(native["seed"], 42)
        self.assertEqual(native["referenceSha256"], "d" * 64)
        self.assertEqual(native["stageIdentity"], "e" * 64)
        self.assertNotEqual(native["fingerprint"], request["target"]["fingerprint"])
        self.assertEqual(Path(full["source"]).read_bytes(), original)
        self.assertEqual(len(list((self.work / "native").glob("*.json"))), 1)
        with wave.open(str(Path(native["source"]))) as wav, wave.open(str(Path(full["source"]))) as source:
            self.assertEqual(wav.readframes(wav.getnframes()), source.readframes(native["context"]["cropEndFrame"]))
        self.assertFalse((self.work / "reviewed-takes").exists())
        self.assertFalse((self.work / "recorded.json").exists())
        self.assertEqual(context.crop_candidate(self.rec, request, folder, full, fake), native)

    def test_wrong_target_wrong_neighbor_and_no_silence_never_produce_native(self):
        for heard, silent in [("塔顶紫色锁链正在碰撞", True),
                               ("塔底红色锁链正在碰撞", True),
                               ("塔底紫色锁链正在碰撞", False)]:
            with self.subTest(heard=heard, silent=silent):
                request = self.request(offset=len(list(self.work.glob('context-takes/*'))))
                folder, full = self.full(request, silent)
                result = context.crop_candidate(self.rec, request, folder, full,
                    types.SimpleNamespace(hear=lambda pcm, text=heard: self.recognition(text)))
                self.assertIsNone(result)
                self.assertTrue(Path(full["source"]).is_file())
                self.assertTrue(list(folder.glob("alignment-*.json")))
        self.assertFalse((self.work / "native").exists())

    def test_reference_or_full_wave_corruption_is_rejected(self):
        request = self.request()
        folder, full = self.full(request)
        self.rec.refs["narrator"]["referenceSha256"] = "f" * 64
        with self.assertRaisesRegex(ValueError, "reference changed"):
            context.crop_candidate(self.rec, request, folder, full, None)
        self.rec.refs["narrator"]["referenceSha256"] = "d" * 64
        with Path(full["source"]).open("ab") as output:
            output.write(b"corruption")
        with self.assertRaisesRegex(ValueError, "corrupted"):
            context.crop_candidate(self.rec, request, folder, full, None)

    def test_full_take_uses_offline_phases_and_never_enters_native(self):
        recorder = self.rec
        recorder.model = self.work / "base.gguf"
        recorder.codec = self.work / "codec.gguf"
        recorder.binary = self.work / "qwen-offline"
        phases, locks = [], []
        @contextlib.contextmanager
        def lock():
            locks.append(True)
            yield 7
        class Offline:
            def manifest(self, path):
                return recording.read(path)
            def locked(self, staging):
                staging.mkdir(parents=True, exist_ok=True)
                return contextlib.nullcontext()
            def execute(self, phase, manifest, binary, staging, runner):
                phases.append(phase)
                if phase == "decode":
                    wav_fixture(staging / "segments" / manifest["segments"][0]["id"] / "audio.wav")
                return 0
            def bind(self, manifest, binary, staging):
                return "e" * 64
            def codes_receipt(self, manifest, item, output, identity):
                return {"T": 15, "seed_frames": 3}
            def audio_receipt(self, item, output, identity, meta):
                return True
        recorder.offline = Offline()
        recorder.model_lock = lock
        recorder.recover_stale_lock = lambda path: None
        request = self.request()
        folder, receipt = context.record_full(recorder, request)
        self.assertEqual(phases, ["ar", "decode"])
        self.assertEqual(len(locks), 2)
        self.assertFalse((self.work / "native").exists())
        self.assertEqual(receipt["spokenText"], "塔底。紫色锁链正在碰撞。")
        self.assertTrue(Path(receipt["source"]).is_file())
        self.assertEqual(recording.read(folder / "full.json"), receipt)
        manifest = recording.read(folder / "manifest.json")
        self.assertEqual(manifest["segments"][0]["seed"], 42)
        self.assertEqual(manifest["segments"][0]["text"], request["spokenText"])
        self.assertEqual(manifest["ref_spk"], str(self.work / "ref/reference.spk"))

    def location_request(self):
        self.rec.root = self.work
        self.rec.state["lines"] = [
            {"id": "ls208-346", "role": "narrator", "text": "青滩，三月林。", "direction": "正常朗读"},
            {"id": "ls208-347", "role": "narrator", "text": "这是无脸人告诉自己的祖坟所在地。", "direction": "正常朗读"}]
        path = self.work / "studio/zipvoice/model/lexicon.txt"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("青 q0 ing1\n清 q0 ing1\n林 l0 in2\n零 l0 ing2\n", encoding="utf-8")
        return self.request("ls208-346", "ls208-347"), path

    def location_recognition(self, heard="清滩三月林这是无脸人告诉自己的祖坟所在地"):
        timestamps = [.04, .09, .14, .19, .24] + [.52 + i * .02 for i in range(len(heard) - 5)]
        return {"heard": heard, "tokens": list(heard), "timestamps": timestamps}

    def test_only_verified_same_tone_qing_pair_is_used_without_changing_asr(self):
        request, lexicon = self.location_request()
        folder, full = self.full(request)
        recognized = self.location_recognition()
        original = copy.deepcopy(recognized)
        native = context.crop_candidate(self.rec, request, folder, full,
            types.SimpleNamespace(hear=lambda pcm: recognized))
        self.assertIsNotNone(native)
        self.assertEqual(recognized, original)
        evidence = recording.read(Path(native["context"]["alignmentSource"]))
        self.assertEqual(evidence["recognition"]["heard"], original["heard"])
        self.assertEqual(evidence["recognition"]["tokens"], original["tokens"])
        self.assertEqual(evidence["comparison"]["lexicon"]["sha256"], recording.sha(lexicon))
        self.assertEqual(evidence["comparison"]["equivalences"], [{
            "boundaryCharacterIndex": 0, "targetCharacterIndex": 0, "expected": "青", "heard": "清",
            "phones": ["q0", "ing1"], "lineId": "ls208-346"}])
        self.assertEqual(native["spokenText"], "青滩，三月林。")

    def test_wrong_rhyme_tone_polyphone_or_missing_tones_are_refused(self):
        request, lexicon = self.location_request()
        for text in ["清滩三月零这是无脸人告诉自己的祖坟所在地",
                     "情滩三月林这是无脸人告诉自己的祖坟所在地"]:
            with self.subTest(text=text):
                comparison = context.boundary_comparison(request, self.location_recognition(text), lexicon)
                self.assertFalse(comparison["accepted"])
        for dictionary in ["青 q0 ing1\n清 q0 ing2\n",
                           "青 q0 ing1\n清 q0 ing1\n清 q0 ing2\n",
                           "青 q ing\n清 q ing\n"]:
            with self.subTest(dictionary=dictionary):
                lexicon.write_text(dictionary, encoding="utf-8")
                self.assertFalse(context.boundary_comparison(request,
                    self.location_recognition(), lexicon)["accepted"])

    def test_qing_permission_does_not_apply_to_other_lines_or_replace_silence(self):
        request, lexicon = self.location_request()
        changed = copy.deepcopy(request)
        changed["target"]["lineId"] = "unrelated-line"
        self.assertFalse(context.boundary_comparison(changed,
            self.location_recognition(), lexicon)["accepted"])
        folder, full = self.full(request, silent=False)
        self.assertIsNone(context.crop_candidate(self.rec, request, folder, full,
            types.SimpleNamespace(hear=lambda pcm: self.location_recognition())))
        self.assertFalse((self.work / "native").exists())

    def test_reuse_full_verifies_saved_material_without_native_inference(self):
        request = self.request()
        folder, full = self.full(request)
        recording.atomic(folder / "request.json", request)
        recording.atomic(folder / "full.json", full)
        with patch.object(context, "record_full", side_effect=AssertionError("No native inference")):
            self.assertEqual(context.reuse_full(self.rec, request), (folder, full))
        with Path(full["source"]).open("ab") as output:
            output.write(b"corrupted")
        with self.assertRaisesRegex(ValueError, "corrupted"):
            context.reuse_full(self.rec, request)


if __name__ == "__main__":
    unittest.main()
