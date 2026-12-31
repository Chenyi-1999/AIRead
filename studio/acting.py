"""Validated, per-line performance controls. No text, gain or voice identity edits.

The order agrees with IndexTTS 2/2.5. A scene is the pace of the writing,
an emotion belongs to the person speaking. Neither is a speaker profile.
"""
from __future__ import annotations


# Chinese label, pitch in semitones, fractional tempo and pause change at 100%.
# Keep the fallback subtle even on engines without native emotion control.
EMOTIONS = {
    "happy": ("喜悦", .38, .045, -.08),
    "angry": ("愤怒", .21, .065, -.15),
    "sad": ("悲伤", -.36, -.070, .20),
    "afraid": ("恐惧", .40, .050, -.06),
    "disgusted": ("厌恶", -.24, -.020, .07),
    "melancholic": ("低落", -.29, -.048, .15),
    "surprised": ("惊讶", .45, .030, .10),
    "calm": ("平静", -.12, -.025, .08),
}
DEFAULT_INTENSITY = 55


def fields(line):
    """Canonical defaults keep pre-existing scripts and audio hashes identical."""
    emotion = line.get("emotion", "auto")
    if not isinstance(emotion, str) or (emotion != "auto" and emotion not in EMOTIONS):
        raise ValueError("请选择有效的人物情绪")
    intensity = line.get("intensity", DEFAULT_INTENSITY)
    if type(intensity) is not int or not 0 <= intensity <= 100:
        raise ValueError("情绪强度应为 0 到 100 的整数")
    if emotion == "auto":
        return {}
    return {"emotion": emotion, "intensity": intensity}


def instruction(performance):
    """Use a natural-language hint only for instruction-capable adapters."""
    spec = fields(performance or {})
    if not spec:
        return ""
    level = spec["intensity"]
    if not level:
        return "以参考音的自然语气说话，不额外渲染情绪"
    amount = "略带" if level < 35 else "带有" if level < 75 else "明显流露"
    return amount + EMOTIONS[spec["emotion"]][0] + "，保持原本的音色"


def vector(performance):
    """An explicit choice replaces keyword guesses, including negated directions."""
    spec = fields(performance or {})
    if not spec:
        return None
    # Keep some of the reference's own expression. No secondary classifier or
    # random sampling is needed. Zero means no additional emotion conditioning.
    values = [0.0] * len(EMOTIONS)
    values[list(EMOTIONS).index(spec["emotion"])] = .8
    return ",".join(f"{value:.4f}" for value in values), round(.85 * spec["intensity"] / 100, 4)


def mix(performance, tempo, pitch, pause, model):
    """Blend an explicit feeling with the scene without doubling native cues."""
    spec = fields(performance or {})
    if not spec or not spec["intensity"]:
        return tempo, pitch, pause
    _, semitones, speed, rest = EMOTIONS[spec["emotion"]]
    amount = spec["intensity"] / 100
    if model in ("indextts2", "indextts25", "cosyvoice3"):
        # Neural conditioning controls intonation. Only adjust the pause.
        speed = semitones = 0
    return (max(.88, min(1.13, tempo + speed * amount)),
            max(-.65, min(.65, pitch + semitones * amount)),
            max(.55, min(1.5, pause * (1 + rest * amount))))
