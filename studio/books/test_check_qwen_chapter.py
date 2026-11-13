"""Model-free regressions for reviewed-take identity and conservative ASR."""
from array import array
import hashlib
import json
import math
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import wave

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))
import check_qwen_chapter as check
import engine


class TextComparisonTests(unittest.TestCase):
    def test_three_contextual_dictionary_corrections_are_exact_and_recorded(self):
        lexicon = {"似": {"shi"}, "四": {"si"}, "挲": {"sa"}, "梭": {"suo"},
                   "地": {"di"}, "递": {"di"}, "的": {"de"}}
        cases = (
            ("似是察觉到赵毅心中所想，李追远开口道：", "似", "四", "似是察觉"),
            ("李追远手掌在润生脖颈上摩挲，示意润生朝着另一个方向游动。", "挲", "梭", "脖颈上摩挲示意"),
            ("祂先一步想过来抱住李追远，却被少年手指地上的润生。", "地", "递", "手指地上的润生"),
        )
        for expected, source, replacement, context in cases:
            with self.subTest(source=source):
                original = check.compare_text(expected, expected, lexicon)
                self.assertTrue(original["accepted"])
                result = check.compare_text(expected, expected.replace(source, replacement, 1), lexicon)
                self.assertTrue(result["accepted"])
                self.assertEqual(result["match"], "phonetic-exact")
                self.assertEqual(len(result["contextualHomophones"]), 1)
                self.assertEqual(result["contextualHomophones"][0]["context"], context)
                self.assertEqual(result["differences"], [])

    def test_contextual_corrections_do_not_accept_missing_or_extra_words(self):
        for expected, heard in (
                ("似是察觉到赵毅心中所想", "四是察觉赵毅心中所想"),
                ("似是察觉到赵毅心中所想", "四是察觉到到赵毅心中所想"),
                ("脖颈上摩挲，示意润生游动", "脖颈上摩梭示意润生"),
                ("手指地上的润生", "手指递上润生"),
                ("手指地上的润生", "手指递上的孙生")):
            with self.subTest(heard=heard):
                self.assertFalse(check.compare_text(expected, heard, {})["accepted"])

    def test_contextual_homophones_do_not_expand_to_other_words(self):
        lexicon = {"似": {"shi"}, "四": {"si"}, "挲": {"sa"}, "梭": {"suo"},
                   "地": {"di"}, "递": {"di"}, "的": {"de"}, "底": {"di"},
                   "么": {"me"}, "吗": {"ma"}, "阴": {"yin"}, "英": {"ying"}}
        for expected, heard in (
                ("似乎有动静", "四乎有动静"), ("似曾相识", "四曾相识"),
                ("摩挲手臂", "摩梭手臂"), ("脖颈上摩挲之后", "脖颈上摩梭之后"),
                ("手指地上的阴萌", "手指递上的阴萌"), ("手指地下的润生", "手指递下的润生"),
                ("地", "递"), ("天地", "天递"), ("土地", "土递"),
                ("手指地上的润生", "手指的上的润生"),
                ("你信成仙么", "你信成仙吗"), ("塔底", "他的"), ("阴萌", "英萌")):
            with self.subTest(expected=expected):
                self.assertFalse(check.compare_text(expected, heard, lexicon)["accepted"])

    def test_adverbial_de_requires_a_known_modifier_and_predicate(self):
        lexicon = {"地": {"di"}, "的": {"de"}, "得": {"de"}, "弟": {"di"}, "蒂": {"di"}}
        for expected, heard in (
                ("紫色锁链正在疯狂地碰撞。", "紫色锁链正在疯狂的碰撞"),
                ("他不自觉地看向少年。", "他不自觉得看向少年"),
                ("他们信誓旦旦地说。", "他们信誓旦旦的说"),
                ("他下意识地回头。", "他下意识的回头")):
            with self.subTest(expected=expected):
                result = check.compare_text(expected, heard, lexicon)
                self.assertTrue(result["accepted"])
                self.assertTrue(result["adverbialDe"])
        for expected, heard in (
                ("这片土地。", "这片土的"), ("天地。", "天弟"),
                ("地下。", "蒂下"), ("地面。", "的面"), ("这处地方。", "这处的方"),
                ("他见到了疯狂地带。", "他见到了疯狂的带"),
                ("他疯狂地碰撞。", "他疯狂弟碰撞")):
            with self.subTest(expected=expected):
                self.assertFalse(check.compare_text(expected, heard, lexicon)["accepted"])
        # The long-sentence ASR allowance must not bypass protected 地.
        self.assertFalse(check.compare_text("春" * 20 + "土地" + "春" * 20,
                                            "春" * 20 + "土的" + "春" * 20, lexicon)["accepted"])

    def test_punctuation_and_known_homophones(self):
        lexicon = {"阙": {"que"}, "阕": {"que"}}
        result = check.compare_text("千千阕歌！", "千千阙歌", lexicon)
        self.assertTrue(result["accepted"])
        self.assertEqual(result["match"], "phonetic-exact")

    def test_short_phrase_and_omitted_tail_remain_rejected(self):
        self.assertFalse(check.compare_text("呼。", "哼", {})["accepted"])
        self.assertFalse(check.compare_text("我终于找到他们了", "我终于找到他们", {})["accepted"])
        self.assertFalse(check.compare_text("我终于找到他们了", "我终于找到他们了啊", {})["accepted"])

    def test_single_long_interior_error_is_recorded_but_edges_are_strict(self):
        text = "春" * 42
        result = check.compare_text(text, "春" * 20 + "秋" + "春" * 21, {})
        self.assertTrue(result["accepted"])
        self.assertEqual(result["differences"], [{"position": 20, "expected": "春", "heard": "秋"}])
        self.assertFalse(check.compare_text(text, "秋" + "春" * 41, {})["accepted"])
        self.assertFalse(check.compare_text(text, "春" * 41 + "秋", {})["accepted"])
        self.assertFalse(check.compare_text(text, "春" * 40 + "秋秋", {})["accepted"])


class PublicationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.data = self.root / "studio/data"
        self.work = self.data / "production/ch208"
        self.native = self.work / "native"
        self.native.mkdir(parents=True)
        self.env = patch.dict(os.environ, AIREAD_ROOT=str(self.root), AIREAD_DATA=str(self.data))
        self.env.start()
        self.addCleanup(self.env.stop)
        self.role = {"id": "speaker", "name": "说话人", "gender": "男", "seed": 123,
                     "voice": "青年男声", "traits": "自然说话", "speed": 1, "pause": 170, "gain": 0}
        self.line = {"id": "ls208-001", "role": "speaker", "text": "我终于找到他们了。", "direction": "平静清楚。"}
        self.state = {"model": "qwen3", "roles": [self.role], "lines": [self.line]}
        check.atomic_json(self.work / "state.json", self.state)
        self.wav = self.native / "ls208-001.wav"
        values = array("h", [round(7000 * math.sin(index * .07)) for index in range(19200)])
        with wave.open(str(self.wav), "wb") as output:
            output.setparams((1, 2, 24000, 0, "NONE", "not compressed"))
            output.writeframes(values.tobytes())
        self.identity = engine.import_anchor(self.role, self.wav, self.line["text"])
        check.atomic_json(self.data / "voice-anchors" / self.identity / "qwen3.json",
                          {"version": 1, "sha256": check.file_sha(self.wav)})
        self.metadata = dict(self.line, lineId=self.line["id"], index=0, seed=123,
                             spokenText=self.line["text"], referenceSha256=check.file_sha(self.wav),
                             profileIdentity=self.identity, source=str(self.wav),
                             sha256=check.file_sha(self.wav), pcmSha256=hashlib.sha256(values.tobytes()).hexdigest(),
                             duration=.8, fingerprint="a" * 64, stageIdentity="b" * 64)
        self.metadata_path = self.native / "ls208-001.json"
        check.atomic_json(self.metadata_path, self.metadata)
        for relative in ("work/qa/model.int8.onnx", "work/qa/tokens.txt", "studio/zipvoice/model/lexicon.txt"):
            file = self.root / relative
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text("test", encoding="utf-8")
        self.recognition_calls = 0
        owner = self

        class FakeRecognizer:
            def __init__(self, root, threads):
                pass

            def hear(self, pcm):
                owner.recognition_calls += 1
                return "我终于找到他们了"

        self.factory = FakeRecognizer
        self.paraformer_factory = check.ParaformerRecognizer

    def checker(self):
        return check.Checker(self.root, self.work, engine, recognizer_factory=self.factory,
                             paraformer_factory=self.paraformer_factory)

    def enable_paraformer(self, outputs):
        folder = self.work / "qa-paraformer"
        folder.mkdir(exist_ok=True)
        hashes = {}
        for name in check.PARAFORMER_HASHES:
            file = folder / name
            file.write_bytes(("fixture-" + name).encode())
            hashes[name] = check.file_sha(file)
        change = patch.object(check, "PARAFORMER_HASHES", hashes)
        change.start()
        self.addCleanup(change.stop)
        calls = []

        class FakeParaformer:
            def __init__(self, folder, threads):
                calls.append(("load", str(folder), threads))

            def hear_variant(self, pcm, padding):
                index = len([row for row in calls if row[0] != "load"])
                calls.append((padding, len(pcm)))
                return outputs[index]

        self.paraformer_factory = FakeParaformer
        return calls

    def use_sense_transcript(self, text):
        owner = self

        class SenseRecognizer:
            def __init__(self, root, threads):
                pass

            def hear(self, pcm):
                owner.recognition_calls += 1
                return text

        self.factory = SenseRecognizer

    def reviewed_path(self):
        key = engine.reviewed_key(self.role, self.line["text"], self.line["direction"], "qwen3")
        return self.data / "reviewed-takes" / (key + ".wav")

    def test_accepts_once_and_reuses_immutable_receipt_across_processes(self):
        result = self.checker().scan()
        self.assertEqual(result["accepted"], [self.line["id"]])
        self.assertFalse(result["complete"])
        self.assertEqual(self.reviewed_path().read_bytes(), self.wav.read_bytes())
        (self.work / "recorded.json").write_text("{}")
        self.assertTrue(self.checker().scan()["complete"])
        self.assertEqual(self.recognition_calls, 1)
        self.assertEqual(len(list((self.work / "qa-receipts").glob("*.json"))), 1)

    def test_version_change_reuses_valid_proof_without_asr(self):
        with patch.object(check, "VERSION", check.VERSION - 1):
            self.checker().scan()
        old_proof = (self.work / "proof" / (self.line["id"] + ".json")).read_bytes()
        result = self.checker().scan()
        self.assertEqual(result["accepted"], [self.line["id"]])
        self.assertEqual(self.recognition_calls, 1)
        self.assertEqual(old_proof, (self.work / "proof" / (self.line["id"] + ".json")).read_bytes())

    def test_old_rejected_receipt_is_rechecked_under_new_version(self):
        owner = self

        class WrongRecognizer:
            def __init__(self, root, threads):
                pass

            def hear(self, pcm):
                owner.recognition_calls += 1
                return "这次识别失败"

        with patch.object(check, "VERSION", check.VERSION - 1):
            result = check.Checker(self.root, self.work, engine, recognizer_factory=WrongRecognizer).scan()
        self.assertEqual(result["accepted"], [])
        self.assertEqual(self.checker().scan()["accepted"], [self.line["id"]])
        self.assertEqual(self.recognition_calls, 2)
        self.assertEqual(len(list((self.work / "qa-receipts").glob("*.json"))), 2)

    def set_phrase(self, text):
        self.line["text"] = text
        check.atomic_json(self.work / "state.json", self.state)
        self.metadata.update(text=text, spokenText=text)
        check.atomic_json(self.metadata_path, self.metadata)

    def test_short_phrase_needs_two_fresh_complete_confirmations(self):
        self.set_phrase("塔底。")
        calls = []

        class ProbeRecognizer:
            def __init__(self, root, threads):
                pass

            def hear(self, pcm):
                calls.append(("initial", len(pcm)))
                return "他的"

            def hear_variant(self, pcm, padding):
                calls.append((padding, len(pcm)))
                return "塔底"

        self.factory = ProbeRecognizer
        result = self.checker().scan()
        self.assertEqual(result["accepted"], [self.line["id"]])
        self.assertEqual(len(calls), 3)
        proof = result["lines"][0]["proof"]
        self.assertEqual(proof["initialHeard"], "他的")
        self.assertEqual([v["paddingSeconds"] for v in proof["asrProbes"]], [.1, .4])
        self.assertEqual(proof["comparison"]["match"], "short-multi-context-confirmed")
        self.assertEqual(self.reviewed_path().read_bytes(), self.wav.read_bytes())

    def test_one_good_probe_cannot_approve_a_short_phrase(self):
        self.set_phrase("塔底。")

        class InconsistentRecognizer:
            def __init__(self, root, threads):
                pass

            def hear(self, pcm):
                return "他的"

            def hear_variant(self, pcm, padding):
                return "塔底" if padding == .1 else "他的"

        self.factory = InconsistentRecognizer
        result = self.checker().scan()
        self.assertEqual(result["accepted"], [])
        self.assertEqual(result["retry"], [self.line["id"]])
        self.assertFalse(self.reviewed_path().exists())

    def test_independent_exact_consensus_recovers_rejected_sensevoice(self):
        self.set_phrase("塔底。")
        self.use_sense_transcript("他的")
        calls = self.enable_paraformer(["塔底", "塔底"])
        result = self.checker().scan()
        self.assertEqual(result["accepted"], [self.line["id"]])
        proof = result["lines"][0]["proof"]
        self.assertEqual(proof["comparison"]["match"], "independent-paraformer-exact")
        self.assertEqual(proof["initialHeard"], "他的")
        self.assertEqual(len(proof["independentAsr"]["probes"]), 2)
        self.assertEqual([row[0] for row in calls], ["load", .1, .4])
        self.assertEqual(self.reviewed_path().read_bytes(), self.wav.read_bytes())

    def test_independent_omissions_and_repetitions_are_rejected(self):
        for transcript in ("我终于找到他们", "我终于找到他们了了"):
            with self.subTest(transcript=transcript):
                self.use_sense_transcript("我终于找到他们")
                # Fresh model identity creates an independent receipt per subcase.
                with patch.object(check, "VERSION", check.VERSION + len(transcript)):
                    self.enable_paraformer([transcript, transcript])
                    result = self.checker().scan()
                self.assertEqual(result["accepted"], [])
                self.assertFalse(self.reviewed_path().exists())

    def test_two_different_independent_transcriptions_do_not_agree(self):
        self.use_sense_transcript("我终于找到他们")
        self.enable_paraformer(["我终于找到他们了", "我终于找到他们啊"])
        result = self.checker().scan()
        self.assertEqual(result["accepted"], [])
        self.assertFalse(self.reviewed_path().exists())

    def test_different_independent_name_spellings_do_not_form_a_consensus(self):
        text = "李追远说大家已经全部找到他们了"
        self.set_phrase(text)
        self.use_sense_transcript(text[:-1] + "啊")
        self.enable_paraformer([text, text.replace("远", "元")])
        checker = self.checker()
        checker.lexicon.update({"远": {"yuan"}, "元": {"yuan"}})
        self.assertEqual(checker.scan()["accepted"], [])

    def test_optional_model_arrival_preserves_an_already_approved_proof(self):
        checker = self.checker()
        checker.scan()
        proof_path = self.work / "proof" / (self.line["id"] + ".json")
        before = proof_path.read_bytes()
        calls = self.enable_paraformer(["我终于找到他们了", "我终于找到他们了"])
        checker.paraformer_factory = self.paraformer_factory
        self.assertEqual(checker.scan()["accepted"], [self.line["id"]])
        self.assertEqual(before, proof_path.read_bytes())
        self.assertEqual(self.recognition_calls, 1)
        self.assertEqual(calls, [])

    def test_independent_homophones_need_strong_initial_and_same_spelling(self):
        text = "李追远说大家已经全部找到他们了"
        self.set_phrase(text)
        self.use_sense_transcript(text[:-1] + "啊")
        self.enable_paraformer([text.replace("远", "元"), text.replace("远", "元")])
        checker = self.checker()
        checker.lexicon.update({"远": {"yuan"}, "元": {"yuan"}})
        result = checker.scan()
        self.assertEqual(result["accepted"], [self.line["id"]])
        self.assertEqual(result["lines"][0]["proof"]["comparison"]["match"],
                         "independent-paraformer-homophone-consensus")

    def test_independent_homophones_do_not_hide_large_initial_errors(self):
        text = "李追远说大家已经全部找到他们了"
        self.set_phrase(text)
        self.use_sense_transcript("完全不同的结果")
        self.enable_paraformer([text.replace("远", "元"), text.replace("远", "元")])
        checker = self.checker()
        checker.lexicon.update({"远": {"yuan"}, "元": {"yuan"}})
        result = checker.scan()
        self.assertEqual(result["accepted"], [])

    def test_wrong_independent_weights_cannot_be_loaded_or_approve(self):
        self.use_sense_transcript("我终于找到他们")
        calls = self.enable_paraformer(["我终于找到他们了", "我终于找到他们了"])
        (self.work / "qa-paraformer/model.int8.onnx").write_bytes(b"untrusted weights")
        result = self.checker().scan()
        self.assertEqual(result["accepted"], [])
        self.assertEqual(result["independentAsr"]["status"], "integrity-failed")
        self.assertEqual(calls, [])
        self.assertFalse(self.reviewed_path().exists())

    def test_optional_model_arrival_rechecks_rejected_receipt_in_same_checker(self):
        self.use_sense_transcript("我终于找到他们")
        checker = self.checker()
        initial = checker.scan()
        self.assertEqual(initial["accepted"], [])
        old_identity = initial["checkerIdentity"]
        self.enable_paraformer(["我终于找到他们了", "我终于找到他们了"])
        checker.paraformer_factory = self.paraformer_factory
        result = checker.scan()
        self.assertEqual(result["accepted"], [self.line["id"]])
        self.assertNotEqual(result["checkerIdentity"], old_identity)
        self.assertEqual(len(list((self.work / "qa-receipts").glob("*.json"))), 2)

    def test_wrong_actor_reference_is_rejected_before_asr(self):
        self.metadata["referenceSha256"] = "c" * 64
        check.atomic_json(self.metadata_path, self.metadata)
        result = self.checker().scan()
        self.assertEqual(result["pending"], [self.line["id"]])
        self.assertIn("another actor", result["errors"][0]["error"])
        self.assertEqual(self.recognition_calls, 0)
        self.assertFalse(self.reviewed_path().exists())

    def test_source_outside_work_is_rejected(self):
        outside = self.root / "outside.wav"
        outside.write_bytes(self.wav.read_bytes())
        self.metadata["source"] = str(outside)
        check.atomic_json(self.metadata_path, self.metadata)
        result = self.checker().scan()
        self.assertIn("escapes", result["errors"][0]["error"])
        self.assertEqual(self.recognition_calls, 0)

    def test_altered_wav_cannot_reuse_a_previous_approval(self):
        self.checker().scan()
        self.wav.write_bytes(self.wav.read_bytes()[:-2] + b"\x00\x00")
        result = self.checker().scan()
        self.assertEqual(result["accepted"], [])
        self.assertEqual(result["pending"], [self.line["id"]])
        self.assertTrue(result["errors"])
        self.assertEqual(self.recognition_calls, 1)

    def test_bad_transcription_is_not_published_and_requires_retry(self):
        class IncompleteRecognizer:
            def __init__(self, root, threads):
                pass

            def hear(self, pcm):
                return "我终于找到他们"

        self.factory = IncompleteRecognizer
        result = self.checker().scan()
        self.assertEqual(result["retry"], [self.line["id"]])
        self.assertFalse(self.reviewed_path().exists())
        take = result["lines"][0]["takes"][0]
        self.assertFalse(take["comparison"]["sameLength"])
        self.assertIn("tail-mismatch", take["issues"])

    def test_changed_state_aborts_before_publication(self):
        checker = self.checker()
        self.state["lines"][0]["direction"] = "已经改了。"
        check.atomic_json(self.work / "state.json", self.state)
        with self.assertRaisesRegex(ValueError, "state changed"):
            checker.scan()
        self.assertFalse(self.reviewed_path().exists())

    def test_shared_reviewed_key_does_not_replace_a_different_wave(self):
        path = self.reviewed_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"another producer owns this recording")
        result = self.checker().scan()
        self.assertIn("different recording", result["errors"][0]["error"])
        self.assertEqual(path.read_bytes(), b"another producer owns this recording")
        self.assertFalse((self.work / "proof" / (self.line["id"] + ".json")).exists())

    def test_recorded_missing_take_is_a_retry_and_unrecorded_is_waiting(self):
        self.metadata_path.unlink()
        self.assertEqual(self.checker().scan()["lines"][0]["status"], "waiting")
        (self.work / "recorded.json").write_text("{}")
        result = self.checker().scan()
        self.assertEqual(result["retry"], [self.line["id"]])


if __name__ == "__main__":
    unittest.main()
