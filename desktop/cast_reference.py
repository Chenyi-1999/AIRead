"""Immutable reference recordings for a local book's casting candidates."""
import base64
import hashlib
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from studio import engine
from studio.server import APIError


def _key(role_id, transcript, wav_sha):
    fields = json.dumps([role_id, transcript, wav_sha], ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(fields).hexdigest()


def get_reference(data_dir, role_id, ref_id):
    if not isinstance(ref_id, str) or not re.fullmatch("[a-f0-9]{64}", ref_id):
        raise APIError(400, "无效的角色参考音编号")
    folder = Path(data_dir) / "cast-references" / ref_id
    wav = folder / "reference.wav"
    try:
        record = json.loads((folder / "reference.json").read_text(encoding="utf-8"))
        transcript = record["text"]
        digest = engine._anchor_checksum(wav)
    except (OSError, TypeError, KeyError, ValueError) as exc:
        raise APIError(409, "人物参考录音或原文已缺失，请重新选择参考音。") from exc
    if not isinstance(transcript, str) or not digest or _key(role_id, transcript, digest) != ref_id:
        raise APIError(409, "参考录音或台词有变，请重新选择参考音")
    return wav, transcript, digest


def prepare_reference(workspace, args):
    if args.get("bookId") != workspace.config["active"]:
        raise APIError(409, "作品已切换，请重新选择角色。")
    studio = workspace.studio
    role = next((r for r in studio.store["state"]["roles"] if r["id"] == args.get("roleId")), None)
    if not role:
        raise APIError(404, "当前作品中没有这个角色")
    audio, design, transcript = (args.get(k) for k in ("audio", "design", "text"))
    if bool(audio) == bool(design):
        raise APIError(400, "请选择一段参考录音或填写声线描述。")
    base = studio.data_dir / "cast-references"
    base.mkdir(exist_ok=True)
    with TemporaryDirectory(dir=base) as temp:
        stage = Path(temp) / "candidate"
        stage.mkdir()
        wav = stage / "reference.wav"
        if audio:
            if not isinstance(audio, str) or len(audio) > 12 * 1024 * 1024:
                raise APIError(413, "参考录音过大，请选择较短的 WAV。")
            if not isinstance(transcript, str) or not 1 <= len(transcript.strip()) <= 1000:
                raise APIError(400, "请填写与音频一致的参考原文（最多 1000 字）。")
            transcript = transcript.strip()
            wav.write_bytes(base64.b64decode(audio, validate=True))
        else:
            if not isinstance(design, str) or not 1 <= len(design.strip()) <= 300:
                raise APIError(400, "请填写 1 至 300 字的声线描述。")
            renderer = studio.desktop_renderer
            renderer.ensure_ready("qwen3")
            transcript = "天快亮了，门口的灯还亮着。你听，我还有一件事要告诉你。"
            renderer._synthesize(renderer.tts, transcript, wav, role=dict(role, voice=design.strip()),
                                 model="qwen3", direction=design.strip(), work_dir=Path(temp))
        engine._wave_stats(wav)
        digest = hashlib.sha256(wav.read_bytes()).hexdigest()
        key = _key(role["id"], transcript, digest)
        final = base / key
        if not final.exists():
            (stage / "reference.json").write_text(json.dumps({"text": transcript}, ensure_ascii=False), encoding="utf-8")
            stage.rename(final)
        get_reference(studio.data_dir, role["id"], key)
        return {"referenceId": key, "roleId": role["id"], "text": transcript}
