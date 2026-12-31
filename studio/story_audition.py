"""Rehearse one reviewed suggestion without committing any part of it.

Text, acting and available references are reconstructed on the server.  The
only choices made at render time are a confirmed reference and a local engine.
A borrowed voice belongs to the sample, never to the proposed character.
"""
from __future__ import annotations

try:
    from . import engine, story_arcs, story_drafts
    from .story_analysis import digest
    from .story_provider import StoryError
    from .story_review import _edit_line
except ImportError:
    import engine
    import story_arcs
    import story_drafts
    from story_analysis import digest
    from story_provider import StoryError
    from story_review import _edit_line


_TARGET = {"bookId", "chapterId", "rev", "reviewChapterId", "proposalId", "latestId", "draftToken", "n"}
_CHOICES = {"choiceToken", "voiceId", "generationModel"}


def _candidate(studio, request):
    key, proposal = request["reviewChapterId"], request["proposalId"]
    if ((not studio.story.chapter and key is not None)
            or (studio.story.chapter and (not isinstance(key, str) or not key))
            or not isinstance(proposal, str) or not 1 <= len(proposal) <= 80):
        raise StoryError("请指定要试听的章节与候选版本。")
    report = studio.story_review.read(key, proposal)
    if (not report["available"] or report["stale"] or report["latestId"] != request["latestId"]
            or report["draft"]["token"] != request["draftToken"]):
        raise StoryError("台本或校对草稿已更新，请重新打开这一句。", 409)
    n = request["n"]
    if type(n) is not int or not 1 <= n <= len(report["lines"]):
        raise StoryError("请选择有效的台词序号。")
    if n in report["draft"]["skipped"]:
        raise StoryError("本句有未恢复的编辑，请重新核对后再试听。", 409)
    edit = next((r.get("edit", {}) for r in report["draft"]["rows"] if r["n"] == n), {})
    if edit.get("keep"):
        raise StoryError("已选择保留原台本，请取消保留再试听建议。", 409)
    row = report["lines"][n - 1]
    if not engine._has_speech(row["original"]["text"]):
        raise StoryError("纯停顿无需试听。")
    people = {r["id"]: r["name"] for r in report["roles"] + report["characters"]}
    arcs = story_arcs.Book(studio.story)
    arcs.validate_token(request, "arcToken")
    row = arcs.recast(key or "", row, edit, story_drafts.names(report), report["scenes"])
    line = _edit_line(row["original"], row, edit, people)
    return line, people[line["role"]]


def _choices(studio, state, chapter, line, ready):
    # Include the proposed speaker even if only named in another chapter.
    # Borrowing is limited to speakers actually heard in this chapter.
    role_ids = {r["role"] for r in state["lines"] if engine._has_speech(r["text"])} | {line["role"]}
    lines = [{"role": role, "text": line["text"]} for role in role_ids]
    rows = studio._voice_review(state, chapter, lines)["roles"]
    bindings = studio._cast_for(lines)
    tokens, voices = {}, []
    for row in rows:
        if row["status"] != "confirmed" or not row["sampleToken"]:
            continue
        rid = row["roleId"]
        tokens[rid] = row["sampleToken"]
        voices.append({"id": rid, "name": row["name"],
                       "model": bindings.get(rid, {}).get("model", state["model"])})
    models = [{"id": m["id"], "label": m["label"]} for m in studio.models()
              if m["available"] and m["id"] in ("qwen3", *engine.NATIVE_CLONE_MODELS)
              and (ready is None or ready(m["id"]))]
    return voices, tokens, models


def _reuse(studio, key):
    for job in reversed(studio.store["jobs"]):
        if not job.get("storySample") or (job.get("snapshot") or {}).get("auditionKey") != key:
            continue
        if job["status"] in ("queued", "running"):
            return job["id"]
        if job["status"] == "done":
            path = studio.data_dir / "jobs" / job["id"] / "audio.mp3"
            if path.is_file() and path.stat().st_size:
                return job["id"]
    return None


def handle(studio, request, *, render, ready=None):
    if not studio.desktop_mode:
        raise StoryError("候选台本的声线试听仅在桌面版提供。", 404)
    with studio.lock:
        studio.story.check_target(request, idle=False)
        if set(request) - {"arcToken"} != (_TARGET | _CHOICES if render else _TARGET):
            raise StoryError("请在候选台本中选择一句试听，不能指定外部台词或声线。")
        line, speaker = _candidate(studio, request)
        chapter = request["reviewChapterId"]
        state = studio._read_chapter(chapter)[0] if chapter else studio.story.state("")
        voices, tokens, models = _choices(studio, state, chapter, line, ready)
        context = [request["bookId"], chapter, request["proposalId"], request["n"], line,
                   {k: v for k, v in state.items() if k != "rev"}]
        token = digest([context, request["draftToken"], voices, tokens, models])
        if not render:
            return {"choiceToken": token, "voices": voices, "models": models,
                    "speakerId": line["role"], "speaker": speaker, "text": line["text"],
                    "direction": line["direction"], "delivery": line.get("delivery", "auto"),
                    "emotion": line.get("emotion", "auto"), "intensity": line.get("intensity", 0)}
        if request["choiceToken"] != token:
            raise StoryError("候选演绎、声线或可用模型发生变化，请重新选择。", 409)
        voice = next((v for v in voices if v["id"] == request["voiceId"]), None)
        if not voice:
            raise StoryError("请先选用已确认的本章声线或角色本人的声线。", 409)
        model = studio.validate_generation_model(request["generationModel"])
        actual = voice["model"] if model == "script" else model
        if actual not in {m["id"] for m in models}:
            raise StoryError("这条声线调度的模型还没有就绪，请选择已安装的模型。", 409)
        reference = tokens[voice["id"]]
        key = digest([context, voice, reference, actual])
        existing = _reuse(studio, key)
        if existing:
            return {"id": existing, "reused": True}
        detail = dict(n=request["n"], speaker=speaker, voice=voice["name"], model=actual,
                      borrowed=voice["id"] != line["role"], emotion=line.get("emotion", "auto"),
                      intensity=line.get("intensity", 0))
        sample = {"line": dict(line, role=voice["id"]), "detail": detail,
                  "key": key, "reference": reference}
        job = studio.create_job({"kind": "line", "rev": request["rev"], "lineId": line["id"],
                                 "generationModel": model}, target_chapter_id=chapter, story_sample=sample)
        return dict(job, reused=False)

