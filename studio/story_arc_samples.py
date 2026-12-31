"""Sparse, source-linked samples for a single, user-authorized character read."""
from __future__ import annotations

import re

try:
    from . import story_analysis as analysis, story_rules
    from .story_arcs import evidence_stamp
except ImportError:
    import story_analysis as analysis
    import story_rules
    from story_arcs import evidence_stamp


def _clip(text, width, names=()):
    if len(text) <= width:
        return text
    offset = min((text.find(n) for n in names if n and n in text), default=0)
    left = max(0, min(len(text) - width, offset - width // 3))
    return ("…" if left else "") + text[left:left + width] + ("…" if left + width < len(text) else "")


def _spread(items, count):
    if len(items) <= count:
        return list(items)
    if count == 1:
        return [items[0]]
    step = (len(items) - 1) / (count - 1)
    return [items[round(i * step)] for i in range(count)]


def _address(text, labels):
    listener = story_rules._vocative(text, labels)
    if not listener:
        match = re.match(r'^[“「『"‘\s]*([\u3400-\u9fff]{2,4})[，,！!]', text)
        if match:
            name = story_rules._possible_name(match[1], labels)
            if name:
                listener = story_rules._vocative(text, {analysis.name_key(name): name})
    return listener


def _chapter(book, key, actor, state, compact):
    lines = state["lines"]
    roles = list(state["roles"])
    if actor["pending"]:
        roles.append(actor)
    names = [actor["name"], *[n for n in actor["aliases"] if book.resolve(n) == actor["id"]]]
    keys = {analysis.name_key(n) for n in names}
    if not any(row["role"] == actor["id"] or any(n in row["text"] for n in names) for row in lines):
        return []
    quotes = story_rules._quotes(lines, roles)
    direct, mentions, cues = [], [], set()
    labels = book.labels
    for i, line in enumerate(lines):
        text = line["text"]
        attribution, source = quotes.get(i, (None, []))
        actual = line["role"]
        assigned = actual == actor["id"]
        tagged = bool(attribution and len(source) == 1 and analysis.name_key(attribution[0]) in keys
                      and actual == book.narrator)
        if not assigned and not tagged and not any(n in text for n in names):
            continue
        if not text.strip() or story_rules._kind(text) == "extra":
            continue
        kind = "已分配对白" if assigned else "署名对白" if tagged else "原文提及"
        peer = context = ""
        context_n = None
        if assigned or tagged:
            if attribution and len(source) == 1 and analysis.name_key(attribution[0]) in keys:
                peer = attribution[1]
                if source[0] != i + 1:
                    cues.add(source[0])
                    context_n = source[0]
                    context = _clip(lines[source[0] - 1]["text"], 56 if compact else 92, names)
            peer = peer or _address(text, labels)
        quote = _clip(text, 104 if compact else 204, names)
        if (not peer or not analysis._name_allowed(peer) or analysis.name_key(peer) in keys
                or peer == "旁白" or book.resolve(peer) == book.narrator or
                peer not in quote + context and not any(n in quote + context for n in
                                                         book.people.get(book.resolve(peer), {}).get("aliases", []))):
            peer = ""
        record = {"chapterId": key, "title": state["chapter"], "ordinal": book.order[key] + 1,
                  "n": i + 1, "kind": kind, "quote": quote, "context": context, "listener": peer,
                  "digest": evidence_stamp(key, i + 1, line)}
        if context_n:
            record.update(contextN=context_n, contextDigest=evidence_stamp(key, context_n, lines[context_n - 1]))
        (direct if assigned or tagged else mentions).append(record)
    if not direct:
        return _spread(mentions, 3)
    # Preserve rare conversation partners before filling the gaps with evenly
    # spaced lines. One chapter with hundreds of lines cannot crowd out the end.
    picked = {}
    for item in direct:
        if item["listener"]:
            picked.setdefault(item["listener"], item)
    by_line = {v["n"]: v for v in list(picked.values())[:5]}
    for item in _spread(direct, 6):
        by_line[item["n"]] = item
    mention = next((r for r in mentions if r["n"] not in cues), None)
    if mention:
        by_line.setdefault(mention["n"], mention)
    return [by_line[n] for n in sorted(by_line)]


def _select(matches, budget):
    """Prioritize actual speech, different partners and both ends of the book.

    Uniformly sampling chapters by name alone can miss every spoken line of a
    character who is mentioned often but only speaks on a handful of occasions.
    """
    speaking, mentioned, partners = [], [], {}
    for rows in matches:
        primary = max(rows, key=lambda r: (r["kind"] != "原文提及", bool(r["listener"])))
        if primary["kind"] == "原文提及":
            mentioned.append(primary)
        else:
            speaking.append(primary)
        for row in rows:
            if row["listener"] and row["kind"] != "原文提及":
                partners.setdefault(row["listener"], []).append(row)
    if len(matches) <= budget:
        result = speaking + mentioned
    else:
        result = _spread(speaking, 2)
        seen = {r["listener"] for r in result}
        # Prefer rare partners while reserving most slots for chronology.
        for name in sorted(partners, key=lambda p: len(partners[p])):
            if len(result) >= 2 + budget // 3:
                break
            if name not in seen:
                result.append(partners[name][len(partners[name]) // 2])
                seen.add(name)
        covered = {r["ordinal"] for r in result}
        rest = [r for r in speaking if r["ordinal"] not in covered]
        result.extend(_spread(rest, budget - len(result)))
        if len(result) < budget:
            result.extend(_spread(mentioned, budget - len(result)))
    if len(result) < budget:
        extra = [row for chapter in matches for row in chapter if row not in result]
        extra.sort(key=lambda r: (not bool(r["listener"]), r["kind"] == "原文提及"))
        result.extend(extra[:budget - len(result)])
    return sorted(result, key=lambda r: (r["ordinal"], r["n"]))


def collect(jobs, payload, book, actor, keys, compact):
    matches = []
    budget = 8 if compact else 24
    names = [actor["name"], *actor["aliases"]]
    for key in keys:
        with jobs.studio.lock:
            jobs.check_target(payload)
            # Only raw, untouched chapters guarantee that the actor's name
            # has to occur in the text. Saved lines or imported scripts can
            # assign the actor by id even without an explicit attribution.
            if key and key != jobs.chapter and key not in jobs.studio.store["library"]["chapters"]:
                chapter = jobs.studio.book.chapters[key]
                if "lines" not in chapter and not any(n in chapter["text"] for n in names):
                    continue
            state = jobs.state(key)
        rows = _chapter(book, key, actor, state, compact)
        if rows:
            matches.append(rows)
    result = _select(matches, budget)
    return [dict(row, sample=i) for i, row in enumerate(result, 1)], len(matches)


def excerpt(item):
    data = {"编号": item["sample"], "章序": item["ordinal"], "类型": item["kind"]}
    if item["context"]:
        data["前接提示" if item["contextN"] < item["n"] else "后接提示"] = item["context"]
    data["原文"] = item["quote"]
    if item["listener"]:
        data["对话对象"] = item["listener"]
    return data

