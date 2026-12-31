"""Per-run segment limits and numeric-only provider accounting.

A counter is scoped to one synchronous story request in the job thread.
Probes, other books and optional non-API passes never share its context.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
import time


_current = ContextVar("story_response_metrics", default=None)


def observe(raw):
    """Read the outer Chat Completions envelope, never model-generated JSON."""
    current = _current.get()
    if current is None or not isinstance(raw, dict):
        return
    prompt, output = raw.get("prompt_tokens"), raw.get("completion_tokens")
    if any(type(v) is not int or not 0 <= v <= 100_000_000 for v in (prompt, output)):
        return
    if "total_tokens" in raw and (type(raw["total_tokens"]) is not int or raw["total_tokens"] != prompt + output):
        return
    current.update(inputTokens=prompt, outputTokens=output)


@contextmanager
def measure(progress):
    """Retain reported use even for a truncated or semantically invalid reply."""
    counters = progress.setdefault("usage", {})
    observed = {}
    token = _current.set(observed)
    started = time.monotonic()
    valid = False
    try:
        yield
        valid = True
    finally:
        elapsed = max(1, round(1000 * (time.monotonic() - started)))
        _current.reset(token)
        for name, value in dict(attempts=1, reported=int(bool(observed)),
                                inputTokens=observed.get("inputTokens", 0),
                                outputTokens=observed.get("outputTokens", 0),
                                elapsedMs=elapsed, successful=int(valid),
                                successfulMs=elapsed if valid else 0).items():
            counters[name] = counters.get(name, 0) + value


def configure(progress, payload, *, local_once=False):
    """Bound this launch only. A failed request already stops the worker."""
    try:
        from .story_provider import StoryError
    except ImportError:
        from story_provider import StoryError
    if progress.get("requestLimit") and (
            "retryPlanId" not in payload or "requestLimit" not in payload and not progress.get("stepOnly")):
        raise StoryError("上轮设置了调用上限。请重新核对剩余范围和本轮上限。", 409)
    for field in ("requestLimit", "limitUsed", "limitReached"):
        progress.pop(field, None)
    if "requestLimit" not in payload:
        return
    count = payload["requestLimit"]
    available = progress["parts"] - progress["completedParts"] - int(local_once)
    if (progress["method"] != "api" or type(count) is not int or not 0 <= count <= available
            or progress.get("stepOnly") and count != 0):
        raise StoryError("请按预览范围设置本轮调用次数。只试一段时无需另设上限。")
    if count:
        progress.update(requestLimit=count, limitUsed=0, limitReached=False)


def account(progress):
    """A limit applies to API segments, including the embedded reader."""
    if progress.get("requestLimit"):
        progress["limitUsed"] += 1
        progress["limitReached"] = (progress["limitUsed"] >= progress["requestLimit"]
                                    and progress["completedParts"] + 1 < progress["parts"])
