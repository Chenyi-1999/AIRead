"""Record a short line with its real same-speaker neighbor, then propose a crop.

Full recordings and recognition evidence stay in context-takes. Only an aligned
crop becomes a native candidate, which the regular checker must still assess.
"""
import argparse
import io
import json
from pathlib import Path
import sys
import time
import wave

import align_recast
import record_qwen_chapter as recording


def chars(text):
    return [char.lower() for char in text if char.isalnum()]


def context_request(recorder, line_id, neighbor_id, seed_offset=0):
    lines = recorder.state["lines"]
    indexes = {line["id"]: index for index, line in enumerate(lines)}
    recording.require(line_id in indexes and neighbor_id in indexes, "unknown context line")
    left, right = indexes[line_id], indexes[neighbor_id]
    recording.require(abs(left - right) == 1, "context must be a real adjacent line")
    target, neighbor = lines[left], lines[right]
    recording.require(target["role"] == neighbor["role"], "context speaker differs")
    texts = [recorder.engine._spoken_text(lines[i]["text"].strip()) for i in sorted((left, right))]
    target_position = int(left > right)
    recording.require(1 <= len(chars(texts[target_position])) <= 8, "target must contain 1..8 characters")
    recording.require(len(chars(texts[1 - target_position])) >= 4, "context neighbor is too short")
    recording.require(sum(map(len, texts)) <= 360, "context exceeds one bounded take")
    job = recorder.bind_job(recording.requests(recorder.state, recorder.engine,
        [{"lineId": line_id, "seedOffset": seed_offset}])[0])
    request = {"version": 1, "stateSha256": recorder.state_sha, "inputs": recorder.inputs,
               "target": job, "lineIds": [lines[i]["id"] for i in sorted((left, right))],
               "texts": texts, "targetPosition": target_position,
               "spokenText": "".join(texts), "seed": job["seed"],
               "profileIdentity": job["profileIdentity"], "referenceSha256": job["referenceSha256"]}
    request["fingerprint"] = recording.fingerprint(request)
    return request


def record_full(recorder, request):
    folder = recorder.work / "context-takes" / request["fingerprint"]
    folder.mkdir(parents=True, exist_ok=True)
    source = folder / "request.json"
    if source.exists():
        recording.require(recording.read(source) == request, "context request changed")
    else:
        recording.atomic(source, request)
    role = request["target"]["role"]
    ref = recorder.reference(role)
    recording.require(ref["referenceSha256"] == request["referenceSha256"] and
                      ref["profileIdentity"] == request["profileIdentity"], "context reference changed")
    segment = "context-" + request["fingerprint"][:24]
    cap = min(2048, max(128, len(request["spokenText"]) * 8 + 80))
    manifest = {"actor": role, "model": str(recorder.model), "codec": str(recorder.codec),
                "ref_spk": str(ref["directory"] / "reference.spk"),
                "ref_rvq": str(ref["directory"] / "reference.rvq"), "ref_text": ref["text"],
                "lang": "chinese", "sampling": {"temperature": .75, "max_new_tokens": cap},
                "segments": [{"id": segment, "text": request["spokenText"], "seed": request["seed"]}]}
    path = folder / "manifest.json"
    if path.exists():
        recording.require(recording.read(path) == manifest, "context manifest changed")
    else:
        recording.atomic(path, manifest)
    prepared = recorder.offline.manifest(path)
    staging = folder / "work"
    for phase in ("ar", "decode"):
        log = folder / (phase + "-" + str(time.time_ns()) + ".log")
        with recorder.model_lock() as fd:
            recorder.recover_stale_lock(staging)
            with recorder.offline.locked(staging):
                def runner(argv, check=False):
                    import subprocess
                    return subprocess.CompletedProcess(argv, recorder.run(argv, log, fd))
                code = recorder.offline.execute(phase, prepared, recorder.binary, staging, runner=runner)
        recording.require(code == 0, "context native " + phase + " failed")
        recorder.unchanged()
    identity = recorder.offline.bind(prepared, recorder.binary, staging)
    item = prepared["segments"][0]
    output = staging / "segments" / segment
    meta = recorder.offline.codes_receipt(prepared, item, output, identity)
    recording.require(meta is not None and recorder.offline.audio_receipt(item, output, identity, meta),
                      "context audio receipt invalid")
    recording.require(meta["T"] - meta["seed_frames"] < cap, "context did not reach EOS")
    full = output / "audio.wav"
    recorder.engine._wave_stats(full)
    info = dict(request, source=str(full), stageIdentity=identity, **recording.wav_info(full))
    receipt = folder / "full.json"
    if receipt.exists():
        recording.require(recording.read(receipt) == info, "full context recording changed")
    else:
        recording.atomic(receipt, info)
    return folder, info


class SenseVoice:
    def __init__(self, root, threads=1):
        from check_qwen_chapter import Recognizer
        self.recognizer = Recognizer(root, threads).recognizer

    def hear(self, pcm):
        import audioop
        import numpy as np
        padding = .24
        raw = audioop.ratecv(pcm, 2, 1, 24000, 16000, None)[0]
        samples = np.frombuffer(bytes(7680) + raw + bytes(11520), dtype="<i2").astype(np.float32) / 32768
        stream = self.recognizer.create_stream()
        stream.accept_waveform(16000, samples)
        self.recognizer.decode_stream(stream)
        result = stream.result
        tokens = list(result.tokens)
        timestamps = [max(0, float(t) - padding) for t in result.timestamps]
        return {"heard": result.text, "tokens": tokens, "timestamps": timestamps,
                "paddingSeconds": padding, "recognizer": "SenseVoice CPU use_itn=False"}


def boundary_comparison(request, recognition, lexicon_path=None):
    tokens, stamps = recognition["tokens"], recognition["timestamps"]
    actual = [c for token in tokens for c in chars(token)]
    expected = [chars(text) for text in request["texts"]]
    target = request["targetPosition"]
    boundary = expected[0][-4:] + expected[1] if target else expected[0] + expected[1][:4]
    heard = actual[-len(boundary):] if target else actual[:len(boundary)]
    result = {"expected": "".join(boundary), "heard": "".join(heard),
              "equivalences": [], "characterPhones": {}, "accepted": False}
    if len(tokens) != len(stamps) or not actual or len(heard) != len(boundary):
        return result
    target_start = len(expected[0][-4:]) if target else 0
    for index, (left, right) in enumerate(zip(boundary, heard)):
        if left == right:
            continue
        allowed = (request["target"]["lineId"] == "ls208-346" and
                   request["texts"][target] == "青滩，三月林。" and
                   index == target_start and (left, right) == ("青", "清"))
        if not allowed or lexicon_path is None:
            return result
        path = Path(lexicon_path)
        if not path.is_file():
            return result
        before = recording.sha(path)
        lexicon = recording.toned_lexicon(path)
        # Both characters must have one identical tone-bearing reading across
        # the dictionary, including readings found in word entries.
        phones = {("q0", "ing1")}
        if lexicon.get(left) != phones or lexicon.get(right) != phones:
            return result
        recording.require(recording.sha(path) == before, "context toned lexicon changed")
        result["equivalences"].append({"boundaryCharacterIndex": index,
            "targetCharacterIndex": 0, "expected": left, "heard": right,
            "phones": ["q0", "ing1"], "lineId": "ls208-346"})
        result["characterPhones"] = {"青": "q0 ing1", "清": "q0 ing1"}
        result["lexicon"] = {"path": str(path), "sha256": before,
            "readings": {"青": [["q0", "ing1"]], "清": [["q0", "ing1"]]}}
    result["accepted"] = True
    return result


def aligned_ranges(source, request, recognition, comparison=None):
    comparison = comparison or boundary_comparison(request, recognition)
    if not comparison["accepted"]:
        return None
    return align_recast.split_recording(source, request["texts"], recognition["tokens"],
        recognition["timestamps"], character_phones=comparison["characterPhones"],
        overall_match_min=.94, line_match_min=.94, quiet_dbfs=-36,
        minimum_silence_seconds=.03, boundary_margin_seconds=.18)


def crop_candidate(recorder, request, folder, full, recognizer):
    recorder.unchanged()
    recording.require(request["stateSha256"] == recorder.state_sha and
                      full.get("fingerprint") == request["fingerprint"] and
                      all(full.get(key) == request[key] for key in
                          ("target", "lineIds", "texts", "spokenText", "seed",
                           "profileIdentity", "referenceSha256")), "context recording binding differs")
    source = Path(full["source"])
    recording.require(folder.resolve() in source.resolve().parents and not source.is_symlink(),
                      "full context source escapes its evidence directory")
    recording.require(recording.wav_info(source) == {key: full[key] for key in
                      ("sha256", "pcmSha256", "duration")}, "full context recording corrupted")
    recording.require(recorder.reference(request["target"]["role"])["referenceSha256"] ==
                      request["referenceSha256"], "context actor reference changed")
    with wave.open(str(source), "rb") as wav:
        frames = wav.getnframes()
        pcm = wav.readframes(frames)
    recognition = recognizer.hear(pcm)
    lexicon_path = getattr(recorder, "root", Path(".")) / "studio/zipvoice/model/lexicon.txt"
    comparison = boundary_comparison(request, recognition, lexicon_path)
    ranges = aligned_ranges(source, request, recognition, comparison)
    if ranges is not None:
        ranges = [list(pair) for pair in ranges]
    evidence = {"version": 1, "requestFingerprint": request["fingerprint"],
                "stateSha256": recorder.state_sha, "fullSha256": full["sha256"],
                "fullPcmSha256": full["pcmSha256"], "stageIdentity": full["stageIdentity"],
                "referenceSha256": full["referenceSha256"], "recognition": recognition,
                "comparison": comparison,
                "ranges": ranges, "acceptedForIndependentChecking": ranges is not None}
    alignment = folder / ("alignment-" + recording.fingerprint(evidence)[:24] + ".json")
    if alignment.exists():
        recording.require(recording.read(alignment) == evidence, "context recognition evidence changed")
    else:
        recording.atomic(alignment, evidence)
    if ranges is None:
        print("[Context] retained full recording; recognition or silence needs review", flush=True)
        return None
    low, high = ranges[request["targetPosition"]]
    recording.require(0 <= low < high <= frames, "invalid context crop frames")
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wav:
        wav.setparams((1, 2, 24000, 0, "NONE", "not compressed"))
        wav.writeframes(pcm[low * 2:high * 2])
    crop = folder / ("candidate-%d-%d.wav" % (low, high))
    payload = buf.getvalue()
    if crop.exists():
        recording.require(crop.read_bytes() == payload, "context crop changed")
    else:
        from check_qwen_chapter import atomic_bytes
        atomic_bytes(crop, payload)
    recorder.engine._wave_stats(crop)
    context = {"kind": "context-crop", "fullSource": str(source), "fullSha256": full["sha256"],
               "fullPcmSha256": full["pcmSha256"], "requestFingerprint": request["fingerprint"],
               "alignmentSource": str(alignment), "alignmentSha256": recording.sha(alignment),
               "lineIds": request["lineIds"], "texts": request["texts"],
               "inputText": request["spokenText"], "targetPosition": request["targetPosition"],
               "cropStartFrame": low, "cropEndFrame": high, "sampleRate": 24000}
    record = dict(request["target"], kind="context-crop", context=context,
                  source=str(crop), stageIdentity=full["stageIdentity"], **recording.wav_info(crop))
    record["fingerprint"] = recording.fingerprint({"target": request["target"], "context": context,
                                                  "crop": record["sha256"]})
    record["key"] = request["target"]["key"][:45] + "-context-" + record["fingerprint"][:20]
    dest = recorder.work / "native" / (record["key"] + ".json")
    if dest.exists():
        recording.require(recording.read(dest) == record, "context native candidate changed")
    else:
        recording.atomic(dest, record)
    recorder.unchanged()
    print("[Context] candidate for regular checker: " + str(dest), flush=True)
    return record


def reuse_full(recorder, request):
    recorder.unchanged()
    folder = recorder.work / "context-takes" / request["fingerprint"]
    recording.require(recording.read(folder / "request.json") == request, "saved context request differs")
    full = recording.read(folder / "full.json")
    recording.require(all(full.get(key) == value for key, value in request.items()),
                      "saved context binding differs")
    source = Path(full["source"])
    recording.require(not source.is_symlink() and folder.resolve() in source.resolve().parents,
                      "saved context source escapes evidence directory")
    recording.require(recording.wav_info(source) == {key: full[key] for key in
                      ("sha256", "pcmSha256", "duration")}, "saved context source corrupted")
    return folder, full


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--work", required=True, type=Path)
    parser.add_argument("--line-id", required=True)
    parser.add_argument("--neighbor-id", required=True)
    parser.add_argument("--seed-offset", type=int, default=0)
    parser.add_argument("--threads", type=int, default=1)
    parser.add_argument("--reuse-full", action="store_true",
                        help="only recheck the existing bound full recording; never run native inference")
    args = parser.parse_args()
    recording.require(recording.fcntl is not None, "context recording execution requires Linux")
    recorder = recording.Recorder(args.root, args.work, 1)
    with (recorder.work / "production.lock").open("a+b") as lock:
        recording.fcntl.flock(lock.fileno(), recording.fcntl.LOCK_EX | recording.fcntl.LOCK_NB)
        request = context_request(recorder, args.line_id, args.neighbor_id, args.seed_offset)
        folder, full = (reuse_full(recorder, request) if args.reuse_full else record_full(recorder, request))
        candidate = crop_candidate(recorder, request, folder, full, SenseVoice(recorder.root, args.threads))
        if candidate is None:
            sys.exit(2)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, KeyError, TypeError) as error:
        print("[Context] FAILED: " + str(error), file=sys.stderr)
        sys.exit(1)
