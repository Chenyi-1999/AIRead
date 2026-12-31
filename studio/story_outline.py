"""Search the latest verified analysis of each chapter, without another model call.

The book index contains scene summaries and ordinal performance marks only.
To show a quote we re-read that chapter and verify the manuscript digest. A
different text can never be presented as evidence for an earlier analysis.
"""
from __future__ import annotations

from collections import Counter, defaultdict
import re

try:
    from . import acting, story_arcs
    from .library import chapter_lines
    from .story_analysis import SCENES, digest, manuscript_digest, name_key, source_digest
    from .story_provider import StoryError
except ImportError:
    import acting
    import story_arcs
    from library import chapter_lines
    from story_analysis import SCENES, digest, manuscript_digest, name_key, source_digest
    from story_provider import StoryError


ARC_WINDOW = 8


def project(result):
    people, marks, listeners = {}, [], {}
    for n, line in enumerate(result["lines"], 1):
        # Preserve the name at analysis time, even if a role is renamed later.
        speaker = line["speaker"]
        rank = people.setdefault(speaker, len(people))
        marks.append([rank, line["emotion"], line["intensity"], int(line["review"])])
        # Keep a sparse label, never an extra copy of the line or its notes.
        if speaker and line.get("target") and line["target"] != speaker:
            listeners[str(n)] = line["target"]
    return {"people": list(people), "marks": marks, "scenes": result["scenes"], "listeners": listeners}


def _query(payload):
    if set(payload) - {"bookId", "chapterId", "rev", "person", "kind", "emotion", "issues",
                       "q", "offset", "limit", "snapshot", "view", "peer", "includeReplies", "arcOffset"}:
        raise StoryError("情节检索参数无效。")
    for key, limit in (("q", 120), ("person", 80), ("peer", 80), ("kind", 20), ("emotion", 20), ("snapshot", 64)):
        value = payload.get(key, "")
        if not isinstance(value, str) or len(value) > limit or any(ord(c) < 32 for c in value):
            raise StoryError("请缩短检索词并核对筛选条件。")
    if payload.get("kind") and payload["kind"] not in SCENES:
        raise StoryError("未知场景类别。")
    if payload.get("emotion") and payload["emotion"] not in ("auto", *acting.EMOTIONS):
        raise StoryError("请选择有效的情绪。")
    if type(payload.get("issues", False)) is not bool:
        raise StoryError("请核对疑点筛选开关。")
    peer, person = name_key(payload.get("peer", "")), name_key(payload.get("person", ""))
    if (type(payload.get("includeReplies", False)) is not bool or (payload.get("includeReplies") and not peer)
            or peer and (not person or peer == person)):
        raise StoryError("请先选择人物，再选择另一位对话对象。")
    if "arcOffset" in payload and (type(payload["arcOffset"]) is not int or payload["arcOffset"] < 0):
        raise StoryError("章节定位位置无效。")
    if payload.get("view", "scenes") not in ("scenes", "lines"):
        raise StoryError("请选择按场景或逐句查看。")
    offset, limit = payload.get("offset", 0), payload.get("limit", 24)
    if type(offset) is not int or type(limit) is not int or offset < 0 or not 1 <= limit <= 50:
        raise StoryError("页码或每页场次数量无效。")
    return offset, limit


class _Selection:
    def __init__(self, payload):
        self.offset, self.limit = _query(payload)
        self.person = name_key(payload.get("person", ""))
        self.peer = name_key(payload.get("peer", ""))
        self.replies = payload.get("includeReplies", False)
        self.partners = defaultdict(Counter)
        self.arc_offset = payload.get("arcOffset")
        self.arc = []
        self.needle = payload.get("q", "").strip().casefold()
        self.kind = payload.get("kind")
        self.emotion = payload.get("emotion")
        self.issues = payload.get("issues", False)
        self.by_line = payload.get("view") == "lines"
        self.hits = {}
        self.people = Counter()
        self.appearances = Counter()
        self.emotions = Counter()
        self.items = []
        self.scenes = self.matched_scenes = self.total = self.chapters = self.lines = 0

    def scan(self, key, index, meta, book):
        labels = book["people"]
        canonical = [name_key(name) for name in labels]
        ranks = {i for i, name in enumerate(canonical)
                 if not self.person or name == self.person or self.replies and name == self.peer}
        marks = book["marks"]
        directed = self._dialogue(book, canonical) if self.person else None
        self.scenes += len(book["scenes"])
        frequency = Counter(mark[0] for mark in marks)
        for i, amount in frequency.items():
            if labels[i]:
                self.people[labels[i]] += amount
                self.appearances[labels[i]] += 1
        if not ranks:
            return
        chapter_hit = not self.needle or self.needle in meta["title"].casefold()
        if self.by_line and not chapter_hit:
            speaker_hits = {rank for rank in ranks if self.needle in labels[rank].casefold()}
            text_hits = self.hits.get(key)
        found = False
        peak, chapter_lines, first_hit = None, 0, self.total
        for scene_index, scene in enumerate(book["scenes"]):
            if self.kind and self.kind != scene["kind"]:
                continue
            start, end = scene["first"], scene["last"]
            names = Counter()
            eligible = []
            for n in range(start, end + 1):
                rank, emotion, strength, issue = marks[n - 1]
                if labels[rank]:
                    names[labels[rank]] += 1
                if rank not in ranks or self.issues and not issue:
                    continue
                if self.peer and n not in directed:
                    continue
                if self.by_line and not chapter_hit and rank not in speaker_hits:
                    if not text_hits or not text_hits[n - 1]:
                        continue
                eligible.append((n, emotion, strength, issue))
            if not eligible:
                continue
            if not self.by_line and not chapter_hit and self.needle not in " ".join(
                    [scene["title"], scene["summary"], *names]).casefold():
                continue
            # The mood distribution stays available when narrowing to one mood.
            self.emotions.update(entry[1] for entry in eligible)
            if self.emotion:
                eligible = [entry for entry in eligible if entry[1] == self.emotion]
            if not eligible:
                continue
            self.matched_scenes += 1
            found = True
            self.lines += len(eligible)
            prior = self.total
            self.total = self.lines if self.by_line else self.matched_scenes
            if self.person:
                chapter_lines += len(eligible)
                # Exactly the same tie break as the scene's featured line.
                position, entry = max(enumerate(eligible), key=lambda pair: pair[1][2])
                if peak is None or peak["intensity"] < entry[2]:
                    peak = {"n": entry[0], "emotion": entry[1], "intensity": entry[2],
                            "speaker": labels[marks[entry[0] - 1][0]], "review": bool(entry[3]),
                            "offset": prior + position if self.by_line else prior}
            if self.total <= self.offset or prior >= self.offset + self.limit:
                continue
            if self.by_line:
                # A scene with several turns by the same person may span pages.
                choices = eligible[max(0, self.offset - prior):self.offset + self.limit - prior]
            else:
                by_n = {entry[0]: entry for entry in eligible}
                first = next((n for n in scene["evidence"] if n in by_n), eligible[0][0])
                choices = [max(eligible, key=lambda item: item[2]) if self.person or self.emotion else by_n[first]]
            common = {
                "chapterId": key or None, "ordinal": index, "chapter": meta["title"],
                "proposalId": meta["id"], "method": meta["method"], "model": meta["model"],
                "sceneIndex": scene_index, "scene": scene,
                "speakers": [{"name": name, "lines": amount} for name, amount in names.most_common(6)],
                "matched": len(eligible), "issues": sum(entry[3] for entry in eligible),
            }
            self.items.extend(dict(common, focus=entry[0]) for entry in choices)
        self.chapters += int(found)
        if peak is not None:
            if self.arc_offset is None and first_hit <= self.offset < self.total:
                self.arc_offset = len(self.arc) // ARC_WINDOW * ARC_WINDOW
            self.arc.append(dict(peak, ordinal=index, chapter=meta["title"], lines=chapter_lines))

    def _dialogue(self, book, canonical):
        """Count only named links in the analysis. Adjacency isn't a reply."""
        directed = set()
        for ordinal, target in book.get("listeners", {}).items():
            n = int(ordinal)
            if not 1 <= n <= len(book["marks"]):
                raise ValueError("invalid listener ordinal")
            rank = book["marks"][n - 1][0]
            actor, listener = canonical[rank], name_key(target)
            if not actor or not listener or actor == listener:
                continue
            if actor == self.person:
                self.partners[target]["outgoing"] += 1
                if self.peer == listener:
                    directed.add(n)
            elif listener == self.person:
                self.partners[book["people"][rank]]["incoming"] += 1
                if self.replies and self.peer == actor:
                    directed.add(n)
        return directed

    def response(self, book_id, snapshot, count):
        ranked = self.people.most_common(512)
        partners = sorted(self.partners.items(), key=lambda item: -sum(item[1].values()))
        start = min(self.arc_offset or 0, max(0, (len(self.arc) - 1) // ARC_WINDOW * ARC_WINDOW))
        return {"bookId": book_id, "snapshot": snapshot, "total": self.total,
                "peers": [{"name": name, "incoming": hits["incoming"], "outgoing": hits["outgoing"]}
                          for name, hits in partners[:512]],
                "arc": {"offset": start, "limit": ARC_WINDOW, "total": len(self.arc),
                        "items": self.arc[start:start + ARC_WINDOW]},
                "view": "lines" if self.by_line else "scenes", "matchedScenes": self.matched_scenes,
                "analyzed": count, "scenes": self.scenes, "chapters": self.chapters, "lines": self.lines,
                "offset": self.offset, "limit": self.limit, "hasMore": self.offset + self.limit < self.total,
                "items": self.items, "emotions": dict(self.emotions), "speakerCount": len(self.people),
                "people": [{"name": name, "lines": n, "chapters": self.appearances[name]} for name, n in ranked]}



def _address_context(key, chapter, roles, exclusions, result, arcs):
    """Recover an unopened source only when it can add a missing vocative.

    Use captured immutable inputs, never enter the Studio lock or open a
    chapter on disk from the middle of the outline's read transaction.
    """
    if "lines" not in chapter:
        if not arcs.playing or not any(not row.get("target") and arcs.resolve(row["speaker"]) in arcs.playing
                                       for row in result["lines"]):
            return None
        if not any(name_key(hit[1]) in arcs.labels for hit in
                   re.finditer(r"(?<![\w·])([\w·]{1,20})[，,！!]", chapter["text"])):
            return None
    lines, _ = chapter_lines(key, chapter, roles, exclusions)
    return {"chapter": chapter["name"], "lines": lines}


def _stale(state, meta):
    return (manuscript_digest(state) != meta["manuscript"] if meta.get("manuscript")
            else source_digest(state) != meta["source"])


def _snapshot(keys, meta, token=""):
    values = [(key, meta[key]["id"]) for key in keys if key in meta]
    return digest([token, values] if token else values)


def _line_search(jobs, payload, scope, keys, selection, token):
    """Verify each source outside SQLite locks. Retain one matching byte per row,
    never a searchable copy of the book. The caller verifies the same version
    set is still current before counting results.
    """
    meta = jobs.db.latest_chapters(scope)
    snapshot = _snapshot(keys, meta, token)
    if payload.get("snapshot") and payload["snapshot"] != snapshot:
        raise StoryError("本书刚有新的分析记录，请刷新全书情节。", 409)
    for key in keys:
        if key not in meta or selection.needle in meta[key]["title"].casefold():
            continue
        with jobs.studio.lock:
            jobs.check_target(payload, idle=False)
            state = jobs.state(key)
        if not _stale(state, meta[key]):
            selection.hits[key] = bytes(selection.needle in r["text"].casefold() for r in state["lines"])
    return snapshot


def explore(jobs, payload):
    """Search latest summaries only. No mutation and no provider access."""
    studio = jobs.studio
    with studio.lock:
        jobs.check_target(payload, idle=False)
        selection = _Selection(payload)
        keys = list(studio.book.chapters) if jobs.chapter else [""]
        scope = jobs.scope
        arcs = story_arcs.Book(jobs)
        refs = jobs.refs.get("chapters", {})
        # Studio saves by replacing these states. Hold references only, never
        # call back into Studio while an outline transaction is open.
        library = studio.store.get("library", {})
        manifest = studio.book.chapters if jobs.chapter else {}
        roles, exclusions = library.get("roles", ()), library.get("storySplitExceptions", {})
        states = {k: v["state"] for k, v in library.get("chapters", {}).items()}
        states[jobs.chapter] = studio.store["state"]
    # Never take the Studio lock during a SQLite read transaction. A save in
    # another window may hold the Studio lock while waiting to commit.
    try:
        expected = payload.get("snapshot")
        if selection.by_line and selection.needle:
            expected = _line_search(jobs, payload, scope, keys, selection, arcs.token)
        with jobs.db.outline_reader(scope) as (summaries, read):
            snapshot = _snapshot(keys, summaries, arcs.token)
            if expected and expected != snapshot:
                raise StoryError("本书刚有新的分析记录，请刷新全书情节。", 409)

            def performed(key):
                result = read(key, full=True)
                ref = refs.get(key, {})
                if not arcs.token and not ref.get("listeners") and not ref.get("speakers"):
                    return result
                saved = states.get(key)
                if saved is None and key in manifest:
                    saved = _address_context(key, manifest[key], roles, exclusions, result, arcs)
                if saved and (len(saved["lines"]) != len(result["lines"])
                              or manuscript_digest(saved) != summaries[key].get("manuscript")):
                    saved = None
                checked = set(ref.get("checked", [])) if ref.get("id") == summaries[key]["id"] else set()
                if saved:
                    for row, line in zip(result["lines"], saved["lines"]):
                        if row["n"] in checked or line.get("storyLocked"):
                            row.update(applied=True, emotion=line.get("emotion", "auto"),
                                       intensity=line.get("intensity", 0), direction=line.get("direction", ""))
                        if row["n"] in checked and str(row["n"]) in ref.get("listeners", {}):
                            row.update(target=ref["listeners"][str(row["n"])], listenerCorrected=True)
                        if row["n"] in checked and str(row["n"]) in ref.get("speakers", {}):
                            row["speaker"] = ref["speakers"][str(row["n"])]
                arcs.apply(key, result["lines"], result["scenes"], state=saved)
                return result

            for index, key in enumerate(keys, 1):
                if key in summaries:
                    projection = read(key)
                    # Older books have a scene index without listener
                    # labels. Derive them only when asked, with no migration.
                    if (selection.person and "listeners" not in projection or refs.get(key, {}).get("listeners") or
                            refs.get(key, {}).get("speakers") or
                            arcs.token and (key in refs or any(arcs.resolve(name) in arcs.playing
                                                               for name in projection["people"]))):
                        projection = project(performed(key))
                    selection.scan(key, index, summaries[key], projection)
            last = None
            for item in selection.items:
                key = item["chapterId"] or ""
                if last != key:
                    result = performed(key)
                    last = key
                row = result["lines"][item["focus"] - 1]
                item["cue"] = {k: row.get(k, "") for k in
                               ("speaker", "target", "intent", "inner", "emotion", "intensity",
                                "direction", "review", "warning")}
    except StoryError:
        raise
    except (KeyError, IndexError, TypeError, AttributeError, ValueError):
        raise StoryError("章节的情节索引不完整，请保留原书并重新分析对应章节。", 409) from None
    last = None
    for item in selection.items:
        key = item["chapterId"] or ""
        if last != key:
            with studio.lock:
                jobs.check_target(payload, idle=False)
                state = jobs.state(key)
            meta = summaries[key]
            stale = _stale(state, meta)
            last = key
        item["stale"] = stale
        if not stale:
            text = state["lines"][item["focus"] - 1]["text"]
            item["quote"] = text if selection.by_line else text[:200] + ("…" if len(text) > 200 else "")
    with studio.lock:
        jobs.check_target(payload, idle=False)
        if jobs.db.arcs(scope)[0] != arcs.token:
            raise StoryError("人物设定已更新，请刷新全书情节。", 409)
        return selection.response(jobs.book_id, snapshot, len(summaries))
