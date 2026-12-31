"""Offline audio.cpp v0.9.5 clone adapter; never install or redesign voices.

Only verified optional assets may run. One child owns the GPU, UTF-8 JSON carries
all script/reference text, references are read-only, and publication is atomic.
Tempo/pitch are applied once by engine.py, never by the native CLI.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import threading
import time
import wave

try:
    from . import acting, device_policy
    from .child_lifetime import own_child
except ImportError:
    import acting, device_policy
    from child_lifetime import own_child


MODELS = ("indextts2", "indextts25", "cosyvoice3", "voxcpm1")
RUNTIME_VERSION = "v0.9.5"
SYNTHESIS_LOCK = threading.RLock()
PHASE_INSTRUCTION = {"plain": "自然清楚，保持原声", "watch": "冷静观察，克制而专注",
                     "action": "动作有力，紧张而清晰", "urgent": "急切紧迫，咬字清楚",
                     "turn": "表现突然的转折和惊讶", "release": "紧张结束，逐渐舒缓"}


def emotion_vector(direction, phase):
    """Conservative Index weights: happy/angry/sad/fear/disgust/low/surprise/natural.

    The order is pinned in v0.9.5 qwen_emotion.cpp::convert_emotion_json.
    Explicit vectors avoid loading the separate Qwen emotion-text classifier.
    Sum <= .8 leaves room for the reference's own emotion/timbre conditioning.
    """
    weights = {"plain": [0, 0, 0, 0, 0, 0, 0, .45],
               "watch": [0, 0, 0, 0, 0, 0, 0, .55],
               "action": [0, .12, 0, 0, 0, 0, .08, .4],
               "urgent": [0, 0, 0, .22, 0, 0, .12, .32],
               "turn": [0, 0, 0, 0, 0, 0, .35, .25],
               "release": [.12, 0, 0, 0, 0, 0, 0, .5]}.get(phase, [0, 0, 0, 0, 0, 0, 0, .45])[:]
    cues = ((0, r"高兴|欢快|喜悦|开心|欣喜|笑意"), (1, r"愤怒|怒吼|愤慨|恼怒"),
            (2, r"悲伤|伤心|哽咽|哭泣|痛哭"), (3, r"恐惧|害怕|惊恐|胆怯"),
            (4, r"厌恶|反感|嫌恶"), (5, r"低落|失落|消沉|沮丧"),
            (6, r"惊讶|震惊|吃惊|诧异"))
    for index, pattern in cues:
        if re.search(pattern, direction):
            weights[index] = max(weights[index], .4)
    total = sum(weights)
    if total > .8:
        weights = [value * .8 / total for value in weights]
    return ",".join("%.4f" % value for value in weights)


def observed_device(detail, backend):
    """Use model placement, never the mere presence of a CUDA log message."""
    if backend == "cpu":
        return "CPU"
    if re.search(r"\b(?:weights\.)?buffer_name\s+CUDA0?\b|\bCUDA0\s+(?:model\s+)?buffer (?:size|memory)\b",
                 detail, re.I):
        return "CUDA0"
    if re.search(r"\b(?:weights\.)?buffer_name\s+CPU\b|\bCPU\s+(?:model\s+)?buffer size\b", detail, re.I):
        return "CPU"
    return None


class NativeCloneTTS:
    def __init__(self, model_root, device="auto"):
        self.model_root = Path(model_root).resolve()
        self.device = device
        self.last_device = None
        self.placement = device_policy.AutoPlacement()

    def paths(self, model):
        if model not in MODELS:
            raise ValueError("Unsupported native clone model")
        from desktop.optional_models import runtime_paths
        paths = runtime_paths(self.model_root, model)
        if paths is None:
            raise RuntimeError("所选模型或 audio.cpp 运行时尚未安装并完成校验，请到模型管理准备")
        return paths

    def ensure_ready(self, model):
        if self.device not in ("auto", "cpu", "cuda"):
            raise ValueError("计算设备仅支持 auto、cpu 或 cuda")
        self.paths(model)

    def fingerprint(self, model):
        exe, weights = self.paths(model)
        return {"adapter": 1, "runtime": RUNTIME_VERSION, "device": self.device,
                "files": [{"name": str(p), "size": p.stat().st_size,
                           "mtime_ns": p.stat().st_mtime_ns} for p in (exe, weights)],
                "binary_sha256": hashlib.sha256(exe.read_bytes()).hexdigest()}

    def synthesize(self, text, output, *, role, model, reference, reference_text,
                   direction="", performance=None, work_dir=None):
        self.ensure_ready(model)
        if not isinstance(text, str) or not text.strip() or len(text) > 120 or "\x00" in text:
            raise ValueError("原生合成每段需要 1–120 字有效文本")
        if not isinstance(reference_text, str) or not reference_text.strip() or "\x00" in reference_text:
            raise ValueError("声音克隆需要参考音频的准确文本")
        if not isinstance(direction, str) or "\x00" in direction:
            raise ValueError("无效的演绎指示")
        reference = Path(reference).resolve()
        if not reference.is_file():
            raise RuntimeError("已确认的人物参考音不存在，请重新导入原声线")
        exe, weights = self.paths(model)
        output = Path(output).resolve()
        output.parent.mkdir(parents=True, exist_ok=True)
        parent = Path(work_dir).resolve() if work_dir else output.parent
        parent.mkdir(parents=True, exist_ok=True)
        family = model if model in ("cosyvoice3", "voxcpm1") else "index_tts2"
        phase = (performance or {}).get("phase", "plain")
        feeling = acting.instruction(performance)
        scene = PHASE_INSTRUCTION.get(phase, PHASE_INSTRUCTION["plain"])
        instruction = "；".join(filter(None, (feeling, direction.strip(), scene if not feeling or phase != "plain" else "")))
        # The pinned CLI reads request-sequence JSON as UTF-8. This avoids the
        # Windows argv code page for Chinese script, directions and transcripts.
        request = {"id": "cue", "text": text, "voice_ref": str(reference),
                   "seed": max(0, min(2147483647, int(role.get("seed", 42)))),
                   "options": {"max_tokens": 1500, "text_chunk_size": 120,
                               "text_chunk_mode": "tag_aware"}}
        task = "clon"
        if model == "cosyvoice3":
            request["reference_text"] = reference_text
            request["options"].update(template_name="instruct", instruct=instruction)
            task = "tts"
        elif model == "voxcpm1":
            request["reference_text"] = reference_text
            request["options"].update(language="zh", num_inference_steps=10,
                                      guidance_scale=2.0, retry_badcase=False)
            task = "tts"
        else:
            # Index's documented clone interface consumes the WAV only; its
            # exact transcript remains in the engine's frozen reference/cache
            # identity, never sent as an unsupported request option.
            vector, alpha = acting.vector(performance) or (emotion_vector(direction, phase), .6)
            request["options"].update(emotion_vector=vector,
                                      emotion_alpha=alpha, use_emotion_text=False,
                                      use_random_emotion=False, num_beams=1, text_chunk_tokens=120)
            if model == "indextts25":
                request["options"]["language"] = "zh" if re.search(r"[\u3400-\u9fff]", text) else "auto"
        with SYNTHESIS_LOCK:
            return self.placement.run(model, self.device, lambda selection: self._attempt(
                model, task, family, request, exe, weights, parent, output, selection))

    def _attempt(self, model, task, family, request, exe, weights, parent, output, selection):
        backend = "best" if selection == "auto" else selection
        with tempfile.TemporaryDirectory(prefix="native-clone-", dir=parent) as name:
            folder = Path(name)
            sequence = folder / "request.json"
            sequence.write_text(json.dumps([request], ensure_ascii=False), encoding="utf-8")
            command = [str(exe), "--task", task, "--family", family, "--model", str(weights),
                       "--backend", backend, "--device", "0", "--mode", "offline",
                       "--threads", str(min(8, max(1, os.cpu_count() or 1))),
                       "--request-sequence", str(sequence), "--out-dir", str(folder),
                       "--out-format", "pcm16", "--log", "--session-option", family + ".mem_saver=true"]
            if model == "voxcpm1":
                # These are host tensor-metadata arenas, independent of the
                # model's actual weight buffers and the audio frame capacity.
                for option in ("weight_context_mb", "audiovae_weight_context_mb"):
                    command.extend(("--session-option", "voxcpm1." + option + "=64"))
            self.last_device = None
            self._run(command, exe.parent, folder / "native.log")
            detail = (folder / "native.log").read_text(encoding="utf-8", errors="replace")
            # Device status is evidence from inference allocations, not merely
            # the requested selector or the presence of an installed GPU.
            self.last_device = observed_device(detail, backend)
            if backend == "cuda" and self.last_device == "CPU":
                raise RuntimeError("已要求 CUDA，但运行时只报告 CPU 权重。请检查 NVIDIA 驱动或手动改用 CPU。")
            raw = folder / "cue.wav"
            self._validate_wave(raw)
            # Index is 22.05 kHz and Cosy is 24 kHz. The engine consumes only
            # 24 kHz mono PCM16; convert generated output, never the reference.
            try:
                from .engine import ffmpeg_binary
            except ImportError:
                from engine import ffmpeg_binary
            handle, pending_name = tempfile.mkstemp(prefix=".native-", suffix=".wav", dir=output.parent)
            os.close(handle)
            pending = Path(pending_name)
            try:
                self._run([str(ffmpeg_binary()), "-nostdin", "-v", "error", "-y", "-i", str(raw),
                           "-ac", "1", "-ar", "24000", "-c:a", "pcm_s16le", str(pending)],
                          exe.parent, folder / "convert.log", timeout=120)
                self._validate_wave(pending, normalized=True)
                os.replace(pending, output)
            finally:
                pending.unlink(missing_ok=True)
        return output

    @staticmethod
    def _validate_wave(path, normalized=False):
        try:
            with wave.open(str(path), "rb") as audio:
                if (audio.getnframes() <= 0 or audio.getsampwidth() != 2 or
                        audio.getnchannels() not in (1, 2) or not 8000 <= audio.getframerate() <= 96000 or
                        audio.getnframes() / audio.getframerate() > 180 or
                        normalized and (audio.getnchannels(), audio.getframerate()) != (1, 24000)):
                    raise ValueError("原生模型没有生成有效的有界 WAV")
        except (wave.Error, EOFError, OSError) as exc:
            raise RuntimeError("原生模型输出不存在或 WAV 已损坏") from exc

    def _run(self, command, cwd, log_path, timeout=1800):
        env = os.environ.copy()
        env["PATH"] = str(cwd) + os.pathsep + env.get("PATH", "")
        env["PYTHONUTF8"] = "1"
        # audio.cpp extracts reusable tokenizer files under its Windows temp root.
        # Keep those files with this book, including when the user moves its data.
        if os.name == "nt":
            data_dir = env.get("AIREAD_DATA")
            scratch = Path(data_dir) / "native-cache" if data_dir else Path(log_path).parent
            scratch.mkdir(parents=True, exist_ok=True)
            temp_root = str(scratch.resolve())
            env.update(TEMP=temp_root, TMP=temp_root, TMPDIR=temp_root)
        with Path(log_path).open("w+b") as log:
            try:
                process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                           cwd=cwd, env=env,
                                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            except OSError as exc:
                raise RuntimeError("原生运行时无法启动，请检查完整运行库、NVIDIA 驱动和 CUDA 12.4：" + str(exc)) from exc
            deadline = time.monotonic() + timeout
            with own_child(process):
                while process.poll() is None:
                    if time.monotonic() >= deadline:
                        raise RuntimeError("原生语音合成超时，请缩短文本后重试")
                    time.sleep(.1)
            if process.returncode:
                log.seek(max(0, log.seek(0, 2) - 4000))
                detail = log.read().decode("utf-8", errors="replace")
                message = ("原生语音合成失败（%s）。请检查所选计算设备及运行库；内存或显存不足时关闭其他程序或缩短台词。%s" %
                           (process.returncode, detail))
                if "--request-sequence" in command:
                    raise device_policy.inference_failure(message, detail)
                raise RuntimeError(message)
