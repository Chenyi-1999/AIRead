#!/usr/bin/env python3
"""Resume CPU Qwen recording from a fixed state.json and exact actor references.

This private producer writes source recordings and receipts under --work. A
separate quality-control step decides which takes enter reviewed-takes.
Explicit retry objects may supply spokenText for equal-length, dictionary-
verified same-tone Han substitutions or punctuation replacements. A separate
layout-only path may edit pause punctuation and spaces while retaining every
other Unicode character exactly. Evidence indices refer to the normalized
source, and original text/direction are retained.
"""
import argparse
import contextlib
import hashlib
import importlib.util
import json
import math
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import time
import unicodedata
import wave

try:
    import fcntl
except ImportError:
    fcntl = None

SAFE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}\Z")
CPU_ENV = {"QWEN_CPU_CONTEXT": "2048", "QWEN_CPU_THREADS": "4",
           "QWEN_MMAP_TEXT_EMBEDDING": "1", "OMP_NUM_THREADS": "4",
           "OPENBLAS_NUM_THREADS": "1", "PYTHONDONTWRITEBYTECODE": "1"}
FINAL_ME_PHRASES = {"ls208-007": "虞妙妙么", "ls208-067": "成仙么", "ls208-353": "因为侥幸么"}
PAUSE_PUNCTUATION = set("，。、！？；：…,.!?;:—–-“”‘’\"'")
MAX_SPOKEN_TEXT = 2400
MAX_LAYOUT_ADDITIONS = 64


def require(condition, message):
    if not condition:
        raise ValueError(message)


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def sha(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def fingerprint(value):
    data = json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def atomic(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    pending = path.with_name(path.name + ".tmp-" + str(os.getpid()))
    with pending.open("w", encoding="utf-8") as output:
        json.dump(value, output, ensure_ascii=False, indent=2, allow_nan=False)
        output.write("\n")
        output.flush()
        os.fsync(output.fileno())
    os.replace(pending, path)


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def wav_info(path):
    with wave.open(str(path), "rb") as audio:
        require((audio.getnchannels(), audio.getsampwidth(), audio.getframerate()) ==
                (1, 2, 24000), "expected mono 24 kHz PCM16")
        count = audio.getnframes()
        pcm = audio.readframes(count)
    require(count > 0 and len(pcm) == count * 2, "empty or truncated recording")
    return {"sha256": sha(path), "pcmSha256": hashlib.sha256(pcm).hexdigest(),
            "duration": count / 24000}


def toned_lexicon(path, single_only=False):
    """Retain all attested tones, including readings found in word entries."""
    result = {}
    for row in Path(path).read_text(encoding="utf-8-sig").splitlines():
        fields = row.split()
        if not fields:
            continue
        word, phones = fields[0], fields[1:]
        if single_only and len(word) != 1:
            continue
        if len(phones) != 2 * len(word) or not all(re.fullmatch(r"[a-z]+[0-5]", phone) for phone in phones):
            continue
        for index, char in enumerate(word):
            result.setdefault(char, set()).add(tuple(phones[2 * index:2 * index + 2]))
    return result


def layout_character(char):
    return unicodedata.category(char).startswith("P") or char.isspace()


def semantic_characters(text):
    # No compatibility normalization: fullwidth letters, digits and symbols keep
    # their original identity, as do combining marks and invisible format codes.
    return "".join(char for char in text if not layout_character(char))


def punctuation_layout_changes(original, replacement):
    semantic = semantic_characters(original)
    require(semantic == semantic_characters(replacement), "layout-only retry must preserve every semantic character")
    require(len(replacement) <= min(MAX_SPOKEN_TEXT, len(original) + MAX_LAYOUT_ADDITIONS),
            "layout-only spokenText exceeds the bounded pause-edit length")

    def gaps(text):
        start = 0
        result = []
        for index, char in enumerate(text):
            if not layout_character(char):
                result.append((start, text[start:index]))
                start = index + 1
        result.append((start, text[start:]))
        return result

    def pause_character(char):
        return char in PAUSE_PUNCTUATION or unicodedata.category(char) == "Zs" or char in "\t\r\n"

    changes = []
    pairs = zip(gaps(original), gaps(replacement))
    for gap_index, ((index, before), (new_index, after)) in enumerate(pairs):
        if before != after:
            require(not (0 < gap_index < len(semantic) and semantic[gap_index - 1].isdecimal()
                         and semantic[gap_index].isdecimal()), "layout-only retry cannot change a numeric separator")
            require(all(pause_character(char) for char in before + after),
                    "layout-only retry supports pause punctuation and ordinary whitespace")
            changes.append({"index": index, "replacementIndex": new_index,
                            "from": before, "to": after, "kind": "punctuation-layout"})
    return changes


def spoken_changes(original, replacement, lexicon, line_id=None, single_lexicon=None):
    """Keep legacy equal-length changes separate from exact-character pause edits."""
    require(isinstance(replacement, str), "spokenText must be a string")
    require(len(replacement) <= MAX_SPOKEN_TEXT, "spokenText exceeds the per-line limit")
    legacy_punctuation = len(original) == len(replacement) and all(
        a == b or unicodedata.category(a).startswith("P") and unicodedata.category(b).startswith("P")
        for a, b in zip(original, replacement))
    if not legacy_punctuation and semantic_characters(original) == semantic_characters(replacement):
        return punctuation_layout_changes(original, replacement)
    require(len(replacement) == len(original), "spokenText word changes must retain the normalized source length")
    changes = []
    for index, (before, after) in enumerate(zip(original, replacement)):
        if before == after:
            continue
        change = {"index": index, "from": before, "to": after}
        if unicodedata.category(before).startswith("P") and unicodedata.category(after).startswith("P"):
            change["kind"] = "punctuation"
        else:
            require(unicodedata.name(before, "").startswith("CJK UNIFIED IDEOGRAPH-") and
                    unicodedata.name(after, "").startswith("CJK UNIFIED IDEOGRAPH-"),
                    "spokenText may change only Han homophones or punctuation at index %d" % index)
            first, second = lexicon.get(before, set()), lexicon.get(after, set())
            phrase = FINAL_ME_PHRASES.get(line_id)
            single = single_lexicon or {}
            final_me = (before == "么" and after == "麼" and phrase is not None and
                        original[:index + 1].endswith(phrase) and
                        all(unicodedata.category(char).startswith("P") for char in original[index + 1:]) and
                        single.get(before) == single.get(after) == {("m0", "e5")})
            if final_me:
                change.update(kind="contextual-homophone", lineId=line_id, phrase=phrase,
                              phones=["m0", "e5"],
                              dictionaryEntries={before: [list(p) for p in sorted(single[before])],
                                                 after: [list(p) for p in sorted(single[after])]})
            else:
                require({before, after} != {"么", "麼"},
                        "么/麼 changes require an approved sentence-final line and phrase")
                require(len(first) == len(second) == 1 and first == second,
                        "missing, ambiguous, or different-tone pronunciation at index %d: %s -> %s" %
                        (index, before, after))
                change.update(kind="homophone", phones=list(next(iter(first))))
        changes.append(change)
    return changes


def requests(state, engine, retry=None, lexicon_path=None):
    roles = {role["id"]: role for role in state["roles"]}
    lines = {line["id"]: (index, line) for index, line in enumerate(state["lines"])}
    require(len(lines) == len(state["lines"]), "duplicate line IDs")
    wanted = retry if retry is not None else list(lines)
    jobs = []
    lexicon = None
    singles = None
    lexicon_digest = None
    for item in wanted:
        require(isinstance(item, (str, dict)), "recording request must be a line ID or object")
        if isinstance(item, dict):
            require(not (set(item) - {"lineId", "seedOffset", "spokenText"}), "unknown retry request field")
        ident = item if isinstance(item, str) else item["lineId"]
        offset = 0 if retry is None else (371 if isinstance(item, str) else item.get("seedOffset", 371))
        require(type(offset) is int and 0 <= offset <= 2147483647, "invalid seed offset")
        require(isinstance(ident, str) and SAFE_ID.fullmatch(ident) and ident in lines,
                "unknown or unsafe line ID")
        index, line = lines[ident]
        role = roles[line["role"]]
        require(SAFE_ID.fullmatch(role["id"]), "unsafe role ID")
        text = engine._spoken_text(line["text"].strip())
        changes = []
        override = isinstance(item, dict) and "spokenText" in item
        if override:
            require(retry is not None, "spokenText override is restricted to explicit retries")
            replacement = item["spokenText"]
            require(isinstance(replacement, str), "spokenText must be a string")
            require(len(replacement) <= MAX_SPOKEN_TEXT, "spokenText exceeds the per-line limit")
            same_words = semantic_characters(text) == semantic_characters(replacement)
            require(same_words or len(replacement) == len(text),
                    "spokenText cannot mix word changes with a length-changing layout edit")
            needs_lexicon = not same_words
            if needs_lexicon and lexicon is None:
                require(lexicon_path is not None, "Han spokenText changes require the project's toned lexicon")
                lexicon_digest = sha(lexicon_path)
                lexicon = toned_lexicon(lexicon_path)
            if needs_lexicon and singles is None and ident in FINAL_ME_PHRASES:
                singles = toned_lexicon(lexicon_path, single_only=True)
            changes = spoken_changes(text, replacement, lexicon or {}, ident, singles)
            text = replacement
        if not engine._has_speech(text):
            continue
        seed = role["seed"]
        require(type(seed) is int and 0 <= seed <= 2147483647, "invalid actor seed")
        key = ident + ("-r%d" % offset if retry is not None else "")
        require(len(key) <= 96, "recording key is too long")
        jobs.append({"key": key, "lineId": ident, "index": index, "role": role["id"],
                     "text": line["text"], "spokenText": text, "direction": line["direction"],
                     "seed": seed + offset, "seedOffset": offset})
        if changes:
            jobs[-1]["spokenTextChanges"] = changes
            if any(change["kind"] not in ("punctuation", "punctuation-layout") for change in changes):
                require(sha(lexicon_path) == lexicon_digest, "pronunciation lexicon changed while validating retry")
                jobs[-1]["pronunciationLexiconSha256"] = lexicon_digest
    require(len({job["key"] for job in jobs}) == len(jobs), "duplicate recording request")
    return jobs


class Recorder:
    def __init__(self, root, work, batch_size=6):
        self.root = Path(root).resolve(strict=True)
        self.work = Path(work).resolve(strict=True)
        self.data = self.root / "studio/data"
        self.qwen = self.root / "studio/qwen-cpu"
        self.batch_size = batch_size
        os.environ.update(AIREAD_ROOT=str(self.root), AIREAD_DATA=str(self.data))
        app = self.root / "studio/app/engine.py"
        if not app.is_file():
            app = self.root / "studio/engine.py"
        self.engine = load_module("chapter_qwen_engine", app)
        self.offline = load_module("chapter_qwen_offline", self.qwen / "qwentts.cpp/tools/offline-book.py")
        self.state = read(self.work / "state.json")
        require(self.state.get("model") == "qwen3", "state model must be qwen3")
        self.state_sha = sha(self.work / "state.json")
        self.roles = {role["id"]: role for role in self.state["roles"]}
        self.binary = self.qwen / "build/qwen-offline"
        self.model = self.qwen / "models/qwen-talker-1.7b-base-Q4_K_M.gguf"
        self.codec = self.qwen / "models/qwen-tokenizer-12hz-Q8_0.gguf"
        self.inputs = {str(path): sha(path) for path in (self.binary, self.model, self.codec)}
        binding = {"stateSha256": self.state_sha, "inputs": self.inputs}
        bound = self.work / "source.json"
        if bound.exists():
            require(read(bound) == binding, "work directory is bound to different chapter inputs")
        else:
            require(not any((self.work / "native").glob("*.json")), "unbound work directory has recordings")
            atomic(bound, binding)
        self.refs = {}

    def unchanged(self):
        require(sha(self.work / "state.json") == self.state_sha, "chapter source changed during production")
        require(all(sha(Path(path)) == value for path, value in self.inputs.items()),
                "native model or binary changed during production")
        lexicon = getattr(self, "pronunciation_input", None)
        if lexicon is not None:
            require(sha(lexicon["path"]) == lexicon["sha256"], "pronunciation lexicon changed during retry")
        for role, ref in self.refs.items():
            anchor = self.engine._load_anchor(self.roles[role])
            require(anchor is not None and anchor[1] == ref["text"] and
                    sha(anchor[0]) == ref["referenceSha256"], "actor reference changed: " + role)

    def web_busy(self):
        state = read(self.data / "studio.json")
        require(isinstance(state.get("jobs"), list), "invalid live jobs registry")
        return any(job["status"] in ("queued", "running") for job in state["jobs"])

    @contextlib.contextmanager
    def model_lock(self):
        require(fcntl is not None, "recording execution requires Linux fcntl")
        # The server creates this shared lock with its service account. Opening
        # read-only also works when a root-owned historical lock is encountered.
        path = self.data / "render-resource.lock"
        if not path.exists():
            with path.open("xb"):
                pass
            if os.geteuid() == 0:
                owner = self.data.stat()
                os.chown(path, owner.st_uid, owner.st_gid)
            path.chmod(0o640)
        while True:
            if self.web_busy():
                time.sleep(2)
                continue
            handle = path.open("rb")
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                handle.close()
                time.sleep(2)
                continue
            if not self.web_busy():
                break
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            handle.close()
        try:
            self.unchanged()
            yield handle.fileno()
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            handle.close()

    def run(self, argv, log, fd):
        started = time.monotonic()
        env = dict(os.environ, **CPU_ENV)
        with log.open("ab") as output:
            child = subprocess.Popen([str(value) for value in argv], stdout=output,
                                     stderr=subprocess.STDOUT, env=env, cwd=self.root,
                                     pass_fds=(fd,))
            try:
                _, status, usage = os.wait4(child.pid, 0)
                child.returncode = os.waitstatus_to_exitcode(status)
            except BaseException:
                child.terminate()
                child.wait()
                raise
        receipt = {"exit": child.returncode, "wall": round(time.monotonic() - started, 6),
                   "peakMiB": round(usage.ru_maxrss / 1024, 3), "time": time.time(), "env": CPU_ENV}
        atomic(log.with_suffix(".json"), receipt)
        return child.returncode

    def reference(self, role_id):
        if role_id in self.refs:
            return self.refs[role_id]
        role = self.roles[role_id]
        anchor = self.engine._load_anchor(role)
        require(anchor is not None and self.engine._qwen_voice(role, anchor),
                "native Qwen reference missing for " + role_id)
        identity = self.engine._identity(role)[0]
        info = {"profileIdentity": identity, "referenceSha256": sha(anchor[0]), "text": anchor[1]}
        folder = self.work / "references" / (role_id + "-" + identity[:16])
        folder.mkdir(parents=True, exist_ok=True)
        record = folder / "encoded.json"
        wav = folder / "reference.wav"
        if record.exists():
            saved = read(record)
            require(all(saved.get(key) == value for key, value in info.items()), "encoded actor identity changed")
            require(all(sha(folder / name) == value for name, value in saved["files"].items()),
                    "encoded reference was corrupted")
        else:
            shutil.copyfile(anchor[0], wav)
            require(sha(wav) == info["referenceSha256"], "reference copy changed")
            with self.model_lock() as fd:
                code = self.run([self.qwen / "build/qwen-codec", "--device", "CPU", "--model", self.codec,
                                 "--talker", self.model, "-i", wav], folder / "encode.log", fd)
            require(code == 0, "reference encoding failed: " + role_id)
            rvq, spk = folder / "reference.rvq", folder / "reference.spk"
            require(rvq.stat().st_size > 0 and rvq.stat().st_size % 22 == 0, "invalid reference RVQ")
            values = spk.read_bytes()
            require(len(values) == 8192 and all(math.isfinite(v[0]) for v in struct.iter_unpack("<f", values)),
                    "invalid speaker embedding")
            atomic(record, dict(info, files={name: sha(folder / name) for name in
                                           ("reference.wav", "reference.rvq", "reference.spk")}))
        result = dict(info, directory=folder)
        self.refs[role_id] = result
        return result

    def bind_job(self, job):
        ref = self.reference(job["role"])
        value = dict(job, profileIdentity=ref["profileIdentity"], referenceSha256=ref["referenceSha256"])
        value["fingerprint"] = fingerprint({"job": value, "state": self.state_sha, "inputs": self.inputs})
        return value

    def existing(self, job):
        path = self.work / "native" / (job["key"] + ".json")
        if not path.exists():
            return False
        record = read(path)
        require(all(record.get(key) == value for key, value in job.items()), "recording source differs: " + job["key"])
        source = Path(record["source"])
        require(self.work in source.resolve().parents, "source escapes private work directory")
        actual = wav_info(source)
        require(all(actual[key] == record[key] for key in actual), "committed recording was corrupted")
        return True

    def batch(self, jobs):
        role = jobs[0]["role"]
        ref = self.refs[role]
        key = role + "-" + fingerprint([job["fingerprint"] for job in jobs])[:20]
        folder = self.work / "batches" / key
        folder.mkdir(parents=True, exist_ok=True)
        cap = min(2048, max(128, max(len(job["spokenText"]) for job in jobs) * 8 + 80))
        manifest = {"actor": role, "model": str(self.model), "codec": str(self.codec),
                    "ref_spk": str(ref["directory"] / "reference.spk"),
                    "ref_rvq": str(ref["directory"] / "reference.rvq"), "ref_text": ref["text"],
                    "lang": "chinese", "sampling": {"temperature": .75, "max_new_tokens": cap},
                    "segments": [{"id": job["key"], "text": job["spokenText"], "seed": job["seed"]} for job in jobs]}
        path = folder / "manifest.json"
        if path.exists():
            require(read(path) == manifest, "persisted batch manifest changed")
        else:
            atomic(path, manifest)
        prepared = self.offline.manifest(path)
        staging = folder / "work"
        for phase in ("ar", "decode"):
            log = folder / (phase + "-" + str(time.time_ns()) + ".log")
            with self.model_lock() as fd:
                self.recover_stale_lock(staging)
                with self.offline.locked(staging):
                    def runner(argv, check=False):
                        return subprocess.CompletedProcess(argv, self.run(argv, log, fd))
                    code = self.offline.execute(phase, prepared, self.binary, staging, runner=runner)
            require(code == 0, "native " + phase + " failed: " + str(folder))
            self.unchanged()
        identity = self.offline.bind(prepared, self.binary, staging)
        for job, item in zip(jobs, prepared["segments"]):
            output = staging / "segments" / job["key"]
            meta = self.offline.codes_receipt(prepared, item, output, identity)
            require(meta is not None and self.offline.audio_receipt(item, output, identity, meta),
                    "native audio receipt invalid")
            own_limit = min(2048, max(128, len(job["spokenText"]) * 8 + 80))
            require(meta["T"] - meta["seed_frames"] < own_limit, "line did not reach EOS within its limit")
            source = output / "audio.wav"
            record = dict(job, source=str(source), stageIdentity=identity, time=time.time(), **wav_info(source))
            self.engine._wave_stats(source)
            atomic(self.work / "native" / (job["key"] + ".json"), record)
            print("[Chapter] committed " + job["key"], flush=True)

    def recover_stale_lock(self, staging):
        # Called only while holding the inherited model flock, which outlives
        # an abruptly killed controller until its native child has exited.
        lock = staging / ".offline-lock"
        if not lock.exists():
            return
        owner = read(lock / "owner.json")
        require(owner.get("host") == os.uname().nodename and type(owner.get("pid")) is int,
                "unrecognized offline lock owner")
        try:
            os.kill(owner["pid"], 0)
        except ProcessLookupError:
            require(set(path.name for path in lock.iterdir()) == {"owner.json"}, "unexpected files in stale lock")
            (lock / "owner.json").unlink()
            lock.rmdir()
        else:
            raise ValueError("offline lock owner is still alive")

    def record(self, retry_path=None):
        retry = read(retry_path) if retry_path else None
        require(retry is None or isinstance(retry, list), "retry request must be an array")
        lexicon_path = self.root / "studio/zipvoice/model/lexicon.txt"
        raw_jobs = requests(self.state, self.engine, retry, lexicon_path)
        lexicon_hashes = {job["pronunciationLexiconSha256"] for job in raw_jobs if "pronunciationLexiconSha256" in job}
        require(len(lexicon_hashes) <= 1, "retry contains inconsistent pronunciation lexicons")
        self.pronunciation_input = ({"path": lexicon_path, "sha256": next(iter(lexicon_hashes))}
                                    if lexicon_hashes else None)
        wanted = [self.bind_job(job) for job in raw_jobs]
        pending = [job for job in wanted if not self.existing(job)]
        for role in dict.fromkeys(job["role"] for job in pending):
            actor = [job for job in pending if job["role"] == role]
            for offset in range(0, len(actor), self.batch_size):
                self.batch(actor[offset:offset + self.batch_size])
                self.write_index()
        self.unchanged()
        require(all(self.existing(job) for job in wanted), "requested lines remain incomplete")
        self.write_index()
        marker = "retry-" + fingerprint(retry)[:16] + ".done.json" if retry is not None else "recorded.json"
        atomic(self.work / marker, {"stateSha256": self.state_sha, "keys": [job["key"] for job in wanted],
                                   "count": len(wanted), "time": time.time()})

    def write_index(self):
        records = [read(path) for path in sorted((self.work / "native").glob("*.json"))]
        atomic(self.work / "index.json", {"version": 1, "stateSha256": self.state_sha, "takes": records})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--work", required=True, type=Path)
    parser.add_argument("--batch-size", type=int, default=6)
    parser.add_argument("--retry", type=Path,
                        help="JSON array of line IDs or {lineId, seedOffset, spokenText?}")
    args = parser.parse_args()
    require(1 <= args.batch_size <= 12, "batch size must be 1..12")
    require(fcntl is not None, "production execution requires Linux")
    recorder = Recorder(args.root, args.work, args.batch_size)
    with (recorder.work / "production.lock").open("a+b") as lock:
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("another chapter controller is active") from None
        recorder.record(args.retry)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, KeyError, TypeError) as error:
        print("[Chapter] FAILED: " + str(error), file=sys.stderr)
        sys.exit(1)
