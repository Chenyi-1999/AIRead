"""Editorial decisions preserve actual rejected ASR and immutable source audio."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_qwen_chapter as qa
import select_qwen_take as select
import test_check_qwen_chapter as fixtures


class SelectionTests(unittest.TestCase):
    def fixture(self, expected="哈哈哈哈！", heard="哈哈", ident="ls208-129", independent=False):
        base = fixtures.PublicationTests(methodName="test_accepts_once_and_reuses_immutable_receipt_across_processes")
        base.setUp()
        self.addCleanup(base.doCleanups)
        base.line["id"] = ident
        base.set_phrase(expected)
        base.metadata["lineId"] = ident
        qa.atomic_json(base.metadata_path, base.metadata)
        base.use_sense_transcript(heard)
        if independent:
            base.enable_paraformer([heard, heard])
        checker = base.checker()
        summary = checker.scan()
        self.assertEqual(summary["accepted"], [])
        choice = {"lineId": ident, "expectedText": expected, "rawSha256": base.metadata["sha256"],
                  "expectedHeard": heard, "category": "paralinguistic-repeat",
                  "metadata": base.metadata_path.name,
                  "reason": "根据机器转写记录选择同一发声音节的重复节奏，保留实际转写。"}
        self.base, self.checker, self.choice = base, checker, choice
        self.selector = select.Selector(checker)
        self.inspected = checker.inspect(base.metadata_path)
        self.receipt_path = checker.receipts / (self.inspected[7] + ".json")
        self.receipt = qa.read_json(self.receipt_path)

    def add_alternative(self):
        record = dict(self.base.metadata, seed=self.base.metadata["seed"] + 371, fingerprint="d" * 64)
        path = self.base.native / "alternative-r371.json"
        qa.atomic_json(path, record)
        inspected = self.checker.inspect(path)
        receipt = dict(self.receipt, token=inspected[7], metadata=str(path), metadataSha256=qa.file_sha(path))
        receipt_path = self.checker.receipts / (inspected[7] + ".json")
        qa.atomic_json(receipt_path, receipt)
        self.choice["alternatives"] = [{"metadata": path.name, "receiptSha256": qa.file_sha(receipt_path)}]

    def evidence(self, texts, prompt="", paddings=(.1, .4)):
        model_files = {"encoder.int8.onnx": "1" * 64, "decoder.int8.onnx": "2" * 64, "tokens.txt": "3" * 64}
        rows = []
        for text, padding in zip(texts, paddings):
            rows.append({"text": text, "params": {"initialPrompt": prompt, "prefix": "", "hotwords": [],
                         "paddingSeconds": padding, "sourceStartSample": 0, "sourceEndSample": 19200}})
        raw = {"sourceSha256": self.base.metadata["sha256"], "modelFiles": model_files, "rows": rows}
        raw_path = self.base.work / "whisper-report.json"
        qa.atomic_json(raw_path, raw)
        items = []
        for index, row in enumerate(rows):
            report = {"path": raw_path.name, "sha256": qa.file_sha(raw_path),
                      "heardPointer": "/rows/%d/text" % index, "sourceSha256Pointer": "/sourceSha256",
                      "modelFilesPointer": "/modelFiles", "parametersPointer": "/rows/%d/params" % index}
            body = {"sourceSha256": raw["sourceSha256"], "modelSha256": qa.sha(select.canonical(model_files)),
                    "heard": row["text"], "rawReport": report,
                    **{k: row["params"][k] for k in ("paddingSeconds", "sourceStartSample", "sourceEndSample")}}
            path = self.base.work / ("additional-%d.json" % index)
            qa.atomic_json(path, body)
            items.append({"path": path.name, "sha256": qa.file_sha(path),
                          "reviewBasis": "按机器原报告核对每个字和实际推理参数。",
                          "confirmedBoundary": "原音首尾的全部字词均由本次独立转写给出。"})
        self.choice["evidence"] = items

    def assert_no_proof(self):
        self.assertFalse((self.checker.proof / (self.choice["lineId"] + ".json")).exists())

    def test_repeated_syllable_selection_preserves_rejection_and_source(self):
        self.fixture()
        before = self.receipt_path.read_bytes()
        report = self.selector.select([self.choice])
        proof = self.checker.valid_proof(self.base.line)
        self.assertEqual(report["status"], "complete")
        self.assertEqual(proof["kind"], "editorial-variant-selection")
        self.assertFalse(proof["autoAccepted"])
        self.assertFalse(proof["humanListening"])
        self.assertEqual(proof["operator"], "Codex")
        self.assertEqual(proof["heard"], "哈哈")
        self.assertEqual(proof["originalRejectedReceipt"]["record"]["status"], "rejected")
        self.assertEqual(self.receipt_path.read_bytes(), before)
        self.assertEqual(self.base.reviewed_path().read_bytes(), self.base.wav.read_bytes())
        with self.assertRaisesRegex(ValueError, "existing proof"):
            self.selector.select([self.choice])

    def test_ordinary_words_and_another_syllable_are_ineligible(self):
        for text, heard in (("咔嚓！咔嚓！", "咔嚓"), ("哈哈哈哈", "呵呵"), ("啊啊啊", "啊救命")):
            with self.subTest(text=text):
                self.fixture(text, heard)
                with self.assertRaises(ValueError):
                    self.selector.select([self.choice])
                self.assert_no_proof()

    def test_stale_receipt_and_wrong_expected_heard_cannot_be_selected(self):
        self.fixture()
        wrong = dict(self.choice, expectedHeard="哈哈哈")
        with self.assertRaisesRegex(ValueError, "expectedHeard"):
            self.selector.select([wrong])
        old = dict(self.receipt, version=qa.VERSION - 1)
        qa.atomic_json(self.receipt_path, old)
        with self.assertRaisesRegex(ValueError, "current-version"):
            self.selector.select([self.choice])
        self.assert_no_proof()

    def test_only_bound_question_particle_and_other_seed_are_allowed(self):
        self.fixture("你信成仙么？", "你信成仙吗", "ls208-067", independent=True)
        self.choice.update(category="question-particle", reason="多次机器转写一致，明确按该句选择末尾疑问助词的口语读法。")
        with self.assertRaisesRegex(ValueError, "another seed"):
            self.selector.select([self.choice])
        self.add_alternative()
        self.selector.select([self.choice])
        proof = self.checker.valid_proof(self.base.line)
        self.assertEqual(proof["selectionBasis"]["spokenVariant"], "你信成仙吗")
        self.assertEqual(proof["text"], "你信成仙么？")

    def test_question_particle_whitelist_and_what_word_remain_strict(self):
        for text, heard, ident in (("你信成仙么", "你信成仙吗", "ls208-068"),
                                  ("你还奢望什么", "你还奢望什吗", "ls208-353"),
                                  ("你信成仙么", "我信成仙吗", "ls208-067")):
            with self.subTest(text=text, ident=ident):
                self.fixture(text, heard, ident, independent=True)
                self.choice["category"] = "question-particle"
                self.add_alternative()
                with self.assertRaises(ValueError):
                    self.selector.select([self.choice])
                self.assert_no_proof()

    def test_third_particle_only_changes_the_final_character(self):
        self.fixture("那为什么，他真的是侥幸么。", "那为什么他真的是侥幸吗", "ls208-353", independent=True)
        self.choice["category"] = "question-particle"
        self.add_alternative()
        self.selector.select([self.choice])
        variant = self.checker.valid_proof(self.base.line)["selectionBasis"]["spokenVariant"]
        self.assertEqual(variant, "那为什么他真的是侥幸吗")
        self.assertNotIn("为什吗", variant)

    def test_abnormal_duration_silence_and_changed_source_remain_rejected(self):
        for mode in ("duration", "silence", "changed"):
            with self.subTest(mode=mode):
                self.fixture("哈" * 100 if mode == "duration" else "哈哈哈哈", "哈哈")
                if mode == "silence":
                    data = self.base.wav.read_bytes()
                    self.base.wav.write_bytes(data[:44] + bytes(len(data) - 44))
                    self.base.metadata.update(sha256=qa.file_sha(self.base.wav), pcmSha256=qa.sha(bytes(38400)))
                    qa.atomic_json(self.base.metadata_path, self.base.metadata)
                    self.choice["rawSha256"] = self.base.metadata["sha256"]
                elif mode == "changed":
                    data = self.base.wav.read_bytes()
                    self.base.wav.write_bytes(data[:-2] + b"\x00\x00")
                with self.assertRaises(ValueError):
                    self.selector.select([self.choice])
                self.assert_no_proof()

    def test_editorial_decision_cannot_claim_human_listening(self):
        self.fixture()
        self.choice["reason"] = "我已经人工听过并确认了这些发声音节。"
        with self.assertRaisesRegex(ValueError, "human listening"):
            self.selector.select([self.choice])
        self.assert_no_proof()

    def test_two_extra_reports_support_a_disclosed_transcription_selection(self):
        self.fixture("我们终于找到他们了", "我们终于找到他们", "ls208-111")
        self.choice["category"] = "transcription-ambiguity"
        self.evidence(["我們終於找到他們了", "我們終於找到他們了"])
        self.selector.select([self.choice])
        proof = self.checker.valid_proof(self.base.line)
        evidence = proof["selectionBasis"]["evidence"]
        self.assertEqual(len(evidence), 2)
        self.assertEqual(evidence[0]["actualHeard"], "我們終於找到他們了")
        self.assertEqual(evidence[0]["normalizedHeard"], "我们终于找到他们了")
        self.assertFalse(proof["autoAccepted"])

    def test_extra_reports_cannot_omit_repeat_or_disagree(self):
        for texts in (("我们终于找到他们", "我们终于找到他们"),
                      ("我们终于找到他们了了", "我们终于找到他们了了"),
                      ("我们终于找到他们了", "我们终于找到他们啊")):
            with self.subTest(texts=texts):
                self.fixture("我们终于找到他们了", "我们终于找到他们", "ls208-111")
                self.choice["category"] = "transcription-ambiguity"
                self.evidence(texts)
                with self.assertRaises(ValueError):
                    self.selector.select([self.choice])
                self.assert_no_proof()

    def test_duplicate_window_text_prompt_and_model_hash_are_rejected(self):
        for mode in ("same-window", "prompt", "hash"):
            with self.subTest(mode=mode):
                self.fixture("我们终于找到他们了", "我们终于找到他们", "ls208-111")
                self.choice["category"] = "transcription-ambiguity"
                self.evidence(["我们终于找到他们了"] * 2,
                              prompt="我们终于找到他们了" if mode == "prompt" else "",
                              paddings=(.1, .1) if mode == "same-window" else (.1, .4))
                if mode == "hash":
                    item = self.choice["evidence"][0]
                    path = self.base.work / item["path"]
                    body = qa.read_json(path)
                    body["modelSha256"] = "f" * 64
                    qa.atomic_json(path, body)
                    item["sha256"] = qa.file_sha(path)
                with self.assertRaises(ValueError):
                    self.selector.select([self.choice])
                self.assert_no_proof()

    def test_actual_report_and_evidence_cannot_describe_different_audio(self):
        self.fixture("我们终于找到他们了", "我们终于找到他们", "ls208-111")
        self.choice["category"] = "transcription-ambiguity"
        self.evidence(["我们终于找到他们了"] * 2)
        item = self.choice["evidence"][0]
        path = self.base.work / item["path"]
        body = qa.read_json(path)
        body["sourceSha256"] = "0" * 64
        qa.atomic_json(path, body)
        item["sha256"] = qa.file_sha(path)
        with self.assertRaisesRegex(ValueError, "another WAV"):
            self.selector.select([self.choice])
        self.assert_no_proof()

    def test_batch_is_fully_validated_before_the_first_publication(self):
        self.fixture()
        bad = dict(self.choice, lineId="missing")
        with self.assertRaisesRegex(ValueError, "Unknown"):
            self.selector.select([self.choice, bad])
        self.assert_no_proof()


if __name__ == "__main__":
    unittest.main()
