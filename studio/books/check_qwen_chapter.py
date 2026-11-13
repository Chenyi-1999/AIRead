"""Conservatively check native Qwen takes and publish reviewed sentence WAVs.

Run with the existing Linux ASR virtualenv. This tool only publishes sentence
takes, never a chapter or a studio state. work/state.json is immutable input.
"""
import argparse
from array import array
import hashlib
import io
import json
import os
from pathlib import Path
import re
import sys
import time
import uuid
import wave

VERSION = 4
SAFE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}\Z")
HEX = re.compile(r"[a-f0-9]{64}\Z")
MAX_WAVE_BYTES = 180 * 24000 * 2 + 4096
PARAFORMER_HASHES = {
    "model.int8.onnx": "3ef6c19369b912f7caf3cef8e545c5ccd1a33d9d7ec792a46668dc41c4b229ec",
    "tokens.txt": "4b2d964e18b9cf139b473003b6698fb2ed9a2a5ec55b93daa677b28f578897aa",
}

# Match both sides of a known modifier + 地 + predicate construction. Literal
# 地 in 地下、土地、天地 and unfamiliar constructions keeps its exact spelling.
DE_MODIFIERS = (
    "疯狂", "不由自主", "不自觉", "完完全全", "下意识", "明白无误", "规规矩矩",
    "进一步", "自然而然", "接二连三", "惊恐", "毫不犹豫", "期期艾艾", "信誓旦旦",
    "远远", "一颗一颗", "全员齐整", "轻轻", "紧紧", "默默", "认真", "平静", "缓缓",
)
DE_PREDICATES = (
    "碰撞", "想", "看向", "不相信", "回头", "告诉", "坐", "向四周扩散", "向这座",
    "说", "大喊", "伸手", "上前", "开口", "看着", "填充", "下山", "走", "握", "抱",
    "按", "踩", "转身", "冲", "靠近", "回答", "问", "点头", "摇头", "落下", "下落",
)
CONTEXT_HOMOPHONES = (
    ("似是察觉", 0, ("四",)),
    ("脖颈上摩挲示意", 4, ("梭",)),
    ("手指地上的润生", 2, ("递",)),
)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def file_sha(path):
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def atomic_json(path, data):
    atomic_bytes(path, json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8"))


def atomic_bytes(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        with temporary.open("xb") as output:
            output.write(data)
            output.flush()
            os.fsync(output.fileno())
        os.replace(str(temporary), str(path))
    finally:
        if temporary.exists():
            temporary.unlink()


def publish_immutable(path, data):
    """Atomically create a reviewed key without replacing another producer's WAV."""
    temporary = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        with temporary.open("xb") as output:
            output.write(data)
            output.flush()
            os.fsync(output.fileno())
        try:
            os.link(str(temporary), str(path))
        except FileExistsError:
            if path.is_symlink() or file_sha(path) != sha(data):
                raise ValueError("Reviewed key already contains a different recording; resolve the shared line key")
    finally:
        if temporary.exists():
            temporary.unlink()


def characters(text):
    return [char.lower() for char in text if char.isalnum()]


def pronunciation_lexicon(path):
    result = {}
    for row in path.read_text(encoding="utf-8").splitlines():
        parts = row.split()
        if len(parts) > 1 and len(parts[0]) == 1:
            phone = re.sub(r"[0-9]", "", "".join(parts[1:])).lower()
            result.setdefault(parts[0], set()).add(phone)
    return result


def compare_text(expected, heard, lexicon):
    """Never accept insertions/deletions or an imperfect short utterance."""
    left, right = characters(expected), characters(heard)
    original = "".join(left)
    contextual = {}
    for phrase, offset, alternatives in CONTEXT_HOMOPHONES:
        start = original.find(phrase)
        while start >= 0:
            contextual[start + offset] = {"context": phrase, "alternatives": alternatives}
            start = original.find(phrase, start + 1)

    def adverbial_de(index):
        before, after = "".join(left[:index]), "".join(left[index + 1:])
        return any(before.endswith(word) for word in DE_MODIFIERS) and after.startswith(DE_PREDICATES)

    def matches(index, a, b):
        if index in contextual and b in contextual[index]["alternatives"]:
            return True
        if a == "地":
            return b == a or (b in ("的", "得") and adverbial_de(index))
        if b == "地":
            return a == b
        return a == b or bool(lexicon.get(a, set()) & lexicon.get(b, set()))

    differences = [
        {"position": index, "expected": a, "heard": b}
        for index, (a, b) in enumerate(zip(left, right)) if not matches(index, a, b)
    ]
    same_length = len(left) == len(right)
    edges = min(4, len(left))
    head_ok = len(right) >= edges and all(matches(i, a, b) for i, (a, b) in enumerate(zip(left[:edges], right[:edges])))
    tail_ok = len(right) >= edges and all(
        matches(len(left) - edges + i, a, b) for i, (a, b) in enumerate(zip(left[-edges:], right[-edges:])))
    exact = bool(left) and same_length and not differences
    protected = any(item["expected"] == "地" or item["heard"] == "地" for item in differences)
    one_substitution = same_length and len(left) >= 40 and len(differences) == 1 and head_ok and tail_ok and not protected
    accepted = exact or one_substitution
    return {
        "accepted": accepted,
        "match": "phonetic-exact" if exact else "one-interior-asr-substitution" if one_substitution else "rejected",
        "expectedCharacters": len(left), "heardCharacters": len(right),
        "sameLength": same_length, "headMatches": head_ok, "tailMatches": tail_ok,
        "differences": differences,
        "adverbialDe": [i for i, (a, b) in enumerate(zip(left, right))
                        if a == "地" and b in ("的", "得") and adverbial_de(i)],
        "contextualHomophones": [
            {"position": i, "expected": a, "heard": b, "context": contextual[i]["context"]}
            for i, (a, b) in enumerate(zip(left, right))
            if a != b and i in contextual and b in contextual[i]["alternatives"]],
    }


def conservative_edges(pcm):
    """Trim only quiet edge samples for an ASR probe, retaining speech margins."""
    samples = array("h")
    samples.frombytes(pcm)
    if sys.byteorder != "little":
        samples.byteswap()
    threshold = max(32, int(max((abs(value) for value in samples), default=0) * .005))
    active = [index for index, value in enumerate(samples) if abs(value) > threshold]
    if not active:
        return pcm, 0, len(samples)
    start = max(0, active[0] - 2880)
    end = min(len(samples), active[-1] + 1 + 4080)
    return pcm[start * 2:end * 2], start, end


def confirm_short(recognizer, pcm, expected, lexicon):
    """Require two fresh decoder streams to independently reproduce every word."""
    if not hasattr(recognizer, "hear_variant"):
        return []
    cropped, start, end = conservative_edges(pcm)
    attempts = []
    for label, data, padding, begin, finish in (
            ("original-pad-100ms", pcm, .1, 0, len(pcm) // 2),
            ("quiet-edges-pad-400ms", cropped, .4, start, end)):
        heard = recognizer.hear_variant(data, padding)
        attempts.append({"variant": label, "heard": heard, "paddingSeconds": padding,
                         "sourceStartSample": begin, "sourceEndSample": finish,
                         "probePcmSha256": sha(data), "comparison": compare_text(expected, heard, lexicon),
                         "exactWords": bool(characters(expected)) and characters(heard) == characters(expected)})
    return attempts


class Recognizer:
    def __init__(self, root, threads):
        import sherpa_onnx
        folder = root / "work/qa"
        self.recognizer = sherpa_onnx.OfflineRecognizer.from_sense_voice(
            model=str(folder / "model.int8.onnx"), tokens=str(folder / "tokens.txt"),
            language="zh", use_itn=False, num_threads=threads, provider="cpu")

    def hear(self, pcm):
        return self.hear_variant(pcm, .24)

    def hear_variant(self, pcm, padding):
        import audioop
        import numpy as np
        raw = audioop.ratecv(pcm, 2, 1, 24000, 16000, None)[0]
        samples = np.frombuffer(bytes(round(padding * 16000) * 2) + raw + bytes(11520), dtype="<i2").astype(np.float32) / 32768
        stream = self.recognizer.create_stream()
        stream.accept_waveform(16000, samples)
        self.recognizer.decode_stream(stream)
        result = stream.result
        return re.sub(r"<\|.*?\|>", "", result.text).strip()


class ParaformerRecognizer(Recognizer):
    def __init__(self, folder, threads):
        import sherpa_onnx
        self.recognizer = sherpa_onnx.OfflineRecognizer.from_paraformer(
            paraformer=str(folder / "model.int8.onnx"), tokens=str(folder / "tokens.txt"),
            num_threads=threads, sample_rate=16000, feature_dim=80,
            decoding_method="greedy_search", provider="cpu")


def independent_confirmation(initial_comparison, attempts):
    """Require agreement between both full independent-model transcriptions."""
    if len(attempts) != 2 or characters(attempts[0]["heard"]) != characters(attempts[1]["heard"]):
        return None
    if all(attempt["exactWords"] for attempt in attempts):
        return "independent-paraformer-exact"
    changes = len(initial_comparison["differences"])
    strong_initial = initial_comparison["sameLength"] and (
        changes == 0 or changes == 1 and initial_comparison["expectedCharacters"] >= 10)
    if strong_initial and all(attempt["comparison"]["match"] == "phonetic-exact" for attempt in attempts):
        return "independent-paraformer-homophone-consensus"
    return None


class Checker:
    def __init__(self, root, work, engine, threads=1, recognizer_factory=Recognizer,
                 paraformer_factory=ParaformerRecognizer):
        self.root, self.work, self.engine = root, work, engine
        self.data = root / "studio/data"
        self.state_file = work / "state.json"
        self.state_bytes = self.state_file.read_bytes()
        self.state_sha = sha(self.state_bytes)
        state = json.loads(self.state_bytes.decode("utf-8-sig"))
        self.state = state.get("state", state)
        if self.state.get("model") != "qwen3":
            raise ValueError("Production state must explicitly select qwen3")
        self.roles = {role["id"]: role for role in self.state["roles"]}
        if len(self.roles) != len(self.state["roles"]):
            raise ValueError("Duplicate production role IDs")
        self.lines = self.state["lines"]
        self.by_id = {line["id"]: (index, line) for index, line in enumerate(self.lines)}
        if len(self.by_id) != len(self.lines) or not all(SAFE_ID.fullmatch(ident) for ident in self.by_id):
            raise ValueError("Duplicate or unsafe production line IDs")
        if any(line["role"] not in self.roles for line in self.lines):
            raise ValueError("Production line refers to an unknown role")
        self.native = work / "native"
        self.receipts = work / "qa-receipts"
        self.proof = work / "proof"
        self.reviewed = self.data / "reviewed-takes"
        for folder in (self.receipts, self.proof, self.reviewed):
            folder.mkdir(parents=True, exist_ok=True)
        lexicon_path = root / "studio/zipvoice/model/lexicon.txt"
        self.lexicon = pronunciation_lexicon(lexicon_path)
        self.base_checker_id = sha(json.dumps({
            "version": VERSION, "state": self.state_sha,
            "model": file_sha(root / "work/qa/model.int8.onnx"),
            "tokens": file_sha(root / "work/qa/tokens.txt"), "lexicon": file_sha(lexicon_path),
        }, sort_keys=True).encode())
        self.recognizer_factory, self.threads, self.recognizer = recognizer_factory, threads, None
        self.paraformer_factory, self.paraformer = paraformer_factory, None
        self.paraformer_info = None
        self.configure_paraformer()

    def configure_paraformer(self):
        folder = self.work / "qa-paraformer"
        links = folder.is_symlink() or any((folder / name).is_symlink() for name in PARAFORMER_HASHES)
        actual = {} if links else {
            name: file_sha(folder / name) for name in PARAFORMER_HASHES if (folder / name).is_file()}
        if links:
            status = "integrity-failed"
        elif not actual:
            status = "missing"
        elif set(actual) != set(PARAFORMER_HASHES):
            status = "incomplete"
        else:
            status = "verified" if actual == PARAFORMER_HASHES else "integrity-failed"
        info = {"status": status, "sha256": actual}
        if info != self.paraformer_info:
            self.paraformer = None
        self.paraformer_info = info
        self.checker_id = sha(json.dumps({"base": self.base_checker_id, "paraformer": info}, sort_keys=True).encode())

    def independent_attempts(self, pcm, expected):
        if self.paraformer_info["status"] != "verified":
            return []
        folder = self.work / "qa-paraformer"
        if any(file_sha(folder / name) != expected_sha for name, expected_sha in PARAFORMER_HASHES.items()):
            raise ValueError("Independent Paraformer model changed before decoding")
        if self.paraformer is None:
            self.paraformer = self.paraformer_factory(folder, self.threads)
        attempts = confirm_short(self.paraformer, pcm, expected, self.lexicon)
        if any(file_sha(folder / name) != expected_sha for name, expected_sha in PARAFORMER_HASHES.items()):
            raise ValueError("Independent Paraformer model changed during decoding")
        return attempts

    def unchanged_state(self):
        if self.state_file.read_bytes() != self.state_bytes:
            raise ValueError("Production state changed during checking; prepare a new work directory")

    def anchor_hash(self, role):
        anchor = self.engine._load_anchor(role)
        if anchor is None or not self.engine._qwen_voice(role, anchor):
            raise ValueError("Role lacks a valid canonical Qwen reference")
        resolved = anchor[0].resolve(strict=True)
        if (self.data / "voice-anchors").resolve() not in resolved.parents:
            raise ValueError("Canonical Qwen reference escapes voice-anchors")
        return file_sha(resolved)

    def inspect(self, metadata_path):
        if metadata_path.is_symlink() or metadata_path.resolve().parent != self.native.resolve():
            raise ValueError("Native metadata must be a project-owned ordinary file")
        metadata_bytes = metadata_path.read_bytes()
        if len(metadata_bytes) > 256 * 1024:
            raise ValueError("Native metadata is too large")
        metadata = json.loads(metadata_bytes.decode("utf-8-sig"))
        ident = metadata["lineId"]
        index, line = self.by_id[ident]
        role = self.roles[line["role"]]
        identity = self.engine._identity(role)[0]
        expected = self.engine._spoken_text(line["text"].strip())
        for key, value in (("index", index), ("role", line["role"]), ("text", line["text"]),
                           ("direction", line["direction"]), ("profileIdentity", identity)):
            if metadata.get(key) != value:
                raise ValueError("Native metadata differs from production state: " + key)
        if type(metadata.get("index")) is not int:
            raise ValueError("Native index must be an explicit zero-based integer")
        for key in ("referenceSha256", "sha256", "pcmSha256", "fingerprint", "stageIdentity"):
            if not HEX.fullmatch(metadata.get(key, "")):
                raise ValueError("Missing or invalid native fingerprint: " + key)
        seed = metadata.get("seed")
        if type(seed) is not int or not 0 <= seed <= 2 ** 63 - 1:
            raise ValueError("Native seed must be an explicit nonnegative integer")
        spoken = metadata.get("spokenText")
        if not isinstance(spoken, str) or compare_text(expected, spoken, self.lexicon)["match"] != "phonetic-exact":
            raise ValueError("Native spokenText differs from the expected words")
        if metadata["referenceSha256"] != self.anchor_hash(role):
            raise ValueError("Native take was made with another actor reference")
        source = Path(metadata["source"])
        if not source.is_absolute() or source.is_symlink() or not source.is_file():
            raise ValueError("Native source must be an absolute ordinary WAV file")
        source = source.resolve(strict=True)
        if self.work not in source.parents or source.suffix.lower() != ".wav":
            raise ValueError("Native source escapes the production work directory")
        if source.stat().st_size > MAX_WAVE_BYTES:
            raise ValueError("Native source exceeds the per-take size limit")
        payload = source.read_bytes()
        if sha(payload) != metadata["sha256"]:
            raise ValueError("Native source SHA mismatch")
        with wave.open(io.BytesIO(payload), "rb") as audio:
            if (audio.getnchannels(), audio.getsampwidth(), audio.getframerate()) != (1, 2, 24000):
                raise ValueError("Native source must be mono 24 kHz PCM16")
            pcm = audio.readframes(audio.getnframes())
            duration = audio.getnframes() / 24000
            if len(pcm) != audio.getnframes() * 2:
                raise ValueError("Native WAV is truncated")
        if sha(pcm) != metadata["pcmSha256"] or abs(duration - float(metadata["duration"])) > .002:
            raise ValueError("Native PCM checksum or duration differs from metadata")
        self.engine._wave_stats(source)
        token = sha((self.checker_id + str(metadata_path.relative_to(self.work)) + sha(metadata_bytes)).encode())
        key = self.engine.reviewed_key(role, expected, line["direction"], "qwen3")
        return metadata, line, role, source, payload, pcm, duration, token, key

    def valid_proof(self, line):
        path = self.proof / (line["id"] + ".json")
        if not path.exists():
            return None
        proof = read_json(path)
        role = self.roles[line["role"]]
        key = self.engine.reviewed_key(role, self.engine._spoken_text(line["text"].strip()), line["direction"], "qwen3")
        expected = {"lineId": line["id"], "role": line["role"], "text": line["text"],
                    "direction": line["direction"], "key": key, "stateSha256": self.state_sha,
                    "profileIdentity": self.engine._identity(role)[0], "referenceSha256": self.anchor_hash(role)}
        if not proof.get("accepted") or any(proof.get(k) != v for k, v in expected.items()):
            raise ValueError("Existing reviewed proof is stale or invalid: " + line["id"])
        target = self.reviewed / (key + ".wav")
        source = Path(proof["source"])
        if self.work not in source.resolve(strict=True).parents or source.is_symlink():
            raise ValueError("Reviewed source escapes production work directory")
        if target.is_symlink() or file_sha(target) != proof["sha256"] or file_sha(source) != proof["sha256"]:
            raise ValueError("Existing reviewed WAV checksum differs from proof: " + line["id"])
        return proof

    def assess(self, path):
        metadata, line, role, source, payload, pcm, duration, token, key = self.inspect(path)
        receipt_path = self.receipts / (token + ".json")
        if receipt_path.exists():
            receipt = read_json(receipt_path)
            if receipt.get("token") != token or receipt.get("checkerIdentity") != self.checker_id:
                raise ValueError("Invalid immutable QA receipt")
            return receipt
        receipt = {
            "version": VERSION, "token": token, "checkerIdentity": self.checker_id,
            "stateSha256": self.state_sha, "lineId": line["id"], "role": line["role"],
            "source": str(source), "metadata": str(path), "metadataSha256": file_sha(path),
            "sha256": metadata["sha256"], "duration": duration,
        }
        if self.valid_proof(line):
            receipt.update(status="existing-approved-line", accepted=False)
        else:
            if self.recognizer is None:
                self.recognizer = self.recognizer_factory(self.root, self.threads)
            heard = self.recognizer.hear(pcm)
            initial_heard = heard
            match = compare_text(metadata["spokenText"], heard, self.lexicon)
            initial_comparison = match
            length = len(characters(metadata["spokenText"]))
            issues = []
            if duration < max(.15, length * .045):
                issues.append("unexpectedly-short")
            if duration > min(180, max(4.0, length * .75 + 2)):
                issues.append("unexpectedly-long")
            attempts = []
            if not match["accepted"] and 1 <= length <= 12 and duration <= 6 and not issues:
                attempts = confirm_short(self.recognizer, pcm, metadata["spokenText"], self.lexicon)
                if len(attempts) == 2 and all(attempt["exactWords"] for attempt in attempts):
                    heard = attempts[0]["heard"]
                    match = compare_text(metadata["spokenText"], heard, self.lexicon)
                    match["match"] = "short-multi-context-confirmed"
            independent = []
            if not match["accepted"] and not issues:
                independent = self.independent_attempts(pcm, metadata["spokenText"])
                confirmation = independent_confirmation(initial_comparison, independent)
                if confirmation:
                    heard = independent[0]["heard"]
                    match = compare_text(metadata["spokenText"], heard, self.lexicon)
                    match["match"] = confirmation
            if not match["headMatches"]:
                issues.append("head-mismatch")
            if not match["tailMatches"]:
                issues.append("tail-mismatch")
            accepted = match["accepted"] and not issues
            receipt.update(status="accepted" if accepted else "rejected", accepted=accepted,
                           heard=heard, initialHeard=initial_heard, asrProbes=attempts,
                           initialComparison=initial_comparison,
                           independentAsr={"model": "sherpa-onnx-paraformer-zh-small-2024-03-09 int8",
                                           **self.paraformer_info, "probes": independent},
                           expected=metadata["spokenText"], comparison=match, issues=issues)
            if accepted:
                self.unchanged_state()
                if file_sha(source) != metadata["sha256"] or self.anchor_hash(role) != metadata["referenceSha256"]:
                    raise ValueError("Take or actor changed before publication")
                proof = dict(receipt, key=key, text=line["text"], direction=line["direction"],
                             index=metadata["index"], seed=metadata["seed"],
                             profileIdentity=metadata["profileIdentity"], referenceSha256=metadata["referenceSha256"],
                             fingerprint=metadata["fingerprint"], stageIdentity=metadata["stageIdentity"],
                             pcmSha256=metadata["pcmSha256"], kind="native-line-asr", checkedAt=time.time())
                target = self.reviewed / (key + ".wav")
                publish_immutable(target, payload)
                if file_sha(target) != metadata["sha256"]:
                    raise ValueError("Published sentence WAV checksum mismatch")
                atomic_json(self.proof / (line["id"] + ".json"), proof)
        atomic_json(receipt_path, receipt)
        return receipt

    def scan(self):
        self.unchanged_state()
        self.configure_paraformer()
        receipts, errors = [], []
        for path in sorted(self.native.glob("*.json")):
            try:
                receipts.append(self.assess(path))
            except (OSError, ValueError, KeyError, TypeError, RuntimeError, wave.Error, EOFError) as error:
                errors.append({"file": str(path), "error": str(error)})
        per_line = {}
        for receipt in receipts:
            per_line.setdefault(receipt["lineId"], []).append(receipt)
        done = (self.work / "recorded.json").is_file()
        rows, accepted, pending, retry = [], [], [], []
        for line in self.lines:
            if not self.engine._has_speech(line["text"]):
                rows.append({"lineId": line["id"], "status": "pause"})
                continue
            takes = per_line.get(line["id"], [])
            proof = None
            try:
                proof = self.valid_proof(line)
            except (OSError, ValueError, KeyError, TypeError) as error:
                errors.append({"lineId": line["id"], "error": str(error)})
            if proof:
                accepted.append(line["id"])
                status = "accepted"
            else:
                pending.append(line["id"])
                status = "retry" if done or takes else "waiting"
                if status == "retry":
                    retry.append(line["id"])
            rows.append({"lineId": line["id"], "role": line["role"], "text": line["text"],
                         "status": status, "takes": takes, "proof": proof})
        self.unchanged_state()
        summary = {
            "version": VERSION, "stateSha256": self.state_sha, "checkerIdentity": self.checker_id,
            "independentAsr": self.paraformer_info,
            "generationComplete": done, "complete": done and not pending and not errors,
            "accepted": accepted, "pending": pending, "retry": retry, "errors": errors,
            "counts": {"lines": len(self.lines), "accepted": len(accepted), "pending": len(pending),
                       "retry": len(retry), "nativeReceipts": len(receipts), "errors": len(errors)},
            "lines": rows, "checkedAt": time.time(),
        }
        atomic_json(self.work / "qa-summary.json", summary)
        print(json.dumps(summary["counts"], ensure_ascii=False), flush=True)
        return summary


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--root", type=Path, required=True)
    cli.add_argument("--work", type=Path, required=True)
    cli.add_argument("--watch", action="store_true")
    cli.add_argument("--threads", type=int, default=1, choices=range(1, 5))
    cli.add_argument("--interval", type=float, default=8)
    args = cli.parse_args()
    root, work = args.root.resolve(strict=True), args.work.resolve(strict=True)
    if root not in work.parents or not .25 <= args.interval <= 60:
        raise ValueError("Work must be inside this project; interval must be 0.25..60 seconds")
    os.environ.update(AIREAD_ROOT=str(root), AIREAD_DATA=str(root / "studio/data"))
    sys.path.insert(0, str(root / "studio/app"))
    import engine
    import fcntl
    with (work / "qa.lock").open("a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        checker = Checker(root, work, engine, args.threads)
        while True:
            result = checker.scan()
            if not args.watch or result["generationComplete"]:
                return 0 if not result["pending"] and not result["errors"] else 2
            time.sleep(args.interval)


if __name__ == "__main__":
    sys.exit(main())
