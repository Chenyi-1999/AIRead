"""Bounded CPU voice rendering with identity-matched voice references.

Invariants: references always retain their exact transcript; effects never modify
the reference audio; audio.mp3 is published only after the complete mix validates.
The web process uses the standard library; sherpa runs in an isolated worker.
"""
import array
from contextlib import nullcontext
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import uuid
import wave


MAX_LINES = 800
MAX_TEXT = 40000
CHUNK_CHARS = 90
SAMPLE_RATE = 24000
MAX_DURATION = 7200
TARGET_LUFS = -18.0
TRUE_PEAK_DBTP = -1.5
RENDER_VERSION = 3
QWEN_MIX_VERSION = 1
QWEN_EDGE_SILENCE_SECONDS = 0.45
QWEN_EDGE_THRESHOLD = 64
QWEN_EDGE_HEADROOM_SECONDS = 0.12
QWEN_EDGE_TAILROOM_SECONDS = 0.17


def _number(value, default, low, high):
    try:
        result = float(value)
    except (TypeError, ValueError):
        result = default
    if not math.isfinite(result):
        result = default
    return max(low, min(high, result))


def _text(value, limit, field):
    if not isinstance(value, str) or len(value) > limit or "\x00" in value:
        raise ValueError("Invalid or overlong %s" % field)
    return value.strip()


def _root():
    return Path(os.environ["AIREAD_ROOT"]).resolve()


def _cache_dir():
    return Path(os.environ.get("AIREAD_DATA", str(_root() / "data"))) / "voice-anchors"


def _identity(role):
    name = _text(role.get("name", "角色"), 80, "role name")
    narrator = str(role.get("id", "")).lower() == "narrator" or any(
        word in name for word in ("旁白", "叙述", "讲述"))
    gender = _text(role.get("gender", "male"), 40, "gender")
    seed = int(_number(role.get("seed"), 42, 0, 2147483647))
    profile = {
        "version": 1, "gender": gender, "narrator": narrator, "seed": seed,
        "voice": _text(role.get("voice", "自然、清晰、有辨识度"), 300, "voice"),
        "traits": _text(role.get("traits", "自然表演"), 300, "traits"),
    }
    encoded = json.dumps(profile, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest(), profile


def _wave_stats(path):
    """Reject silence, corrupt files and excessive clipping without loading a file whole."""
    try:
        with wave.open(str(path), "rb") as audio:
            channels = audio.getnchannels()
            rate = audio.getframerate()
            frames = audio.getnframes()
            if audio.getsampwidth() != 2 or channels not in (1, 2) or rate < 8000:
                raise ValueError("Expected a 16-bit PCM WAV")
            duration = frames / float(rate)
            if not 0.15 <= duration <= 180:
                raise ValueError("Generated audio duration is outside safe limits")
            count = squares = clipped = peak = 0
            while True:
                raw = audio.readframes(16384)
                if not raw:
                    break
                values = array.array("h", raw)
                if sys.byteorder != "little":
                    values.byteswap()
                count += len(values)
                squares += sum(value * value for value in values)
                peak = max(peak, max((abs(value) for value in values), default=0))
                clipped += sum(abs(value) >= 32760 for value in values)
            if count != frames * channels:
                raise ValueError("Truncated WAV audio")
            if not count or peak < 64 or math.sqrt(squares / count) < 12:
                raise ValueError("Generated audio is silent or inaudible")
            if clipped / count > 0.15:
                raise ValueError("Generated audio is severely clipped")
            return duration
    except (wave.Error, EOFError) as exc:
        raise ValueError("Invalid generated WAV: %s" % exc) from exc


def import_anchor(role, wav, text):
    """Seed an explicitly matched role with an original PCM WAV and exact transcript.

    The caller must verify speaker identity. Atomic metadata points to an immutable
    WAV, so simultaneous renders cannot pair another recording with this transcript.
    """
    transcript = _text(text, 1000, "anchor transcript")
    if not transcript:
        raise ValueError("An anchor needs its exact transcript")
    source = Path(wav)
    if source.stat().st_size > 180 * SAMPLE_RATE * 4 + 4096:
        raise ValueError("Anchor audio is too large")
    _wave_stats(source)
    fingerprint, _ = _identity(role)
    folder = _cache_dir() / fingerprint
    folder.mkdir(parents=True, exist_ok=True)
    token = uuid.uuid4().hex
    audio = folder / (token + ".wav")
    pending = folder / (token + ".json.tmp")
    try:
        shutil.copyfile(str(source), str(audio))
        record = {"version": 1, "identity": fingerprint, "audio": audio.name,
                  "text": transcript, "sha256": hashlib.sha256(audio.read_bytes()).hexdigest()}
        pending.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
        os.replace(str(pending), str(folder / "anchor.json"))
    except BaseException:
        audio.unlink(missing_ok=True)
        raise
    finally:
        pending.unlink(missing_ok=True)
    return fingerprint


def _load_anchor(role):
    fingerprint, _ = _identity(role)
    folder = _cache_dir() / fingerprint
    try:
        meta = folder / "anchor.json"
        if meta.stat().st_size > 8192:
            return None
        record = json.loads(meta.read_text(encoding="utf-8"))
        filename = record["audio"]
        if record.get("identity") != fingerprint or not re.fullmatch(r"[a-f0-9]{32}\.wav", filename):
            return None
        transcript = _text(record["text"], 1000, "anchor transcript")
        audio = folder / filename
        if not transcript or audio.stat().st_size > 180 * SAMPLE_RATE * 4 + 4096:
            return None
        if hashlib.sha256(audio.read_bytes()).hexdigest() != record["sha256"]:
            return None
        _wave_stats(audio)
        return audio, transcript
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _chunks(text, limit=CHUNK_CHARS):
    # Keep punctuation and the exact substring used for each reference transcript.
    pieces = re.findall(r"[^。！？!?；;\n]+[。！？!?；;\n]*|[。！？!?；;\n]+", text)
    result = []
    current = ""
    for piece in pieces:
        while len(piece) > limit:
            if current.strip():
                result.append(current.strip())
                current = ""
            cut = max(piece.rfind(mark, 0, limit + 1) for mark in ("，", ",", "、", " "))
            cut = cut + 1 if cut >= limit // 2 else limit
            result.append(piece[:cut].strip())
            piece = piece[cut:]
        if len(current) + len(piece) > limit and current.strip():
            result.append(current.strip())
            current = ""
        current += piece
    if current.strip():
        result.append(current.strip())
    return [piece for piece in result if piece]


def _chinese_integer(digits):
    names = "零一二三四五六七八九"
    # Long identifiers and leading-zero codes retain every digit.
    if len(digits) > 12 or (len(digits) > 1 and digits.startswith("0")):
        return "".join(names[int(digit)] for digit in digits)
    number = int(digits)
    if not number:
        return names[0]
    groups = []
    while number:
        groups.append(number % 10000)
        number //= 10000
    result, skipped = "", False
    for index in range(len(groups) - 1, -1, -1):
        group = groups[index]
        if not group:
            skipped = bool(result)
            continue
        if result and (skipped or group < 1000):
            result += "零"
        pending_zero = False
        part = ""
        for divisor, unit in ((1000, "千"), (100, "百"), (10, "十"), (1, "")):
            digit, group = divmod(group, divisor)
            if digit:
                if pending_zero:
                    part += "零"
                part += names[digit] + unit
                pending_zero = False
            elif part and group:
                pending_zero = True
        result += part + ("", "万", "亿")[index]
        skipped = False
    return result[1:] if result.startswith("一十") else result


def _spoken_text(text):
    """Normalize integer tokens for Chinese TTS, leaving the editor state untouched.

    Decimal numbers, versions and Latin identifiers remain untouched. Four-digit
    years and leading-zero codes use individual digits; ordinary counts use units.
    """
    if not re.search(r"[\u3400-\u9fff]", text):
        return text

    def replace(match):
        digits = match.group()
        if len(digits) == 4 and text[match.end():].startswith("年"):
            return "".join("零一二三四五六七八九"[int(digit)] for digit in digits)
        return _chinese_integer(digits)

    return re.sub(r"(?<![A-Za-z0-9_.])[0-9]+(?![A-Za-z0-9_.])", replace, text)


def _pcm_peaks(path, count=192):
    """Compact relative peaks from the actual mono PCM mix, including its pauses."""
    frames = path.stat().st_size // 2
    peaks = []
    with path.open("rb") as audio:
        for index in range(count):
            size = ((index + 1) * frames // count - index * frames // count) * 2
            samples = array.array("h", audio.read(size))
            if sys.byteorder != "little":
                samples.byteswap()
            peaks.append(max((abs(value) for value in samples), default=0))
    maximum = max(peaks, default=0)
    return [round(peak / maximum, 4) if maximum else 0.0 for peak in peaks]


def _instruction(profile, direction):
    gender = profile["gender"].lower()
    gender_name = ("男性" if gender in ("male", "m", "男", "男性") else
                   "女性" if gender in ("female", "f", "女", "女性") else
                   "中性声线" if gender in ("neutral", "中性") else profile["gender"])
    if profile["narrator"]:
        identity = "%s旁白。保持设定中叙述者的年龄、声区和音色。" % gender_name
        acting = "用平常读书的口吻，按意群自然连读，在标点处换气。"
    else:
        identity = gender_name
        identity += "角色。始终保持同一个人的声线和身份，不模仿其他说话人。"
        acting = "按人物平时说话的方式把这句话说清。"
    return identity + "音色：" + profile["voice"] + "。性格：" + profile["traits"] + "。" + acting + "本句表演：" + (direction or "遵循原文语义")


class _Runner:
    def __init__(self, progress, total):
        self.progress, self.total, self.current, self.label = progress, total, 0, "准备音频"
        self.peak_kib = None
        self.deadline = time.monotonic() + _number(os.environ.get("AIREAD_JOB_TIMEOUT"), 14400, 30, 86400)
        self.timeout = _number(os.environ.get("AIREAD_CUE_TIMEOUT"), 420, 5, 1800)
        self.cue_deadline = None
        threads = int(_number(os.environ.get("AIREAD_THREADS"), 4, 1, min(16, os.cpu_count() or 1)))
        self.threads = threads
        self.env = dict(os.environ)
        for key in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "GGML_N_THREADS", "BREEZE_NUM_THREADS", "QWEN_CPU_THREADS"):
            self.env[key] = str(threads)

    def report(self, current, label):
        self.current, self.label = current, label
        self.progress(current, self.total, label)

    @staticmethod
    def _stop(process):
        if process.poll() is not None:
            return
        try:
            if os.name == "posix":
                os.killpg(process.pid, signal.SIGTERM)
            else:
                process.terminate()
            process.wait(timeout=2)
        except (OSError, subprocess.TimeoutExpired):
            try:
                if os.name == "posix":
                    os.killpg(process.pid, signal.SIGKILL)
                else:
                    process.kill()
                process.wait(timeout=2)
            except (OSError, subprocess.TimeoutExpired):
                pass

    def run(self, args, timeout=None, capture=None, input_text=None):
        deadline = min(self.deadline, time.monotonic() + (timeout or self.timeout))
        if self.cue_deadline is not None:
            deadline = min(deadline, self.cue_deadline)
        if time.monotonic() >= deadline:
            raise TimeoutError("Audio rendering exceeded its time limit")
        # A real file avoids unbounded capture buffers and pipe deadlocks.
        with (tempfile.TemporaryFile() if input_text is not None else nullcontext(None)) as source, \
                (Path(capture).open("w+b") if capture else tempfile.TemporaryFile()) as log:
            if source is not None:
                source.write(input_text.encode("utf-8"))
                source.seek(0)
            process = subprocess.Popen([str(arg) for arg in args], stdin=source if source is not None else subprocess.DEVNULL,
                                       stdout=log, stderr=log, env=self.env,
                                       start_new_session=(os.name == "posix"))
            next_progress = time.monotonic() + 1
            try:
                while process.poll() is None:
                    try:
                        status = Path("/proc/%s/status" % process.pid).read_text()
                        match = re.search(r"^VmHWM:\s+(\d+)\s+kB", status, re.M)
                        if match:
                            self.peak_kib = max(self.peak_kib or 0, int(match.group(1)))
                    except OSError:
                        pass
                    now = time.monotonic()
                    if now >= deadline:
                        raise TimeoutError("Audio command exceeded its time limit")
                    if now >= next_progress:
                        self.progress(self.current, self.total, self.label)
                        next_progress = now + 1
                    time.sleep(0.1)
                if process.returncode:
                    log.seek(0, 2)
                    size = log.tell()
                    log.seek(max(0, size - 2400))
                    details = log.read().decode("utf-8", errors="replace")
                    raise RuntimeError("Audio command failed (%s): %s" % (process.returncode, details))
            finally:
                self._stop(process)



def _prosody(direction):
    """Bounded signal processing, not instruction-conditioned ZipVoice inference."""
    slow = any(word in direction for word in ("缓慢", "放慢", "低沉", "低声", "轻声", "悲伤", "犹豫", "沉思", "哽咽", "从容"))
    fast = any(word in direction for word in ("急促", "快速", "加快", "激动", "愤怒", "兴奋", "紧张", "急切", "催促"))
    tempo = 1.07 if fast and not slow else 0.94 if slow and not fast else 1.0
    pause = 1.3 if slow else 0.8 if fast else 1.0
    return tempo, pause


def _has_speech(text):
    return any(character.isalnum() for character in text)


def _peak_limiter(ceiling):
    # FFmpeg 4 on the CPU host has an uncompensated five-ms lookahead.
    # Flush it at the end and remove the same delay at the start.
    return ("aformat=channel_layouts=mono,aresample=192000,apad=pad_dur=0.005,alimiter=limit=" + ceiling +
            ":attack=5:level=false,atrim=start=0.005,asetpts=PTS-STARTPTS")


def _level_cue(runner, ffmpeg, raw, processed, temp, index, pre, measured, gain):
    target = TARGET_LUFS + gain
    # A constant measured trim preserves phrasing. Short gated phrases can cause
    # FFmpeg's dynamic loudnorm mode to attenuate an already quiet clip severely.
    trim = target - measured["input_i"]
    for attempt in range(3):
        filters = pre + ",aformat=sample_fmts=fltp,volume=%.4fdB," % trim + _peak_limiter("0.81283")
        runner.run([ffmpeg, "-nostdin", "-v", "error", "-y", "-threads", str(runner.threads),
                    "-filter_threads", str(runner.threads), "-i", raw, "-af", filters,
                    "-ac", "1", "-ar", str(SAMPLE_RATE), "-c:a", "pcm_s16le", processed], 120)
        _wave_stats(processed)
        actual = _measure(runner, ffmpeg, ["-i", processed], temp, "cue-%d-output-%d" % (index, attempt))
        delta = target - actual["input_i"]
        if abs(delta) <= .45:
            return actual
        trim += max(-12, min(12, delta))
    if gain == 0 and abs(delta) > .8:
        raise ValueError("台词响度对齐失败：目标 %.1f LUFS，实测 %.1f" % (target, actual["input_i"]))
    return actual


def _expressive_reference(identity, direction, base):
    """Use a directed take by the same speaker when a matching take is installed."""
    styles = (("urgent", ("惊急", "断喝")), ("eerie", ("阴森",)), ("warm", ("温柔", "轻声招")))
    for style, words in styles:
        if not any(word in direction for word in words):
            continue
        folder = _cache_dir().parent / "voice-expression" / identity
        wav, transcript = folder / (style + ".wav"), folder / (style + ".txt")
        if wav.is_file() and transcript.is_file():
            return (wav, transcript.read_text(encoding="utf-8").strip()), style
    return base, None


def reviewed_key(role, text, direction, model):
    """Scope a checked recording to the exact script, acting direction and identity."""
    parts = [_identity(role)[0], text, direction, model]
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False).encode("utf-8")).hexdigest()


def _model_stamp(paths):
    # Weight files are immutable deployments. Include path, size and mtime so a
    # model replacement invalidates cues without hashing GBs on every request.
    return [(str(path.resolve()), path.stat().st_size, path.stat().st_mtime_ns) for path in paths]


def _cue_key(role, text, direction, model_stamp, anchor, model_choice):
    identity, profile = _identity(role)
    reference = hashlib.sha256(anchor[0].read_bytes()).hexdigest() if anchor else None
    value = {"version": RENDER_VERSION, "identity": identity, "text": text,
             "direction": direction, "model": model_choice, "weights": model_stamp,
             "reference": reference, "referenceText": anchor[1] if anchor else None,
             "speed": _number(role.get("speed"), 1, 0.65, 1.6),
             "gain": _number(role.get("gain"), 0, -18, 12)}
    if model_choice == "qwen3":
        value["qwenMixVersion"] = QWEN_MIX_VERSION
    if model_choice not in ("zipvoice", "qwen3"):
        value["instruction"] = _instruction(profile, direction)
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def _qwen_trim_edges(source, destination):
    """Copy Qwen PCM WAV with long quiet edges shortened; otherwise return source.

    This deliberately scans only simple 16-bit PCM mono/stereo WAVs. Unsupported
    or unreadable formats are left untouched. Interior pauses are never edited.
    """
    try:
        with wave.open(str(source), "rb") as audio:
            channels, width, rate, frames = (audio.getnchannels(), audio.getsampwidth(),
                                               audio.getframerate(), audio.getnframes())
            if (audio.getcomptype() != "NONE" or width != 2 or channels not in (1, 2)
                    or rate < 8000 or frames <= 0):
                return source
            first = last = None
            frame_index = 0
            while True:
                raw = audio.readframes(16384)
                if not raw:
                    break
                values = array.array("h", raw)
                if sys.byteorder != "little":
                    values.byteswap()
                usable = len(values) - len(values) % channels
                for offset in range(0, usable, channels):
                    if max(abs(values[offset + channel]) for channel in range(channels)) >= QWEN_EDGE_THRESHOLD:
                        if first is None:
                            first = frame_index
                        last = frame_index
                    frame_index += 1
            if frame_index != frames or first is None or last is None:
                return source
            head_silence, tail_silence = first / rate, (frames - 1 - last) / rate
            trim_head = head_silence >= QWEN_EDGE_SILENCE_SECONDS
            trim_tail = tail_silence >= QWEN_EDGE_SILENCE_SECONDS
            if not trim_head and not trim_tail:
                return source
            start = max(0, first - int(QWEN_EDGE_HEADROOM_SECONDS * rate)) if trim_head else 0
            end = min(frames, last + 1 + int(QWEN_EDGE_TAILROOM_SECONDS * rate)) if trim_tail else frames
            if end <= start:
                return source
            audio.rewind()
            audio.setpos(start)
            with wave.open(str(destination), "wb") as output:
                output.setnchannels(channels)
                output.setsampwidth(width)
                output.setframerate(rate)
                remaining = end - start
                while remaining:
                    count = min(16384, remaining)
                    data = audio.readframes(count)
                    if len(data) != count * channels * width:
                        return source
                    output.writeframesraw(data)
                    remaining -= count
        return destination
    except (OSError, EOFError, wave.Error, ValueError, OverflowError):
        return source


def _measure(runner, ffmpeg, input_args, temp, name, filters=None, timeout=120):
    log = temp / (name + ".log")
    analysis = (filters + "," if filters else "") + "loudnorm=I=-18:TP=-1.8:LRA=11:print_format=json"
    runner.run([ffmpeg, "-nostdin", "-hide_banner", "-v", "info", "-threads", str(runner.threads),
                "-filter_threads", str(runner.threads), *input_args, "-af", analysis,
                "-f", "null", "-"], timeout, capture=log)
    contents = log.read_text(encoding="utf-8", errors="replace")
    matches = re.findall(r'\{[^{}]*"input_i"[^{}]*\}', contents, re.S)
    if not matches:
        raise ValueError("ffmpeg did not report EBU R128 measurements")
    measurement = json.loads(matches[-1])
    # The measurement describes the input. FFmpeg 4 may report an infinite
    # offset for its unused trial output even when input LUFS and TP are valid.
    for key in ("input_i", "input_tp", "input_lra", "input_thresh"):
        value = float(measurement[key])
        if not math.isfinite(value):
            raise ValueError("Cannot measure speech loudness (silent or too short)")
        measurement[key] = value
    return measurement


class _ZipSession:
    """Single writer protocol; response files avoid blocking pipes and log deadlocks."""
    def __init__(self, runner, model_dir, temp):
        self.runner, self.temp = runner, temp
        self.log = (temp / "zipvoice.log").open("w+b")
        interpreter = Path(os.environ.get("AIREAD_ZIP_PY", str(_root() / "studio/zipvoice/venv/bin/python")))
        if not interpreter.is_file():
            self.log.close()
            raise RuntimeError("ZipVoice isolated Python is missing: " + str(interpreter))
        try:
            self.process = subprocess.Popen([str(interpreter), "-u", str(Path(__file__).with_name("zipvoice_cpu.py")),
                "--model", str(model_dir), "--threads", str(runner.threads)], stdin=subprocess.PIPE,
                stdout=self.log, stderr=self.log, env=runner.env, start_new_session=(os.name == "posix"))
        except BaseException:
            self.log.close()
            raise

    def generate(self, text, anchor, output, index):
        response = self.temp / ("zip-%04d.json" % index)
        request = {"text": text, "reference_audio": str(anchor[0]), "reference_text": anchor[1],
                   "output": str(output), "result": str(response)}
        try:
            self.process.stdin.write((json.dumps(request, ensure_ascii=False) + "\n").encode("utf-8"))
            self.process.stdin.flush()
        except (OSError, BrokenPipeError) as exc:
            raise RuntimeError("ZipVoice worker closed its request pipe") from exc
        next_progress = 0
        while not response.exists():
            if self.process.poll() is not None:
                self.log.seek(0, 2)
                self.log.seek(max(0, self.log.tell() - 2400))
                raise RuntimeError("ZipVoice worker failed: " + self.log.read().decode("utf-8", errors="replace"))
            now = time.monotonic()
            if now >= min(self.runner.deadline, self.runner.cue_deadline or self.runner.deadline):
                raise TimeoutError("ZipVoice synthesis exceeded its time limit")
            if now >= next_progress:
                try:
                    status = Path("/proc/%s/status" % self.process.pid).read_text()
                    match = re.search(r"^VmHWM:\s+(\d+)\s+kB", status, re.M)
                    if match:
                        self.runner.peak_kib = max(self.runner.peak_kib or 0, int(match.group(1)))
                except OSError:
                    pass
                self.runner.progress(self.runner.current, self.runner.total, self.runner.label)
                next_progress = now + 1
            time.sleep(0.1)
        result = json.loads(response.read_text(encoding="utf-8"))
        if not result.get("ok"):
            raise RuntimeError("ZipVoice synthesis failed: " + result.get("error", "unknown error"))
        return result

    def close(self):
        try:
            if self.process.stdin:
                self.process.stdin.close()
            self.runner._stop(self.process)
        finally:
            self.log.close()


def _breeze(runner, binary, model, role, text, direction, _index, output, anchor=None):
    _, profile = _identity(role)
    command = [binary, model, "--cpu", "--text", text, "--instruction", _instruction(profile, direction),
               "--seed", str(profile["seed"]), "--cfg-scale", "1.6", "--max-new",
               str(min(1536, max(256, len(text) * 10 + 120))), "--output", output]
    if anchor:
        command.extend(["--ref-audio", anchor[0], "--ref-text", anchor[1]])
    runner.run(command)


def qwen_files(root=None):
    """Resolve the installed CPU clone runtime, with explicit deployment overrides."""
    folder = Path(root) / "studio/qwen-cpu" if root is not None else _root() / "studio/qwen-cpu"
    files = {"binary": Path(os.environ.get("AIREAD_QWEN_BINARY", str(folder / "build/qwen-tts"))),
             "model": Path(os.environ.get("AIREAD_QWEN_MODEL", str(folder / "models/qwen-talker-1.7b-base-Q4_K_M.gguf"))),
             "codec": Path(os.environ.get("AIREAD_QWEN_CODEC", str(folder / "models/qwen-tokenizer-12hz-Q8_0.gguf")))}
    missing = [str(path) for path in files.values() if not path.is_file()]
    if missing:
        raise RuntimeError("Qwen3 CPU runtime is not installed: " + ", ".join(missing))
    return files


def _qwen_voice(role, anchor):
    """Use Qwen only for an installed design marker bound to this exact reference."""
    if anchor is None:
        return False
    identity, _ = _identity(role)
    marker = _cache_dir() / identity / "qwen3.json"
    try:
        if marker.stat().st_size > 8192:
            return False
        record = json.loads(marker.read_text(encoding="utf-8"))
        return (isinstance(record, dict) and record.get("version") == 1 and
                record.get("sha256") == hashlib.sha256(anchor[0].read_bytes()).hexdigest())
    except (OSError, ValueError, TypeError):
        return False


def qwen_cast_role(role, data_dir=None):
    """Recognize an explicitly installed character by stable ID and exact name."""
    folder = Path(data_dir) if data_dir is not None else _cache_dir().parent
    registration = folder / "qwen-cast.json"
    try:
        if registration.stat().st_size > 256 * 1024:
            raise ValueError("Qwen3 cast registration is too large")
        record = json.loads(registration.read_text(encoding="utf-8"))
        if not isinstance(record, dict) or record.get("version") != 1 or not isinstance(record.get("roles"), dict):
            raise ValueError("Invalid Qwen3 cast registration")
        character = record["roles"].get(role.get("id"))
        if not isinstance(character, dict) or character.get("name") != role.get("name"):
            return None
        sample = _text(character.get("sample"), 1000, "Qwen3 character sample")
        if not _has_speech(sample):
            raise ValueError("Qwen3 character sample contains no speech")
        return {"name": character["name"], "sample": sample}
    except FileNotFoundError:
        return None
    except (OSError, ValueError, TypeError) as exc:
        raise RuntimeError("Qwen3 角色登记信息无效，请核对角色登记文件") from exc


def _qwen_resident_info():
    """Return only metadata belonging to this project's live model server."""
    metadata = _cache_dir().parent / "qwen-resident.json"
    try:
        if metadata.stat().st_size > 256 * 1024:
            raise ValueError("Resident metadata is too large")
        record = json.loads(metadata.read_text(encoding="utf-8"))
        if not isinstance(record, dict) or record.get("version") != 1:
            raise ValueError("Invalid resident metadata version")
        pid, port = record.get("pid"), record.get("port")
        if type(pid) is not int or pid <= 1 or type(port) is not int or not 1 <= port <= 65535:
            raise ValueError("Invalid resident process or port")
    except FileNotFoundError:
        return None
    except (OSError, ValueError, TypeError) as exc:
        raise RuntimeError("Qwen3 常驻服务信息无效，请刷新服务信息后再生成") from exc
    expected = _root() / "studio/qwen-cpu/build/tts-server"
    try:
        if Path(os.readlink("/proc/%s/exe" % pid)).resolve() != expected.resolve():
            return None
    except OSError:
        return None
    return record


def _qwen_resident(runner, role, text, output, anchor):
    """Reuse a verified local server; a live server's errors never start a second model."""
    record = _qwen_resident_info()
    if record is None:
        return False
    port = record["port"]
    reference_hash = hashlib.sha256(anchor[0].read_bytes()).hexdigest()
    voices = record.get("voices")
    voice = voices.get(reference_hash) if isinstance(voices, dict) else None
    if (not isinstance(voice, dict) or voice.get("text") != anchor[1] or
            not isinstance(voice.get("name"), str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}", voice["name"])):
        raise RuntimeError("Qwen3 常驻服务尚未注册此角色声线，请等待当前章节完成或更新角色注册")
    deadline = min(runner.deadline, time.monotonic() + runner.timeout)
    if runner.cue_deadline is not None:
        deadline = min(deadline, runner.cue_deadline)
    timeout = deadline - time.monotonic()
    if timeout <= 0:
        raise TimeoutError("Qwen3 单句生成已超时")
    request = {"model": "airead-qwen3-base", "input": text, "voice": voice["name"],
               "language": "Chinese", "response_format": "wav",
               "seed": int(_number(role.get("seed"), 42, 0, 2147483647)),
               "max_new_tokens": min(2048, max(128, len(text) * 8 + 80))}
    pending = Path(output).with_name(Path(output).name + ".resident-" + uuid.uuid4().hex + ".part")
    # A small subprocess gives network requests the same enforced deadline and
    # process cancellation as native generation, including time spent queued.
    worker = """import json, pathlib, sys, urllib.request
v = json.loads(sys.stdin.buffer.read().decode('utf-8'))
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
request = urllib.request.Request('http://127.0.0.1:%d/v1/audio/speech' % v['port'],
    data=json.dumps(v['body'], ensure_ascii=False).encode('utf-8'),
    headers={'Content-Type': 'application/json'})
with opener.open(request, timeout=v['timeout']) as response:
    if response.status != 200:
        raise RuntimeError('Qwen3 resident response was not successful')
    total = 0
    with pathlib.Path(v['output']).open('wb') as dest:
        while True:
            data = response.read(65536)
            if not data:
                break
            total += len(data)
            if total > 18 * 1024 * 1024:
                raise RuntimeError('Qwen3 resident audio is too large')
            dest.write(data)
"""
    try:
        runner.run([sys.executable, "-c", worker], timeout=timeout,
                   input_text=json.dumps({"port": port, "body": request, "timeout": timeout,
                                          "output": str(pending)}, ensure_ascii=False))
        if time.monotonic() >= deadline:
            raise TimeoutError("Qwen3 单句生成已超时")
        _wave_stats(pending)
        os.replace(pending, output)
    finally:
        pending.unlink(missing_ok=True)
    return True


def _qwen(runner, files, role, text, output, anchor, temp, index):
    if anchor is None:
        raise ValueError("Qwen3 requires the role's exact reference recording")
    if _qwen_resident(runner, role, text, output, anchor):
        return
    reference_text = Path(temp) / ("qwen-ref-%s.txt" % index)
    reference_text.write_text(anchor[1], encoding="utf-8")
    command = [files["binary"], "--device", "CPU", "--lang", "Chinese",
               "--model", files["model"], "--codec", files["codec"],
               "--ref-wav", anchor[0], "--ref-text", reference_text,
               "--seed", str(int(_number(role.get("seed"), 42, 0, 2147483647))),
               "--max-new", str(min(2048, max(128, len(text) * 8 + 80))), "-o", output]
    runner.run(command, input_text=text + "\n")


def _qwen_sample(runner, ffmpeg, role, anchor, temp, index, force=False):
    """Publish the audition under the profile that produced its reference audio."""
    identity, _ = _identity(role)
    folder = _cache_dir() / identity
    sample = folder / "sample.mp3"
    if sample.is_file() and not force:
        return
    prefix = "qwen-sample-%s" % index
    processed, encoded = Path(temp) / (prefix + ".wav"), Path(temp) / (prefix + ".mp3")
    pre = "aformat=channel_layouts=mono,aresample=24000,apad=whole_dur=0.5"
    measured = _measure(runner, ffmpeg, ["-i", anchor[0]], Path(temp), prefix, pre)
    _level_cue(runner, ffmpeg, anchor[0], processed, Path(temp), index, pre, measured, 0)
    runner.run([ffmpeg, "-nostdin", "-v", "error", "-y", "-i", processed,
                "-ac", "1", "-ar", str(SAMPLE_RATE), "-c:a", "libmp3lame", "-b:a", "96k", encoded], 120)
    if encoded.stat().st_size < 1024:
        raise ValueError("Qwen3 audition audio is incomplete")
    pending = folder / (uuid.uuid4().hex + ".sample.tmp")
    try:
        shutil.copyfile(encoded, pending)
        os.replace(pending, sample)
    finally:
        pending.unlink(missing_ok=True)


def _designed_qwen_anchor(runner, ffmpeg, files, role, character, temp, index):
    if _qwen_resident_info() is not None:
        raise RuntimeError("Qwen3 正在录制章节，请等本章完成后再生成修改后的角色声线")
    model = Path(os.environ.get("AIREAD_QWEN_DESIGN_MODEL", str(_root() / "studio/qwen-cpu/models/qwen-talker-1.7b-voicedesign-Q4_K_M.gguf")))
    if not model.is_file():
        raise RuntimeError("Qwen3 声线设计模型尚未安装")
    _, profile = _identity(role)
    source = Path(temp) / ("qwen-designed-%s.wav" % index)
    command = [files["binary"], "--device", "CPU", "--lang", "Chinese",
               "--model", model, "--codec", files["codec"],
               "--instruct", _instruction(profile, "自然清楚地说完参考句"),
               "--seed", str(profile["seed"]),
               "--max-new", str(min(2048, max(128, len(character["sample"]) * 8 + 80))), "-o", source]
    runner.run(command, input_text=character["sample"] + "\n")
    _wave_stats(source)
    identity = import_anchor(role, source, character["sample"])
    anchor = _load_anchor(role)
    if anchor is None:
        raise RuntimeError("Qwen3 角色参考音保存失败")
    _qwen_sample(runner, ffmpeg, role, anchor, temp, index, force=True)
    marker = _cache_dir() / identity / "qwen3.json"
    pending = marker.with_name(uuid.uuid4().hex + ".qwen3.tmp")
    try:
        pending.write_text(json.dumps({"version": 1, "sha256": hashlib.sha256(anchor[0].read_bytes()).hexdigest()}), encoding="utf-8")
        os.replace(pending, marker)
    finally:
        pending.unlink(missing_ok=True)
    return anchor


def _designed_anchor(runner, ffmpeg, binary, model, role, temp, index):
    """Fallback is the actual role's designed Q8 voice, never a generic reference."""
    transcript = "夜色渐深，远处的灯火依旧明亮。故事中的每一个人，都有属于自己的选择。"
    source, clean = temp / ("anchor-%s-raw.wav" % index), temp / ("anchor-%s.wav" % index)
    _breeze(runner, binary, model, role, transcript, "自然清晰，保持人物本来的声音", 0, source)
    runner.run([ffmpeg, "-nostdin", "-v", "error", "-y", "-i", source,
                "-ac", "1", "-ar", str(SAMPLE_RATE), "-c:a", "pcm_s16le", clean], 60)
    _wave_stats(clean)
    try:
        import_anchor(role, clean, transcript)
        return _load_anchor(role) or (clean, transcript)
    except OSError:
        return clean, transcript


def render(state, kind, line_id, job_dir, progress):
    """Publish only validated complete audio; cache identities never change in-place.

    Each cue is normalized to -18 LUFS before the user's dB adjustment. ZipVoice
    uses reference identity plus bounded tempo/pause effects for directions. Whole
    chapter output retains relative manual gains and is true-peak checked after MP3.
    """
    started = time.monotonic()
    if kind not in ("line", "chapter") or not isinstance(state, dict):
        raise ValueError("Expected a line or chapter render")
    roles, lines = state.get("roles"), state.get("lines")
    if not isinstance(roles, list) or not isinstance(lines, list):
        raise ValueError("Invalid roles/lines")
    by_id = {}
    for role in roles:
        if not isinstance(role, dict) or not isinstance(role.get("id"), str) or role["id"] in by_id:
            raise ValueError("Role IDs must be unique strings")
        _identity(role)
        by_id[role["id"]] = role
    if len({str(line.get("id")) for line in lines if isinstance(line, dict)}) != len(lines):
        raise ValueError("Line IDs must be unique")
    if kind == "line":
        lines = [line for line in lines if isinstance(line, dict) and str(line.get("id")) == str(line_id)]
        if len(lines) != 1:
            raise ValueError("The selected line does not exist")
    if len(lines) > MAX_LINES:
        raise ValueError("Too many lines in a single chapter render")
    root = _root()
    model_choice = str(state.get("model", "q4")).lower()
    models = {"q4": "breeze-tts-2-q4_k.gguf", "q4_k": "breeze-tts-2-q4_k.gguf",
              "q8": "breeze-tts-2-q8_0.gguf", "q8_0": "breeze-tts-2-q8_0.gguf"}
    if model_choice not in (*models, "zipvoice", "qwen3"):
        raise ValueError("Unsupported model (choose q4, q8, zipvoice or qwen3)")
    binary = root / "runtime/build/breeze-cli"
    model_dir = Path(os.environ.get("AIREAD_ZIP_MODEL", str(root / "studio/zipvoice/model")))
    clone_mode = model_choice in ("zipvoice", "qwen3")
    native = qwen_files(root) if model_choice == "qwen3" else None
    if model_choice == "qwen3":
        weights = {"qwen3": _model_stamp(native.values())}
    elif model_choice == "zipvoice":
        try:
            from .zipvoice_cpu import model_files
        except ImportError:
            from zipvoice_cpu import model_files
        files = model_files(model_dir)
        weights = {"zipvoice": _model_stamp([Path(value) for value in files.values()])}
    else:
        model = root / "models" / models[model_choice]
        if not binary.is_file() or not model.is_file():
            raise RuntimeError("Breeze runtime or selected model is not installed")
        weights = _model_stamp([model, binary])
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("ffmpeg is required")
    cues, text_size = [], 0
    for line in lines:
        if not isinstance(line, dict) or line.get("role") not in by_id:
            raise ValueError("Every line must reference an existing role")
        text = _text(line.get("text"), 2400, "line text")
        direction = _text(line.get("direction", ""), 300, "direction")
        text_size += len(text)
        if text_size > MAX_TEXT:
            raise ValueError("Chapter text exceeds the render limit")
        # ZipVoice receives full sentences/paragraphs. Only long inputs split;
        # adjacent short sentences stay together to avoid tiny synthesis units.
        parts = _chunks(_spoken_text(text), 360 if clone_mode else CHUNK_CHARS)
        for part_index, part in enumerate(parts):
            cues.append((line["id"], by_id[line["role"]], part, direction, part_index == len(parts) - 1))
    if not cues:
        raise ValueError("There is no text to render")
    job_dir = Path(job_dir)
    job_dir.mkdir(parents=True, exist_ok=True)
    cue_dir = job_dir / "cues"
    cue_dir.mkdir(exist_ok=True)
    cache = _cache_dir().parent / "cue-cache"
    cache.mkdir(parents=True, exist_ok=True)
    runner = _Runner(progress, len(cues) + 1)
    anchors, qc, cache_hits = {}, [], 0
    session = None
    with tempfile.TemporaryDirectory(prefix="render-", dir=str(job_dir)) as temp_name:
        temp, final_duration = Path(temp_name), 0.0
        try:
            # Resolve all references before loading ZipVoice, so a missing voice's
            # Q8 bootstrap cannot overlap the resident ONNX model in memory.
            for _, role, text, _, _ in cues:
                identity, _ = _identity(role)
                if identity in anchors or not _has_speech(text):
                    continue
                runner.cue_deadline = time.monotonic() + runner.timeout
                anchors[identity] = _load_anchor(role)
                if model_choice == "qwen3":
                    if not _qwen_voice(role, anchors[identity]):
                        character = qwen_cast_role(role) or {
                            "sample": "我听见了。你慢慢说，我在这里听着。"}
                        runner.report(0, "正在制作 %s 的 Qwen3 声线" % role.get("name", "角色"))
                        anchors[identity] = _designed_qwen_anchor(runner, ffmpeg, native, role, character, temp, len(anchors))
                    if not _qwen_voice(role, anchors[identity]):
                        raise RuntimeError("Qwen3 角色参考音未绑定到当前人物设定")
                    _qwen_sample(runner, ffmpeg, role, anchors[identity], temp, len(anchors))
                elif clone_mode and anchors[identity] is None:
                    runner.report(0, "正在制作 %s 的 Q8 设计音色" % role.get("name", "角色"))
                    q8 = root / "models" / models["q8"]
                    if not binary.is_file() or not q8.is_file():
                        raise RuntimeError("This role has no reference; Breeze Q8 is required to design its anchor")
                    anchors[identity] = _designed_anchor(runner, ffmpeg, binary, q8, role, temp, len(anchors))
            pcm = temp / "mix.pcm"
            with pcm.open("wb") as mix:
                for index, (line, role, text, direction, last_part) in enumerate(cues):
                    runner.cue_deadline = time.monotonic() + runner.timeout
                    runner.report(index, "正在合成 %s · %s/%s" % (role.get("name", "角色"), index + 1, len(cues)))
                    identity, _ = _identity(role)
                    tempo, pause_scale = _prosody(direction) if clone_mode else (1.0, 1.0)
                    pause = (_number(role.get("pause"), 280, 0, 2500) / 1000 * pause_scale) if last_part else 0.09
                    start = mix.tell() / (SAMPLE_RATE * 2.0)
                    record = {"lineId": str(line), "roleId": role["id"], "text": text, "direction": direction,
                              "start": round(start, 3), "pauseOnly": not _has_speech(text)}
                    if not _has_speech(text):
                        pause = max(pause, 0.45 if any(mark in text for mark in "。！？…!?；;") else 0.2)
                    else:
                        anchor = anchors[identity]
                        cue_model = model_choice
                        cue_weights = weights[cue_model] if clone_mode else weights
                        if clone_mode:
                            anchor, reference_style = _expressive_reference(identity, direction, anchor)
                            if reference_style:
                                record["referenceStyle"] = reference_style
                        record["renderer"] = cue_model
                        take = _cache_dir().parent / "reviewed-takes" / (reviewed_key(role, text, direction, cue_model) + ".wav")
                        reviewed = take.is_file()
                        key = _cue_key(role, text, direction, cue_weights, anchor, cue_model)
                        if reviewed:
                            checksum = hashlib.sha256(take.read_bytes()).hexdigest()
                            key = hashlib.sha256((key + checksum).encode("ascii")).hexdigest()
                            record["reviewedTake"] = True
                        cached, metadata = cache / (key + ".wav"), cache / (key + ".json")
                        source = cache / (key + ".source.wav")
                        processed = temp / ("%04d-mix.wav" % index)
                        cached_info = None
                        try:
                            cached_info = json.loads(metadata.read_text(encoding="utf-8"))
                            if cached_info["sha256"] != hashlib.sha256(cached.read_bytes()).hexdigest():
                                raise ValueError("Cue checksum mismatch")
                            if not cached_info["manualGainDb"] and abs(cached_info["integratedLufs"] - TARGET_LUFS) > .55:
                                raise ValueError("Cached cue needs a new level pass")
                            _wave_stats(cached)
                            shutil.copyfile(cached, processed)
                            cache_hits += 1
                        except (OSError, ValueError, KeyError, TypeError):
                            cached_info = None
                        if cached_info is None:
                            raw = temp / ("%04d-raw.wav" % index)
                            if reviewed:
                                shutil.copyfile(take, raw)
                            elif source.is_file():
                                shutil.copyfile(source, raw)
                            elif cue_model == "qwen3":
                                if session is not None:
                                    session.close()
                                    session = None
                                _qwen(runner, native, role, text, raw, anchor, temp, index)
                            elif cue_model == "zipvoice":
                                if session is None:
                                    session = _ZipSession(runner, model_dir, temp)
                                session.generate(text, anchor, raw, index)
                            else:
                                _breeze(runner, binary, model, role, text, direction, 0, raw, anchor)
                            duration = _wave_stats(raw)
                            if duration > min(180, len(text) * 1.8 + 8):
                                raise ValueError("Generated speech is unexpectedly long")
                            if anchor is None:
                                # Direct Breeze keeps its historical first-cue
                                # anchor behavior and immutable voice-bank format.
                                anchors[identity] = (raw, text)
                                try:
                                    import_anchor(role, raw, text)
                                    anchors[identity] = _load_anchor(role) or anchors[identity]
                                except OSError:
                                    pass
                            speed = _number(role.get("speed"), 1, 0.65, 1.6) * tempo
                            gain = _number(role.get("gain"), 0, -18, 12)
                            mix_source = raw
                            if cue_model == "qwen3":
                                trimmed = temp / ("%04d-qwen-edges.wav" % index)
                                mix_source = _qwen_trim_edges(raw, trimmed)
                                if mix_source != raw:
                                    _wave_stats(mix_source)
                            pre = "aformat=channel_layouts=mono,aresample=24000,atempo=%.5f,afade=t=in:d=0.006,areverse,afade=t=in:d=0.006,areverse" % speed
                            # Pad only inputs below the EBU 400 ms integration
                            # window. This avoids undefined loudness on short words.
                            pre += ",apad=whole_dur=0.5"
                            measured = _measure(runner, ffmpeg, ["-i", mix_source], temp, "cue-%s" % index, pre)
                            actual = _level_cue(runner, ffmpeg, mix_source, processed, temp, index, pre, measured, gain)
                            # This is measured after the user's gain and limiter.
                            # A positive gain may hit the peak ceiling; report the
                            # actual result instead of claiming the requested dB.
                            cached_info = {"key": key, "inputLufs": measured["input_i"], "targetLufs": TARGET_LUFS,
                                           "manualGainDb": gain, "tempo": round(speed, 5),
                                           "integratedLufs": actual["input_i"], "truePeakDbtp": actual["input_tp"],
                                           "sha256": hashlib.sha256(processed.read_bytes()).hexdigest()}
                            pending = cache / (key + "." + uuid.uuid4().hex + ".tmp")
                            try:
                                shutil.copyfile(processed, pending)
                                os.replace(pending, cached)
                                pending.write_text(json.dumps(cached_info), encoding="utf-8")
                                os.replace(pending, metadata)
                            except OSError:
                                pass
                            finally:
                                pending.unlink(missing_ok=True)
                        replay = cue_dir / ("%04d.wav" % index)
                        shutil.copyfile(processed, replay)
                        with wave.open(str(processed), "rb") as audio:
                            while True:
                                data = audio.readframes(16384)
                                if not data:
                                    break
                                mix.write(data)
                        record.update(cached_info)
                        record["audio"] = "cues/" + replay.name
                        record["speechDuration"] = round(mix.tell() / (SAMPLE_RATE * 2.0) - start, 3)
                    if index == len(cues) - 1:
                        pause = min(pause, 0.25)
                    mix.write(b"\x00\x00" * int(SAMPLE_RATE * pause))
                    final_duration = mix.tell() / (SAMPLE_RATE * 2.0)
                    record["end"] = round(final_duration, 3)
                    qc.append(record)
                    if final_duration > MAX_DURATION:
                        raise ValueError("Rendered audio exceeds 120 minutes")
        finally:
            if session is not None:
                session.close()
        runner.cue_deadline = None
        runner.report(len(cues), "正在混音并检查成品")
        peaks = _pcm_peaks(pcm)
        input_args = ["-f", "s16le", "-ar", str(SAMPLE_RATE), "-ac", "1", "-i", pcm]
        has_speech = any(not record["pauseOnly"] for record in qc)
        measurement = _measure(runner, ffmpeg, input_args, temp, "chapter", timeout=600) if has_speech else None
        manual_gain = any(_number(role.get("gain"), 0, -18, 12) != 0 for _, role, text, _, _ in cues if _has_speech(text))
        # A common gain preserves inter-role differences. When users chose dB
        # offsets keep their absolute offsets; otherwise align the complete mix.
        final_filters = ""
        if measurement is not None and not manual_gain:
            final_filters = "aformat=sample_fmts=fltp,volume=%.4fdB," % (TARGET_LUFS - measurement["input_i"])
        final_filters += _peak_limiter("0.79433")
        encoded = temp / "audio.mp3"
        def encode(filters):
            runner.run([ffmpeg, "-nostdin", "-v", "error", "-y", "-threads", str(runner.threads),
                        "-filter_threads", str(runner.threads), *input_args, "-af", filters,
                        "-ac", "1", "-ar", str(SAMPLE_RATE), "-c:a", "libmp3lame", "-b:a", "128k", encoded], 600)
        encode(final_filters)
        # Full decode plus actual MP3 true-peak measurement catches codec overshoot.
        output_measurement = _measure(runner, ffmpeg, ["-i", encoded], temp, "encoded", timeout=600) if has_speech else {"input_i": None, "input_tp": None}
        first_output_measurement = output_measurement
        if has_speech and not manual_gain:
            # Account for encoder/gating differences using the decoded artifact.
            # Never raise the measured peak above the ceiling to chase LUFS.
            correction = min(TARGET_LUFS - output_measurement["input_i"],
                             TRUE_PEAK_DBTP - 0.15 - output_measurement["input_tp"])
            if abs(correction) > 0.15:
                final_filters += ",volume=%.4fdB" % correction
                encode(final_filters)
                output_measurement = _measure(runner, ffmpeg, ["-i", encoded], temp, "encoded-aligned", timeout=600)
        if has_speech and output_measurement["input_tp"] > TRUE_PEAK_DBTP:
            reduction = TRUE_PEAK_DBTP - output_measurement["input_tp"] - 0.15
            encode(final_filters + ",volume=%.4fdB" % reduction)
            output_measurement = _measure(runner, ffmpeg, ["-i", encoded], temp, "encoded-rechecked", timeout=600)
        if has_speech and not manual_gain and (
                abs(output_measurement["input_i"] - TARGET_LUFS) > 0.5 or
                output_measurement["input_tp"] > TRUE_PEAK_DBTP):
            # Post-limiter attenuation can meet the MP3 peak ceiling at the
            # expense of loudness. Retry the original PCM with independent
            # pre-limiter gain and ceiling, leaving every cue file intact.
            master_gain = TARGET_LUFS - measurement["input_i"]
            master_gain += max(-6, min(6, TARGET_LUFS - first_output_measurement["input_i"]))
            peak_target = TRUE_PEAK_DBTP - 0.2
            ceiling_db = -2.0 - max(0, first_output_measurement["input_tp"] - peak_target)
            for attempt in range(3):
                filters = "aformat=sample_fmts=fltp,volume=%.4fdB," % master_gain
                filters += _peak_limiter("%.8f" % (10 ** (ceiling_db / 20)))
                encode(filters)
                output_measurement = _measure(runner, ffmpeg, ["-i", encoded], temp,
                                              "encoded-relimited-%d" % attempt, timeout=600)
                delta = TARGET_LUFS - output_measurement["input_i"]
                if abs(delta) <= 0.5 and output_measurement["input_tp"] <= TRUE_PEAK_DBTP:
                    break
                master_gain += max(-6, min(6, delta))
                ceiling_db += min(0, peak_target - output_measurement["input_tp"])
        if (has_speech and output_measurement["input_tp"] > TRUE_PEAK_DBTP + 0.05) or encoded.stat().st_size < 1024:
            raise ValueError("Final MP3 failed true-peak/size validation")
        if has_speech and not manual_gain and abs(output_measurement["input_i"] - TARGET_LUFS) > 0.5:
            raise ValueError("Final MP3 failed loudness consistency validation")
        metrics = {"integratedLufs": output_measurement["input_i"], "truePeakDbtp": output_measurement["input_tp"],
                   "loudnessTargetLufs": TARGET_LUFS, "manualGainPreserved": manual_gain,
                   "cueCount": len(cues), "cacheHits": cache_hits, "model": model_choice}
        if not has_speech:
            runner.run([ffmpeg, "-nostdin", "-v", "error", "-i", encoded, "-f", "null", "-"], 120)
        (job_dir / "qc.json").write_text(json.dumps({"measurements": metrics, "cues": qc}, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(str(encoded), str(job_dir / "audio.mp3"))
        runner.report(len(cues) + 1, "音频已完成")
    result = {"duration": round(final_duration, 3), "elapsed": round(time.monotonic() - started, 3), "peaks": peaks, **metrics}
    if runner.peak_kib is not None:
        result["peakMemoryMiB"] = round(runner.peak_kib / 1024.0, 2)
        result["memoryMeasurement"] = "sampled-process-VmHWM"
    return result
