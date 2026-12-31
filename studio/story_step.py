"""One-request sampling. The planned request is shown, never persisted twice.

Only a digest is retained as authorization. The normal part journal owns the
response until chapter publication, after which the immutable proposal does.
No sample edit can be applied to a partial chapter.
"""
from __future__ import annotations

try:
    from . import story_analysis as analysis, story_arcs, story_compact, story_rules
    from .story_provider import StoryError
except ImportError:
    import story_analysis as analysis
    import story_arcs
    import story_compact
    import story_rules
    from story_provider import StoryError


def request(state, first, end, context, compact, brief):
    # This also scopes compact-mode clues. Never let a later scene influence
    # the quoted text, the proposed speaker or the analysis of this test.
    limited = dict(state, lines=state["lines"][:end])
    cues = story_rules.analyze(limited)["lines"] if compact else None
    if compact:
        messages = story_compact.prompt(limited, first, end, cues[first:end], context, brief)
    else:
        messages = analysis.prompt(limited, first, end, context, brief)
    info = {"title": state["chapter"], "first": first + 1, "last": end,
            "characters": sum(len(line["text"]) for line in limited["lines"][first:]),
            "requestKey": analysis.digest(messages), "content": messages[-1]["content"]}
    return info, limited, cues, messages


def preview(state, info, brief, *, context=None):
    if (info.get("remainingRequests", info.get("requests", 0)) <= 1 or info.get("localOnce")
            or ("nextEnd" in info and not info.get("nextLine"))):
        return None
    if "nextEnd" in info:
        first, end = info["nextLine"] - 1, info["nextEnd"]
    else:
        first, end = next(analysis.chunks(state["lines"], info["chunkLines"]))
    return request(state, first, end, context or {}, info["compact"], brief)[0]


def confirm(payload, approved_key, *, previous=False):
    if previous and ("stepOnly" not in payload or "retryPlanId" not in payload):
        raise StoryError("上次只授权分析一段，请先预览剩余范围并明确选择继续方式。", 409)
    step = payload.get("stepOnly", False)
    if type(step) is not bool or not step and "requestKey" in payload:
        raise StoryError("请选择只试一段，或按预览范围继续。")
    if step and (not approved_key or payload.get("requestKey") != approved_key):
        raise StoryError("试制范围已变化，请先预览本次发送的内容。", 409)
    return step


def run(profile, state, first, end, progress, brief, key):
    """Rebuild the same request and check it before loading a provider."""
    context = progress["context"]
    info, limited, cues, messages = request(state, first, end, context, progress["compact"], brief)
    if info["requestKey"] != key:
        raise StoryError("试制内容与预览不符，已停止发送。请重新核对。", 409)
    if progress["compact"]:
        part = story_compact.read(profile, limited, first, end, cues, context, brief, messages=messages)
    else:
        raw = profile.complete(messages)
        part = analysis.validate(raw, limited, first, end, context)
        cues = story_rules.analyze(limited)["lines"]
    return part, limited, cues


def read(jobs, payload):
    """Inspect a sample or an unfinished chapter without moving its cursor."""
    with jobs.studio.lock:
        jobs.check_target(payload)
        if set(payload) - {"partNumber"} != {"bookId", "chapterId", "rev", "runId", "completedParts"}:
            raise StoryError("请指定本书已保存的分析分段。")
        progress, plan = jobs._stopped(payload)
        marker = progress.get("stepResult") or {}
        if (progress["method"] != "api" or type(payload["completedParts"]) is not int
                or progress["completedParts"] != payload["completedParts"]):
            raise StoryError("本次分析记录已变化，请刷新进度。", 409)
        count = progress["currentPart"]
        number = payload.get("partNumber", count)
        if marker.get("proposalId"):
            if "partNumber" in payload:
                raise StoryError("本章分析已完成，请打开候选台本。", 409)
            source = plan["targets"][marker["target"]]
            key = source["chapter"]
            first, last = marker["first"], marker["last"]
            proposed = jobs.db.proposal(jobs.scope, key, marker["proposalId"])
            if not proposed or proposed[0]["runId"] != progress["id"]:
                raise StoryError("这章的试制记录未找到。", 409)
            _, part = proposed
        else:
            if (not marker and "partNumber" not in payload or type(number) is not int
                    or not 1 <= number <= count or progress["completed"] >= len(plan["targets"])):
                raise StoryError("请选择本章已经保存的分段。", 409)
            source = plan["targets"][progress["completed"]]
            key = source["chapter"]
            part = jobs.db.part(progress["id"], key, number - 1)
            if not part["lines"]:
                raise StoryError("本段没有可查看的台词。", 409)
            first, last = part["lines"][0]["n"], part["lines"][-1]["n"]
        state = jobs.state(key)
        if (marker and key != (marker["chapterId"] or "") or source["source"] != analysis.source_digest(state)):
            raise StoryError("分析后本章台本有修改，无法再按旧序号展示原句。", 409)
        if not 1 <= first <= last <= len(state["lines"]):
            raise StoryError("记录超出本章原文范围，无法展示。", 409)
        arcs = story_arcs.Book(jobs)
        arcs.apply(key, part["lines"], part["scenes"], state=state)
        lines = [row for row in part["lines"] if first <= row["n"] <= last]
        if [row["n"] for row in lines] != list(range(first, last + 1)):
            raise StoryError("分析结果与本段原文没有一一对应，无法展示。", 409)
        return {"chapterId": key or None, "title": source["title"], "model": progress["model"],
                "savedParts": count, "partNumber": number, "sample": bool(marker) and number == count,
                "proposalId": marker.get("proposalId"), "first": first, "last": last,
                "scenes": [s for s in part["scenes"] if first <= s["first"] and s["last"] <= last],
                "lines": [dict(row, text=state["lines"][row["n"] - 1]["text"]) for row in lines],
                "reviewCount": sum(bool(row.get("review")) for row in lines)}

