"""Join dialogue beats to their own speaker tags, without inferring a name."""
import re

try:
    from .library import PAIRS, SPEECH
except ImportError:
    from library import PAIRS, SPEECH


_BEFORE = re.compile(r"(?:" + SPEECH + r")[，,:：]\s*$")
_AFTER = re.compile(r"^[，,\s]*[^“”「」『』‘’。！？，；:：,!?]{0,38}" + SPEECH + r"(?:[。，,！!?？；;]|$)")


def linked_boundaries(lines):
    """Return zero-based cut positions inside a quotation or attribution.

    The grouping is a preference for API chunks, never permission to widen the
    approved request. Unmatched opening quotes cannot swallow a whole chapter.
    """
    text = [line["text"].strip() for line in lines]
    linked, i = set(), 0
    while i < len(text):
        start = i
        closer = PAIRS.get(text[start][:1])
        if not closer:
            i += 1
            continue
        while closer not in (text[i][1:] if i == start else text[i]):
            if i + 1 >= len(text) or i - start >= 31 or text[i + 1][:1] in PAIRS:
                break
            i += 1
        complete = closer in (text[i][1:] if i == start else text[i])
        if complete:
            linked.update(range(start + 1, i + 1))
            if i + 1 < len(text) and _AFTER.match(text[i + 1]):
                linked.add(i + 1)
        else:
            i = start
        if start and (text[start - 1].endswith(("：", ":")) or _BEFORE.search(text[start - 1])):
            linked.add(start)
        i += 1
    return linked
