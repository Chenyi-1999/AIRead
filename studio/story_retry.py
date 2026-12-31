"""Re-plan only the unfinished suffix of a stopped analysis.

A segment number no longer implies a manuscript offset after resizing. Check
the exact sequence of saved ordinals before making a new, possibly paid call.
"""
from __future__ import annotations

try:
    from . import story_analysis as analysis
    from .story_provider import StoryError
except ImportError:
    import story_analysis as analysis
    from story_provider import StoryError


def offset(parts, progress, length):
    cursor = 0
    if not isinstance(parts, list) or len(parts) != progress["currentPart"]:
        raise StoryError("分段进度与已保存结果不符，请重新分析本章。", 409)
    for part in parts:
        if not isinstance(part, dict) or not isinstance(part.get("lines"), list) or not part["lines"]:
            raise StoryError("已保存的分段不完整，请重新分析本章。", 409)
        for row in part["lines"]:
            cursor += 1
            if (cursor > length or not isinstance(row, dict) or type(row.get("n")) is not int
                    or row["n"] != cursor):
                raise StoryError("续跑行号与已存结果不连续。未发送请求，请重新分析本章。", 409)
    return cursor


def preview(progress, targets, parts, read_state, size, local_once):
    if (type(size) is not int or not (size in (1, 2) or 4 <= size <= 32)
            or size > progress["chunkLines"] or type(local_once) is not bool):
        raise StoryError("续跑只能维持或缩小每段句数。")
    if local_once and progress["status"] != "failed":
        raise StoryError("只有出错中断的段落可以改用本机初分。", 409)
    remaining = sentences = characters = 0
    first_line = end_line = None
    for index, target in enumerate(targets[progress["completed"]:]):
        state = read_state(target["chapter"])
        if target["source"] != analysis.source_digest(state):
            raise StoryError("未完成章节已有修改，请重新核对分析范围。", 409)
        lines = state["lines"]
        cursor = offset(parts, progress, len(lines)) if index == 0 else 0
        for first, end in analysis.chunks(lines, size, resume_at=cursor):
            if not index and first_line is None:
                first_line, end_line = first + 1, end
            remaining += 1
        sentences += len(lines) - cursor
        characters += sum(len(row["text"]) for row in lines[cursor:])
    if local_once and first_line is None:
        raise StoryError("本章没有待分析分段，请用原方式继续。", 409)
    return {"chunkLines": size, "parts": progress["completedParts"] + remaining,
            "remainingRequests": remaining - int(local_once), "localOnce": local_once,
            "remainingLines": sentences, "remainingChars": characters, "nextLine": first_line,
            "nextEnd": end_line}


def manual_part(state, hints, first, end):
    """A user-selected local fallback always requires per-line review."""
    rows = []
    for hint in hints[first:end]:
        message = "本段改用本机初分，请逐句核对"
        if hint["warning"]:
            message += "。" + hint["warning"]
        rows.append(dict(hint, review=True, manualPart=True, warning=message))
    text = "".join(line["text"] for line in state["lines"][first:end])
    scene = {"first": first + 1, "last": end, "kind": "present", "title": f"本机初分 · 第 {first + 1}–{end} 句",
             "summary": text[:140] + ("…" if len(text) > 140 else ""), "evidence": [first + 1],
             "manualPart": True}
    return {"scenes": [scene], "lines": rows, "characters": []}

