"""Explicit, evidence-bound editorial selection of an already rejected Qwen take."""
import argparse
import json
import os
from pathlib import Path
import sys
import time

import check_qwen_chapter as qa

CATEGORIES = {"question-particle", "paralinguistic-repeat", "transcription-ambiguity"}
PARTICLE_IDS = {"ls208-007", "ls208-067", "ls208-353"}
TRADITIONAL = str.maketrans({
    "這": "这", "個": "个", "後": "后", "來": "来", "說": "说", "麼": "么", "過": "过",
    "見": "见", "陰": "阴", "龍": "龙", "氣": "气", "門": "门", "開": "开", "從": "从",
    "處": "处", "學": "学", "讀": "读", "書": "书", "謝": "谢", "爺": "爷", "遠": "远",
    "覺": "觉", "們": "们", "運": "运", "為": "为", "時": "时", "會": "会", "無": "无",
    "臉": "脸", "孫": "孙", "閉": "闭", "雙": "双", "裡": "里", "裏": "里", "體": "体",
    "變": "变", "顯": "显", "聲": "声", "還": "还", "對": "对", "頭": "头", "發": "发",
    "點": "点", "讓": "让", "樣": "样", "實": "实", "隻": "只", "卻": "却", "當": "当",
    "應": "应", "愛": "爱", "與": "与", "葉": "叶", "場": "场", "長": "长", "臺": "台",
    "於": "于", "終": "终", "嗎": "吗",
})


def require(condition, message):
    if not condition:
        raise ValueError(message)


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def pointer(document, path):
    require(isinstance(path, str) and (path == "" or path.startswith("/")), "Use a JSON pointer")
    value = document
    for part in path.split("/")[1:]:
        part = part.replace("~1", "/").replace("~0", "~")
        value = value[int(part)] if isinstance(value, list) else value[part]
    return value


def bound_json(work, record):
    path = Path(record["path"])
    if not path.is_absolute():
        path = work / path
    require(not path.is_symlink(), "Evidence must be an ordinary local JSON file")
    path = path.resolve(strict=True)
    require(work in path.parents and path.suffix == ".json", "Evidence escapes this production work directory")
    data = path.read_bytes()
    require(qa.HEX.fullmatch(record["sha256"]) is not None and qa.sha(data) == record["sha256"],
            "Evidence SHA mismatch")
    return json.loads(data.decode("utf-8-sig"))


def validate_reason(value, label):
    require(isinstance(value, str) and len(value.strip()) >= 8, label + " needs a concrete explanation")
    require(not any(word in value for word in ("人工听", "人耳", "耳听", "已听", "听检确认", "试听确认")),
            "This tool records an editorial ASR review, not a human listening claim")


class Selector:
    def __init__(self, checker, operator="Codex"):
        self.checker, self.work, self.operator = checker, checker.work, operator
        require(isinstance(operator, str) and 0 < len(operator.strip()) <= 80, "Invalid operator")

    def rejected(self, metadata_path):
        inspected = self.checker.inspect(metadata_path)
        metadata, line, role, source, payload, pcm, duration, token, key = inspected
        path = self.checker.receipts / (token + ".json")
        receipt_bytes = path.read_bytes()
        receipt = json.loads(receipt_bytes.decode("utf-8-sig"))
        require(receipt.get("version") == qa.VERSION and receipt.get("checkerIdentity") == self.checker.checker_id
                and receipt.get("token") == token and receipt.get("stateSha256") == self.checker.state_sha,
                "Take lacks a current-version bound QA receipt")
        require(receipt.get("status") == "rejected" and receipt.get("accepted") is False,
                "Only an explicitly rejected take can be selected")
        require(receipt.get("sha256") == metadata["sha256"] and receipt.get("lineId") == line["id"]
                and receipt.get("metadataSha256") == qa.file_sha(metadata_path)
                and Path(receipt["source"]).resolve() == source,
                "Rejected receipt does not describe this exact native take")
        length = len(qa.characters(metadata["spokenText"]))
        require(max(.15, length * .045) <= duration <= min(180, max(4.0, length * .75 + 2)),
                "Abnormal recording duration remains rejected")
        require(not {"unexpectedly-long", "unexpectedly-short"} & set(receipt.get("issues", [])),
                "A duration rejection cannot be overridden")
        return inspected, path, receipt, qa.sha(receipt_bytes)

    def find_take(self, choice):
        ident = choice["lineId"]
        require(ident in self.checker.by_id, "Unknown editorial line")
        _, line = self.checker.by_id[ident]
        require(choice["expectedText"] == line["text"], "Editorial expectedText differs from immutable state")
        require(qa.HEX.fullmatch(choice["rawSha256"]) is not None, "Specify the exact raw WAV SHA")
        paths = []
        for path in sorted(self.checker.native.glob("*.json")):
            metadata = qa.read_json(path)
            if metadata.get("lineId") == ident and metadata.get("sha256") == choice["rawSha256"]:
                if "metadata" not in choice or path.name == choice["metadata"]:
                    paths.append(path)
        require(len(paths) == 1, "Select one unambiguous native metadata file; use metadata filename if needed")
        inspected, receipt_path, receipt, receipt_sha = self.rejected(paths[0])
        require(inspected[0]["sha256"] == choice["rawSha256"], "Selected native audio changed during inspection")
        require(choice["expectedHeard"] == receipt.get("heard"), "expectedHeard differs from actual rejected ASR")
        require(not (self.checker.proof / (ident + ".json")).exists(), "An existing proof cannot be overwritten")
        return paths[0], inspected, receipt_path, receipt, receipt_sha

    def particle(self, choice, metadata, receipt):
        ident = choice["lineId"]
        source = qa.characters(choice["expectedText"])
        require(ident in PARTICLE_IDS and source[-1:] == ["么"] and source[-2:-1] != ["什"],
                "Question-particle selection is restricted to 007, 067 and 353")
        alias = "".join(source[:-1]) + "吗"

        def matches(text):
            return qa.compare_text(alias, text, self.checker.lexicon)["match"] == "phonetic-exact"

        independent = receipt.get("independentAsr", {})
        probes = independent.get("probes", [])
        require(independent.get("status") == "verified" and independent.get("sha256") == qa.PARAFORMER_HASHES
                and len(probes) == 2, "Question particles require the verified independent model's two actual probes")
        require(matches(receipt.get("initialHeard", "")) and matches(receipt["heard"])
                and all(matches(probe["heard"]) for probe in probes),
                "Only the final 么/吗 variation is allowed; other words must match")
        seeds = {metadata["seed"]}
        alternatives = []
        for item in choice.get("alternatives", []):
            name = item["metadata"]
            require(Path(name).name == name, "Alternative metadata must be a native filename")
            inspected, path, alternate, alternate_sha = self.rejected(self.checker.native / name)
            record = inspected[0]
            require(record["lineId"] == ident and item["receiptSha256"] == alternate_sha,
                    "Alternative receipt or line mismatch")
            require(matches(alternate["heard"]), "An alternative contains another word error")
            seeds.add(record["seed"])
            alternatives.append({"metadata": name, "receiptSha256": alternate_sha,
                                 "rawSha256": record["sha256"], "seed": record["seed"], "status": alternate["status"]})
        require(len(seeds) >= 2 and alternatives, "Record at least one rejected alternative with another seed")
        return {"spokenVariant": alias, "scope": "final-question-particle-only", "alternatives": alternatives}

    def paralinguistic(self, choice, receipt):
        expected = qa.characters(choice["expectedText"])
        require(len(expected) >= 2 and len(set(expected)) == 1 and expected[0] in ("哈", "呵", "啊"),
                "Only pure repetition of 哈, 呵 or 啊 is eligible")
        sound = expected[0]
        texts = [receipt["heard"], receipt.get("initialHeard", "")]
        texts += [probe["heard"] for probe in receipt.get("asrProbes", [])]
        texts += [probe["heard"] for probe in receipt.get("independentAsr", {}).get("probes", [])]
        nonempty = [qa.characters(text) for text in texts if qa.characters(text)]
        require(nonempty and all(set(text) == {sound} for text in nonempty),
                "ASR contains another syllable or lexical words")
        return {"scope": "paralinguistic-repetition-count", "syllable": sound,
                "actualTranscriptions": texts, "pulseCountCertified": False}

    def extra_evidence(self, choice, raw_sha, frames):
        selected = []
        for item in choice.get("evidence", []):
            validate_reason(item.get("reviewBasis"), "Evidence reviewBasis")
            validate_reason(item.get("confirmedBoundary"), "Evidence confirmedBoundary")
            evidence = bound_json(self.work, item)
            require(evidence.get("sourceSha256") == raw_sha, "Extra ASR evidence describes another WAV")
            raw_info = evidence["rawReport"]
            raw = bound_json(self.work, raw_info)
            require(pointer(raw, raw_info["heardPointer"]) == evidence["heard"]
                    and pointer(raw, raw_info["sourceSha256Pointer"]) == raw_sha,
                    "Evidence does not match the actual machine report")
            params = pointer(raw, raw_info["parametersPointer"])
            require(all(name in params for name in ("initialPrompt", "prefix", "hotwords"))
                    and params["initialPrompt"] in (None, "") and params["prefix"] in (None, "")
                    and params["hotwords"] in (None, []), "Text-prefilled ASR evidence is not eligible")
            for name in ("paddingSeconds", "sourceStartSample", "sourceEndSample"):
                require(params[name] == evidence[name], "Evidence window differs from actual report")
            first, last = evidence["sourceStartSample"], evidence["sourceEndSample"]
            require(type(first) is int and type(last) is int and 0 <= first < last <= frames,
                    "Invalid extra ASR source boundaries")
            minimum = max(.15, len(qa.characters(choice["expectedText"])) * .045)
            require((last - first) / 24000 >= minimum, "Extra ASR crop is too short for the complete sentence")
            require(0 <= evidence["paddingSeconds"] <= 2, "Invalid extra ASR padding")
            model_files = pointer(raw, raw_info["modelFilesPointer"])
            require(isinstance(model_files, dict) and model_files
                    and all(isinstance(name, str) and qa.HEX.fullmatch(value) for name, value in model_files.items()),
                    "Machine report needs actual model file hashes")
            model_sha = qa.sha(canonical(model_files))
            require(evidence["modelSha256"] == model_sha, "Combined ASR model fingerprint mismatch")
            heard = evidence["heard"].translate(TRADITIONAL)
            match = qa.compare_text(choice["expectedText"], heard, self.checker.lexicon)
            require(match["match"] == "phonetic-exact", "Extra ASR does not reproduce every source word")
            selected.append({"path": item["path"], "sha256": item["sha256"], "rawReport": raw_info,
                             "sourceSha256": raw_sha, "modelFiles": model_files, "modelSha256": model_sha,
                             "actualHeard": evidence["heard"], "normalizedHeard": heard,
                             "normalization": "fixed-traditional-simplified-characters-v1",
                             "paddingSeconds": evidence["paddingSeconds"], "sourceStartSample": first,
                             "sourceEndSample": last, "comparison": match,
                             "reviewBasis": item["reviewBasis"], "confirmedBoundary": item["confirmedBoundary"]})
        require(len(selected) == 2, "Transcription ambiguity needs exactly two additional bound ASR reports")
        identities = {(row["modelSha256"], row["paddingSeconds"], row["sourceStartSample"], row["sourceEndSample"]) for row in selected}
        require(len(identities) == 2, "The two extra reports repeat the same model and window")
        require(qa.characters(selected[0]["normalizedHeard"]) == qa.characters(selected[1]["normalizedHeard"]),
                "Different extra transcriptions do not form a consensus")
        return {"scope": "two-additional-full-asr-reports", "evidence": selected}

    def plan(self, choices):
        require(isinstance(choices, list) and choices, "Selection file must be a nonempty JSON list")
        require(len({item["lineId"] for item in choices}) == len(choices), "Duplicate editorial line decisions")
        planned = []
        for choice in choices:
            validate_reason(choice.get("reason"), "Editorial reason")
            category = choice["category"]
            require(category in CATEGORIES, "Unsupported editorial category")
            metadata_path, inspected, receipt_path, receipt, receipt_sha = self.find_take(choice)
            metadata, line, role, source, payload, pcm, duration, token, key = inspected
            if category == "question-particle":
                basis = self.particle(choice, metadata, receipt)
            elif category == "paralinguistic-repeat":
                basis = self.paralinguistic(choice, receipt)
            else:
                basis = self.extra_evidence(choice, metadata["sha256"], len(pcm) // 2)
            planned.append((choice, metadata_path, inspected, receipt_path, receipt, receipt_sha, basis))
        return planned

    def select(self, choices):
        self.checker.unchanged_state()
        planned = self.plan(choices)
        decision_sha = qa.sha(canonical({"operator": self.operator, "choices": choices}))
        selected = []
        report_path = self.work / "editorial-selections" / (decision_sha + ".json")
        report = {"kind": "editorial-variant-selection", "operator": self.operator, "humanListening": False,
                  "stateSha256": self.checker.state_sha, "decisionSha256": decision_sha,
                  "choices": choices, "selected": selected, "status": "prepared", "time": time.time()}
        qa.atomic_json(report_path, report)
        for choice, metadata_path, inspected, receipt_path, receipt, receipt_sha, basis in planned:
            metadata, line, role, source, payload, pcm, duration, token, key = inspected
            self.checker.unchanged_state()
            fresh = self.checker.inspect(metadata_path)
            require(fresh[7] == token and qa.file_sha(receipt_path) == receipt_sha,
                    "Native take or receipt changed before selection")
            if choice["category"] == "question-particle":
                require(self.particle(choice, metadata, receipt) == basis, "Rejected alternatives changed before selection")
            elif choice["category"] == "transcription-ambiguity":
                require(self.extra_evidence(choice, metadata["sha256"], len(pcm) // 2) == basis,
                        "Additional ASR evidence changed before selection")
            proof_path = self.checker.proof / (line["id"] + ".json")
            require(not proof_path.exists(), "An existing proof cannot be overwritten")
            target = self.checker.reviewed / (key + ".wav")
            qa.publish_immutable(target, payload)
            proof = dict(receipt, accepted=True, autoAccepted=False, kind="editorial-variant-selection",
                         key=key, text=line["text"], direction=line["direction"], index=metadata["index"],
                         seed=metadata["seed"], profileIdentity=metadata["profileIdentity"],
                         referenceSha256=metadata["referenceSha256"], fingerprint=metadata["fingerprint"],
                         stageIdentity=metadata["stageIdentity"], pcmSha256=metadata["pcmSha256"],
                         operator=self.operator, humanListening=False, category=choice["category"],
                         reason=choice["reason"], decisionSha256=decision_sha, selectionBasis=basis,
                         originalRejectedReceipt={"path": str(receipt_path), "sha256": receipt_sha,
                                                  "record": receipt}, selectedAt=time.time())
            proof["status"] = "editorially-selected"
            qa.atomic_json(proof_path, proof)
            require(self.checker.valid_proof(line) is not None, "Selected proof failed the ordinary source checks")
            selected.append({"lineId": line["id"], "category": choice["category"], "rawSha256": metadata["sha256"],
                             "key": key, "proof": str(proof_path), "originalReceiptStatus": receipt["status"]})
            report["status"] = "partially-selected"
            qa.atomic_json(report_path, report)
        report["status"] = "complete"
        qa.atomic_json(report_path, report)
        return report


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--root", required=True, type=Path)
    cli.add_argument("--work", required=True, type=Path)
    cli.add_argument("--decisions", required=True, type=Path)
    cli.add_argument("--operator", default="Codex")
    args = cli.parse_args()
    root, work = args.root.resolve(strict=True), args.work.resolve(strict=True)
    require(root in work.parents, "Production work escapes this project")
    os.environ.update(AIREAD_ROOT=str(root), AIREAD_DATA=str(root / "studio/data"))
    sys.path.insert(0, str(root / "studio/app"))
    import engine
    import fcntl
    with (work / "qa.lock").open("a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        checker = qa.Checker(root, work, engine)
        result = Selector(checker, args.operator).select(qa.read_json(args.decisions))
        print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
