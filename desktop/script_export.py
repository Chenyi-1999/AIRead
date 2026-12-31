"""Export saved, playable lines without copying voice files or review history."""
from __future__ import annotations

import io
import json
import zipfile

from desktop.script_pack import MANIFEST_LIMIT, TOTAL_LINE_LIMIT, ScriptPack, _check_script, _id
from studio import engine
from studio.server import APIError
from studio.story_provider import StoryError


def _encoded(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")


def _source(chapter, lines, roles):
    """Keep source layout only when every character and silent label still matches."""
    if chapter:
        candidate = {"text": chapter["text"]}
        if "nonSpoken" in chapter:
            candidate["nonSpoken"] = [
                {k: entry[k] for k in ("paragraph", "start", "end", "text", "reason", "role")}
                for entry in chapter["nonSpoken"]]
        try:
            _check_script(candidate, lines, roles)
        except ValueError:
            # The user may have reworded a line, reassigned a speaker, or
            # removed an alias. Never graft old labels onto the edited script.
            pass
        else:
            return candidate
    return {"text": "\n".join(line["text"] for line in lines)}


def _chapter(state, original, key, metadata):
    lines = state["lines"]
    if not lines or not any(line["text"].strip() for line in lines):
        raise ValueError("没有可导出的台词，请先编辑台词或缩小范围。")
    if len(lines) > engine.DESKTOP_MAX_LINES:
        raise ValueError(f"超过单章 {engine.DESKTOP_MAX_LINES} 句，请先拆章。")
    for index, line in enumerate(lines, 1):
        if len(line["text"]) > 2400 or len(line.get("direction", "")) > 300:
            raise ValueError(f"第 {index} 句过长，台词上限 2400 字，导演提示上限 300 字。")
    item = _source(original, lines, metadata["roles"])
    name = state["chapter"] if state["chapter"].strip() else "第一章"
    item.update(id=key or "chapter-1", name=name, lines=lines)
    # Only include explicit chapter overrides or a non-default book model.
    # Per-generation and per-voice reference overrides belong to this device.
    if original and "model" in original:
        item["model"] = original["model"]
    elif state["model"] != "qwen3":
        item["model"] = state["model"]
    return ScriptPack.chapter(metadata, item)


def export_script(studio, payload):
    """Build a bounded, one-chapter-at-a-time ZIP in memory.

    Re-check the revision at each chapter boundary. Long exports do not lock the
    workspace during compression or block playback. A concurrent edit or book
    switch rejects the entire result before any ZIP bytes are sent.
    """
    if not isinstance(payload, dict) or set(payload) - {"bookId", "chapterId", "rev", "chapterRange"}:
        raise APIError(400, "不支持的台本导出参数。")
    story = studio.story
    try:
        with studio.lock:
            story.check_target(payload, idle=False)
            keys = story.chapter_range(payload)
            current = studio.store["state"]
            title = current["title"] if current["title"].strip() else "未命名作品"
            metadata = ScriptPack.book_state({"title": title, "roles": current["roles"]})
            header = {"id": _id(story.book_id), "title": title, "roles": metadata["roles"], "model": "qwen3"}
        target = io.BytesIO()
        length = total = 0
        with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED, compresslevel=3) as archive:
            with archive.open("manifest.json", "w") as stream:
                def write(data):
                    nonlocal length
                    length += len(data)
                    if length > MANIFEST_LIMIT:
                        raise APIError(413, "台本清单超过 128 MiB，请按章节范围分批导出。")
                    stream.write(data)

                write(b'{"format":"airead-script-pack","version":1,"voices":[],"book":')
                write(_encoded(header)[:-1] + b',"chapters":[')
                for n, key in enumerate(keys):
                    with studio.lock:
                        story.check_target(payload, idle=False)
                        original = studio.book.chapters[key] if key else None
                        state = story.state(key)
                    try:
                        item = _chapter(state, original, key, metadata)
                    except (APIError, ValueError) as exc:
                        raise APIError(400, f"「{state['chapter'] or '当前剧本'}」无法导出。{exc}") from None
                    total += len(item["lines"])
                    if total > TOTAL_LINE_LIMIT:
                        raise APIError(413, "台词超过 50 万句，请按章节范围分批导出。")
                    if n:
                        write(b",")
                    write(_encoded(item))
                write(b"]}}")
        with studio.lock:
            story.check_target(payload, idle=False)
    except StoryError as exc:
        raise APIError(exc.status, str(exc)) from None
    return target.getvalue(), len(keys), total
