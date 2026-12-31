"""Optional per-book editorial guidance.

Only a version explicitly selected in a plan can be sent. A confirmation
covers the exact text of the preview, including expanded style presets.
No copy of the user's notes is retained in a job or an exported script.
"""
from __future__ import annotations

import unicodedata

try:
    from .story_analysis import digest
    from .story_provider import StoryError
except ImportError:
    from story_analysis import digest
    from story_provider import StoryError


STYLES = {
    "natural": ("依原文", ""),
    "restrained": ("克制留白", "对白贴近日常交流，先找话外之意。情绪有变化时优先用停顿、尾音和轻重音，避免突然拔高。"),
    "drama": ("广播剧", "突出对话双方的目的和转折。给出接话、抢话或停顿的表演提示，不添加原文没有的对白、音效或动作。"),
    "documentary": ("纪实叙述", "旁白清楚平稳，人物和时间变化处留出短停顿。区分亲历、转述和推测，不夸大冲突。"),
    "family": ("亲子共读", "用自然清楚的短节奏表现人物，关键线索稍慢。紧张处保留情境，避免惊吓式大喊。"),
}
FIELDS = {"setting": ("情节背景", 300), "relationships": ("人物关系", 300), "acting": ("表演约定", 200)}


def normalize(brief):
    if not isinstance(brief, dict) or set(brief) - {"style", *FIELDS}:
        raise StoryError("制本说明包含未知字段。")
    style = brief.get("style", "natural")
    if not isinstance(style, str) or style not in STYLES:
        raise StoryError("请选择支持的叙述风格。")
    result = {"style": style}
    for key, (label, limit) in FIELDS.items():
        value = brief.get(key, "")
        if not isinstance(value, str):
            raise StoryError(f"请填写有效的{label}。")
        value = value.replace("\r\n", "\n").strip()
        if len(value) > limit or any(c != "\n" and unicodedata.category(c) in ("Cc", "Cs") for c in value):
            raise StoryError(f"{label}最多 {limit} 字，请使用普通文字。")
        result[key] = value
    return result


def material(brief):
    label, text = STYLES[brief["style"]]
    data = {"叙述风格": label + "。" + text} if text else {}
    data.update({name: brief[key] for key, (name, _) in FIELDS.items() if brief[key]})
    return data


def current(jobs):
    token, saved = jobs.db.brief(jobs.scope)
    value = normalize(saved)
    data = material(value)
    summary = {"token": token, "enabled": bool(data), "style": STYLES[value["style"]][0],
               "characters": sum(len(value[key]) for key in FIELDS)}
    return summary, value, data


def edit(jobs, payload):
    with jobs.studio.lock:
        jobs.check_target(payload, idle=isinstance(payload, dict) and "brief" in payload)
        if set(payload) - {"bookId", "chapterId", "rev", "token", "brief"}:
            raise StoryError("制本说明参数无效。")
        if "brief" in payload:
            token = payload.get("token")
            if not isinstance(token, str) or len(token) > 64:
                raise StoryError("保存前请先读取本书说明。")
            value = normalize(payload["brief"])
            jobs.db.save_brief(jobs.scope, token, value if material(value) else {})
        summary, value, _ = current(jobs)
        return {"summary": summary, "brief": value, "bookId": jobs.book_id,
                "styles": [{"id": key, "label": label, "description": text} for key, (label, text) in STYLES.items()]}


def choose(jobs, token, profile):
    if token == "":
        return {}
    if not isinstance(token, str) or not profile:
        raise StoryError("制本说明只适用于 API 深读和本机情节模型。")
    summary, _, data = current(jobs)
    if not data or token != summary["token"]:
        raise StoryError("本书说明已更新或清空，请刷新并重新选择。", 409)
    return data


def verify(jobs, plan):
    key = plan["info"].get("briefId", "")
    if not key:
        return {}
    _, _, data = current(jobs)
    if not data or digest(data) != key:
        raise StoryError("制本说明与预览不一致，请恢复原说明或重新选择范围。", 409)
    return data
