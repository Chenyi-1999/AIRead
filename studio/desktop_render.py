"""Desktop synthesis adapter for the existing Studio rendering pipeline.

Qwen3 and verified optional clone engines use this pipeline. The engine retains
ownership of script splitting, reviewed takes, cue caching, mixing and atomic MP3
publication; this module owns native synthesis and immutable speaker references.
No operation in this module installs or downloads a model.
"""
import hashlib
import json
import os
from pathlib import Path
import uuid

try:
    from . import engine
    from .native_clone import SYNTHESIS_LOCK
except ImportError:
    import engine
    from native_clone import SYNTHESIS_LOCK


class DesktopRenderer:
    def __init__(self, root, data_dir, tts=None, native=None):
        self.root = Path(root).resolve()
        self.data_dir = Path(data_dir).resolve()
        self.model_dir = Path(os.environ.get("AIREAD_MODELS", str(self.root / "models"))).resolve()
        self._tts = tts
        self._native = native
        self._last_adapter = None

    @property
    def last_device(self):
        adapter = self._last_adapter or self._tts
        return getattr(adapter, "last_device", None)

    @property
    def device_note(self):
        return getattr(getattr(self._last_adapter, "placement", None), "note", "")

    def _synthesize(self, adapter, *args, **kwargs):
        # Voice preparation and rendering share the same lock even across
        # multiple workspaces/adapters; Qwen and optional models never overlap.
        with SYNTHESIS_LOCK:
            self._last_adapter = adapter
            return adapter.synthesize(*args, **kwargs)

    @property
    def native(self):
        if self._native is None:
            try:
                from .native_clone import NativeCloneTTS
            except ImportError:
                from native_clone import NativeCloneTTS
            self._native = NativeCloneTTS(self.model_dir)
        return self._native

    @property
    def tts(self):
        # Import lazily so importing Studio and editing a book works before the
        # optional native runtime has been installed.
        if self._tts is None:
            try:
                from .desktop_tts import DesktopTTS
            except ImportError:
                from desktop_tts import DesktopTTS
            self._tts = DesktopTTS(self.model_dir, data_dir=self.data_dir)
        return self._tts

    def ensure_ready(self, model):
        if model not in ("qwen3", *engine.NATIVE_CLONE_MODELS):
            raise RuntimeError("请在「本地模型」中选择已就绪的配音模型。")
        device = os.environ.get("AIREAD_DEVICE", "auto").lower()
        if device not in ("auto", "cpu", "cuda"):
            raise RuntimeError("本机计算设备仅支持 auto、cpu 或 cuda")
        adapter = self.native if model in engine.NATIVE_CLONE_MODELS else self.tts
        adapter.device = device
        adapter.ensure_ready(model)

    def fingerprint(self, model):
        # Distinguish desktop runtime changes from the Linux native backend even
        # when the same weight files and role references are copied across.
        if model in engine.NATIVE_CLONE_MODELS:
            return {"backend": "desktop-audio-cpp-v1", "model": self.native.fingerprint(model)}
        return {"backend": "desktop-qwen3-v1", "model": self.tts.fingerprint(model)}

    def models(self):
        error = None
        try:
            self.ensure_ready("qwen3")
            engine.ffmpeg_binary()
            available = True
        except (ImportError, OSError, RuntimeError, ValueError) as exc:
            available, error = False, str(exc)
        result = [{"id": model, "label": label, "available": False,
                   "reason": "此模型仅适用于原工作室；桌面版使用 Qwen3"}
                  for model, label in (("q4", "Breeze 2 · Q4"), ("q8", "Breeze 2 · Q8"),
                                       ("zipvoice", "ZipVoice 声线复用 · CPU"))]
        item = {"id": "qwen3", "label": "Qwen3 全角色 · 本机", "available": available}
        if error:
            item["reason"] = error
        for model, label in (("indextts2", "IndexTTS2 · 本机"), ("indextts25", "IndexTTS2.5 · 本机"),
                             ("cosyvoice3", "CosyVoice3 · 本机"), ("voxcpm1", "VoxCPM 0.5B · 本机")):
            row = {"id": model, "label": label, "available": False}
            try:
                self.ensure_ready(model)
                engine.ffmpeg_binary()
                row["available"] = True
            except (ImportError, OSError, RuntimeError, ValueError) as exc:
                row["reason"] = str(exc)
            result.append(row)
        result.append(item)
        return result

    def anchor(self, role, existing, temp, index):
        if engine._qwen_voice(role, existing):
            return existing
        transcript = "夜色渐深，远处的灯火依旧明亮。故事中的每一个人，都有属于自己的选择。"
        source = Path(temp) / ("desktop-anchor-%s.wav" % index)
        _, profile = engine._identity(role)
        self._synthesize(self.tts, transcript, source, role=role, model="qwen3",
                            direction=engine._instruction(profile, "自然清晰，保持人物本来的声音"), work_dir=temp)
        engine._wave_stats(source)
        identity = engine.import_anchor(role, source, transcript)
        anchor = engine._load_anchor(role)
        if anchor is None:
            raise RuntimeError("Qwen3 角色参考音保存失败")
        marker = engine._cache_dir() / identity / "qwen3.json"
        pending = marker.with_name(uuid.uuid4().hex + ".qwen3.tmp")
        try:
            pending.write_text(json.dumps({"version": 1, "sha256":
                hashlib.sha256(anchor[0].read_bytes()).hexdigest()}), encoding="utf-8")
            os.replace(pending, marker)
            # A replaced or repaired reference must not retain an audition made
            # from the previous waveform under the same profile identity.
            (marker.parent / "sample.mp3").unlink(missing_ok=True)
        finally:
            pending.unlink(missing_ok=True)
        return anchor

    def generate(self, text, output, role, model, anchor, direction, temp, performance=None):
        if anchor is None:
            raise RuntimeError("合成需要角色参考音，请先在「全书角色」中准备或导入声线。")
        if model in engine.NATIVE_CLONE_MODELS:
            self._synthesize(self.native, text, output, role=role, model=model,
                                   reference=anchor[0], reference_text=anchor[1],
                                   direction=direction, performance=performance, work_dir=temp)
            return
        self._synthesize(self.tts, text, output, role=role, model=model,
                            reference=anchor[0], reference_text=anchor[1],
                            direction=direction, work_dir=temp)

    def __call__(self, state, kind, line_id, job_dir, progress):
        # The legacy engine's anchor helpers share these process-level roots.
        # Refuse mismatches rather than writing voice/cache data into another
        # application's directory. The desktop launcher sets both before Studio.
        if engine._root() != self.root or engine._cache_dir().parent.resolve() != self.data_dir:
            raise RuntimeError("桌面启动器的 AIREAD_ROOT/AIREAD_DATA 与 Studio 目录不一致")
        return engine.render(state, kind, line_id, job_dir, progress, backend=self)
