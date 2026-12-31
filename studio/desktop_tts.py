"""Windows-only, offline Qwen3-TTS adapter.

Invariants: models are never downloaded here; only qwen3 is supported; a failed
or cancelled child never replaces the requested output; no shell is involved.
The native backend chooses CUDA when usable and otherwise chooses CPU.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time
import wave

try:
    from . import device_policy
    from .child_lifetime import own_child
except ImportError:
    import device_policy
    from child_lifetime import own_child


BASE = "qwen-talker-1.7b-base-Q4_K_M.gguf"
DESIGN = "qwen-talker-1.7b-voicedesign-Q4_K_M.gguf"
CODEC = "qwen-tokenizer-12hz-Q8_0.gguf"


class DesktopTTSCancelled(RuntimeError):
    pass


def _cancelled(cancel):
    return bool(cancel and (cancel.is_set() if hasattr(cancel, "is_set") else cancel()))


class DesktopTTS:
    def __init__(self, model_root, data_dir=None, runtime_dir=None, device="auto", cancel=None):
        self.model_root = Path(model_root).resolve()
        self.data_dir = Path(data_dir).resolve() if data_dir else None
        root = Path(runtime_dir or os.environ.get("AIREAD_RUNTIME") or
                    Path(__file__).resolve().parents[1] / "desktop/runtime/payload").resolve()
        self.runtime_dir = root if (root / "qwen-tts.exe").is_file() else root / "qwen"
        self.device = str(os.environ.get("AIREAD_DEVICE", "auto") if device == "auto" else device or "auto")
        if self.device.lower() not in ("auto", "cpu", "cuda", "cuda0"):
            raise ValueError("计算设备仅支持 auto、cpu 或 cuda")
        self.cancel = cancel
        self.last_device = None
        self.placement = device_policy.AutoPlacement()

    @property
    def binary(self):
        return self.runtime_dir / "qwen-tts.exe"

    def ensure_ready(self, model="qwen3"):
        if model != "qwen3":
            raise RuntimeError("Windows 客户端仅支持 Qwen3-TTS，请选择 qwen3")
        native = [self.binary, self.runtime_dir / "ggml.dll", self.runtime_dir / "ggml-base.dll",
                  self.runtime_dir / "ggml-cpu-x64.dll"]
        missing = [str(p) for p in native if not p.is_file() or p.stat().st_size == 0]
        for name in (BASE, DESIGN, CODEC):
            path = self.model_root / name
            if not path.is_file():
                missing.append(name)
            else:
                with path.open("rb") as source:
                    if source.read(4) != b"GGUF":
                        raise RuntimeError("模型文件不是有效 GGUF：" + name)
        if missing:
            raise RuntimeError("本机模型或运行时未安装完整：" + "、".join(missing))

    def status(self):
        try:
            self.ensure_ready()
        except (RuntimeError, OSError) as exc:
            return {"ready": False, "error": str(exc), "device": self.device}
        return {"ready": True, "device": self.device, "runtime": str(self.runtime_dir)}

    def fingerprint(self, model="qwen3"):
        self.ensure_ready(model)
        paths = [self.binary, *(self.model_root / name for name in (BASE, DESIGN, CODEC))]
        # The model manager verifies hashes at install time. Stat stamps avoid
        # re-reading 2.7 GB for every chapter, while invalidating replaced files.
        return {"adapter": 1, "device": self.device,
                "files": [{"name": p.name, "size": p.stat().st_size,
                           "mtime_ns": p.stat().st_mtime_ns} for p in paths],
                "binary_sha256": hashlib.sha256(self.binary.read_bytes()).hexdigest()}

    def synthesize(self, text, output_wav, role=None, model="qwen3", reference=None,
                   reference_text="", direction="", work_dir=None, cancel=None):
        self.ensure_ready(model)
        if not isinstance(text, str) or not text.strip() or "\x00" in text:
            raise ValueError("合成文本不能为空或包含空字符")
        cancel = cancel if cancel is not None else self.cancel
        if _cancelled(cancel):
            raise DesktopTTSCancelled("已取消本机语音合成")
        if isinstance(reference, (tuple, list)):
            reference, reference_text = reference
        if reference is not None:
            reference = Path(reference).resolve()
            if not reference.is_file():
                raise RuntimeError("角色参考音频不存在：" + str(reference))
            if not str(reference_text).strip():
                raise ValueError("声音克隆需要参考音频的准确文本")
        output = Path(output_wav).resolve()
        output.parent.mkdir(parents=True, exist_ok=True)
        parent = Path(work_dir).resolve() if work_dir else output.parent
        parent.mkdir(parents=True, exist_ok=True)
        return self.placement.run(model, self.device.lower(), lambda selection: self._attempt(
            text, output, role, reference, reference_text, direction, parent, cancel, selection))

    def _attempt(self, text, output, role, reference, reference_text, direction, parent, cancel, selection):
        if _cancelled(cancel):
            raise DesktopTTSCancelled("已取消本机语音合成")
        with tempfile.TemporaryDirectory(prefix="qwen-", dir=parent) as temp:
            folder = Path(temp)
            # Keep the pending output beside its final destination so replace
            # is atomic even when work_dir is on a different drive.
            handle, pending_name = tempfile.mkstemp(prefix=".qwen-", suffix=".wav", dir=output.parent)
            os.close(handle)
            pending = Path(pending_name)
            role = role or {}
            try:
                seed = max(0, min(2147483647, int(role.get("seed", 42))))
                command = [str(self.binary), "--model", str(self.model_root / (BASE if reference else DESIGN)),
                           "--codec", str(self.model_root / CODEC), "--lang", "Chinese",
                           "--format", "wav16", "--seed", str(seed),
                           "--max-new", str(min(2048, max(128, len(text) * 8 + 80))), "-o", str(pending)]
                if selection != "auto":
                    command += ["--device", "CPU" if selection == "cpu" else "CUDA0"]
                if reference:
                    transcript = folder / "reference.txt"
                    transcript.write_text(str(reference_text).strip(), encoding="utf-8")
                    command += ["--ref-wav", str(reference), "--ref-text", str(transcript)]
                else:
                    try:
                        from .engine import _identity, _instruction
                    except ImportError:
                        from engine import _identity, _instruction
                    _, profile = _identity(role)
                    instruction = str(direction).strip() or _instruction(profile, "自然清楚地说完参考句")
                    if "\x00" in instruction:
                        raise ValueError("声线描述不能包含空字符")
                    command += ["--instruct", instruction]
                self._run(command, text, folder / "native.log", cancel)
                try:
                    with wave.open(str(pending), "rb") as audio:
                        if (audio.getframerate(), audio.getnchannels(), audio.getsampwidth()) != (24000, 1, 2) or audio.getnframes() == 0:
                            raise ValueError("原生合成未生成有效的 24kHz 单声道 WAV")
                except (wave.Error, EOFError) as exc:
                    raise RuntimeError("本机语音合成输出损坏") from exc
                if _cancelled(cancel):
                    raise DesktopTTSCancelled("已取消本机语音合成")
                os.replace(pending, output)
            finally:
                pending.unlink(missing_ok=True)
        return output

    def _run(self, command, text, log_path, cancel):
        # Never retain a previous take's device when spawning/loading fails.
        # Requested device and observed device are deliberately separate.
        self.last_device = None
        env = os.environ.copy()
        env["PATH"] = str(self.runtime_dir) + os.pathsep + env.get("PATH", "")
        # Native GGML discovers backends beside the executable, independent of
        # the caller's working directory. File-backed stdio cannot deadlock.
        with log_path.open("w+b") as log, tempfile.TemporaryFile() as source:
            source.write((text + "\n").encode("utf-8"))
            source.seek(0)
            process = subprocess.Popen(command, stdin=source, stdout=subprocess.DEVNULL, stderr=log,
                                       cwd=self.runtime_dir, env=env,
                                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            deadline = time.monotonic() + 1800
            with own_child(process):
                while process.poll() is None:
                    if _cancelled(cancel):
                        raise DesktopTTSCancelled("已取消本机语音合成")
                    if time.monotonic() >= deadline:
                        raise RuntimeError("本机语音合成超过 30 分钟，请缩短文本后重试")
                    time.sleep(0.1)
            log.seek(0)
            detail = log.read().decode("utf-8", errors="replace")
            devices = re.findall(r"\[Load\] Talker backend:\s*(CUDA\d*|CPU)\b", detail)
            self.last_device = devices[-1] if devices else None
            if process.returncode:
                detail = detail[-4000:]
                message = "CUDA 合成失败，请检查 NVIDIA 驱动与可用显存" if self.device.lower() in ("cuda", "cuda0") else "Qwen3-TTS 本机进程失败"
                raise device_policy.inference_failure("%s（%s）：%s" % (message, process.returncode, detail), detail)
            if self.device.lower() in ("cuda", "cuda0") and self.last_device != "CUDA0":
                raise RuntimeError("请求的 CUDA0 设备未被原生运行时确认，合成结果未发布")


def synthesize(models_dir, output, text, *, reference=None, reference_text="", description="", device="auto", cancel=None):
    return DesktopTTS(models_dir, device=device, cancel=cancel).synthesize(
        text, output, reference=reference, reference_text=reference_text, direction=description)
