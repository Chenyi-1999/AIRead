"""Book-local character settings, not part of a voice, cast entry or manuscript.

The editor stores one versioned set per work. API-generated profiles and evidence
are untrusted drafts until the operator explicitly saves a particular character.
"""
from __future__ import annotations

from collections import defaultdict
import copy

try:
    from . import acting, story_analysis as analysis, story_performance, story_rules
    from .library import chapter_number
    from .story_provider import StoryError
except ImportError:
    import acting
    import story_analysis as analysis
    import story_performance
    import story_rules
    from library import chapter_number
    from story_provider import StoryError


ANCHOR = {"bookId", "chapterId", "rev"}
BASE = {"temperament": "", "emotion": "auto", "expression": 75, "sensitivity": 50,
        "variation": 50, "recovery": "normal", "direction": ""}
MAX_NODES = 100
MAX_LINKS = 160


def _text(value, limit, label, *, required=False):
    if (not isinstance(value, str) or len(value) > limit or required and not value.strip()
            or any(ord(c) < 32 and c not in "\r\n\t" or 0xD800 <= ord(c) <= 0xDFFF for c in value)):
        raise StoryError(f"{label}须为不超过 {limit} 字的有效文本。")
    return " ".join(value.split())


def _num(n, low=0, high=100):
    if type(n) is not int or not low <= n <= high:
        raise StoryError(f"请填写 {low} 到 {high} 之间的整数。")
    return n


def _choice(value, allowed):
    if not isinstance(value, str) or value not in allowed:
        raise StoryError("请检查情绪、恢复速度或过渡方式。")
    return value


def _keys(row, allowed):
    if not isinstance(row, dict) or set(row) - set(allowed):
        raise StoryError("人物设定包含无法识别的字段。")


def _rows(data, key, limit):
    rows = data.get(key, [])
    if not isinstance(rows, list) or len(rows) > limit:
        raise StoryError(f"这一类设定每人最多 {limit} 条。")
    return rows


def _evidence(item, order):
    if not item.get("evidence"):
        return {}
    ref = item["evidence"]
    _keys(ref, {"chapterId", "n", "digest", "contextN", "contextDigest"})
    chapter = ref.get("chapterId")
    if not isinstance(chapter, str) or chapter not in order:
        raise StoryError("原文依据不在本书内。")
    output = {"chapterId": chapter}
    for number, key in (("n", "digest"), ("contextN", "contextDigest")):
        if number == "contextN" and number not in ref and key not in ref:
            break
        stamp = _text(ref.get(key), 64, "依据标识", required=True)
        if len(stamp) != 64 or any(k not in "0123456789abcdef" for k in stamp):
            raise StoryError("原文依据标识无效。")
        output[number] = _num(ref.get(number), 1, 1000000)
        output[key] = stamp
    return {"evidence": output}


def evidence_stamp(chapter, n, line):
    return analysis.digest([chapter, n, line["id"], line["text"]])


def _matches(ref, lines):
    return all(n <= len(lines) and evidence_stamp(ref["chapterId"], n, lines[n - 1]) == ref[stamp]
               for k, stamp in (("n", "digest"), ("contextN", "contextDigest"))
               if (n := ref.get(k)))


def verify_evidence(jobs, profile, previous=None):
    """A new reference must still point to the same sentence at approval."""
    old = [row["evidence"] for row in ([previous["base"]] + previous["nodes"] + previous["links"])
           if "evidence" in row] if previous else []
    chapters = {}
    for row in [profile["base"]] + profile["nodes"] + profile["links"]:
        ref = row.get("evidence")
        if not ref:
            continue
        key = ref["chapterId"]
        if row.get("chapterId", key) != key:
            raise StoryError("章节与原文依据不一致，请重新核对人物建议。", 409)
        if ref in old:
            continue
        if key not in chapters:
            chapters[key] = jobs.state(key)["lines"]
        lines = chapters[key]
        if not _matches(ref, lines):
            raise StoryError("原文依据已变化，请重新核对人物建议。", 409)


def candidate_id(scope, name):
    # Same stable ID as the review's pending character. Saving an arc by name
    # before the first chapter is analyzed must not create a script role.
    return "story-" + analysis.digest([scope, analysis.name_key(name)])[:24]


class Book:
    """A snapshot of the catalog, cast and local settings, taken under the Studio lock."""

    def __init__(self, jobs):
        self.scope = jobs.scope
        self.token, self.profiles, self.can_undo = jobs.db.arcs(self.scope)
        state = jobs.studio.store["state"]
        self.narrator = analysis.narrator(state)["id"]
        self.people = {r["id"]: {"id": r["id"], "name": r["name"], "aliases": r.get("aliases", []),
                                  "pending": False} for r in state["roles"]}
        self.catalog = ([(key, item["name"]) for key, item in jobs.studio.book.chapters.items()]
                        if jobs.chapter else [("", state["chapter"])])
        self.order = {key: n for n, (key, _) in enumerate(self.catalog)}
        self.by_name = defaultdict(set)
        for role in self.people.values():
            for name in (role["name"], *role["aliases"]):
                self.by_name[analysis.name_key(name)].add(role["id"])
        for profile in self.profiles.values():
            if profile["pending"]:
                self._pending(profile["roleId"], profile["name"])
            for link in profile["links"]:
                if link["pending"]:
                    self._pending(link["targetId"], link["target"])
        self.playing = {}
        for profile in self.profiles.values():
            actor_id = self.effective(profile["roleId"], profile["name"], profile["pending"])
            if actor_id and actor_id != self.narrator:
                # A named preset can follow a later manually created role.
                # A profile explicitly bound to a cast ID always wins.
                if actor_id == profile["roleId"] or actor_id not in self.playing:
                    self.playing[actor_id] = profile
        self._cache = {}
        self.labels = {key: self.people[next(iter(ids))]["name"] for key, ids in self.by_name.items()
                       if len(ids) == 1 and self.narrator not in ids}

    def _pending(self, rid, name):
        key = analysis.name_key(name)
        if rid not in self.people and not self.by_name.get(key):
            self.people[rid] = {"id": rid, "name": name, "aliases": [], "pending": True}
            self.by_name[key].add(rid)

    def effective(self, rid, name, pending):
        if rid in self.people:
            return rid
        return self.resolve(name) if pending else ""

    def resolve(self, name):
        found = self.by_name.get(analysis.name_key(name))
        return next(iter(found)) if found and len(found) == 1 else ""

    def actor(self, rid, name=""):
        if not isinstance(rid, str):
            raise StoryError("人物标识无效。")
        if not rid:
            name = _text(name, 30, "人物姓名", required=True)
            key = analysis.name_key(name)
            rid = self.resolve(name)
            if not rid:
                if self.by_name.get(key) or not analysis._name_allowed(name) or name == "旁白":
                    raise StoryError("请输入原文中的确切姓名，或从列表中选择同名人物。")
                rid = candidate_id(self.scope, name)
                if rid in self.people:
                    raise StoryError("姓名与现有角色冲突，请先核对全书角色。", 409)
                return {"id": rid, "name": name, "aliases": [], "pending": True}
        if rid not in self.people or rid == self.narrator:
            raise StoryError("请选择本书中的人物，旁白不参与人物成长。", 409)
        return self.people[rid]

    def _chapter(self, row):
        key = row.get("chapterId")
        if not isinstance(key, str) or key not in self.order:
            raise StoryError("成长节点和人物关系必须使用本书目录中的章节。")
        return key

    def normalize(self, actor, profile):
        _keys(profile, ("base", "nodes", "links"))
        raw = profile.get("base")
        _keys(raw, set(BASE) | {"evidence"})
        values = dict(BASE, **raw)
        base = {"temperament": _text(values["temperament"], 120, "人物底色"),
                "direction": _text(values["direction"], 80, "表演风格"),
                "emotion": _choice(values["emotion"], ("auto", *acting.EMOTIONS)),
                "recovery": _choice(values["recovery"], ("fast", "normal", "slow")),
                **{key: _num(values[key]) for key in ("expression", "sensitivity", "variation")},
                **_evidence(raw, self.order)}
        nodes, links = [], []
        seen = set()
        for row in _rows(profile, "nodes", MAX_NODES):
            _keys(row, {"chapterId", "label", "expression", "transition", "emotion", "direction", "evidence"})
            key = self._chapter(row)
            if not key or key in seen:
                raise StoryError("同一章只能设一个成长节点。自由剧本请直接设置人物底色。")
            seen.add(key)
            nodes.append({"chapterId": key, "label": _text(row.get("label"), 32, "阶段名", required=True),
                          "expression": _num(row.get("expression")),
                          "transition": _choice(row.get("transition", "smooth"), ("step", "smooth")),
                          "emotion": _choice(row.get("emotion", "inherit"), ("inherit", "auto", *acting.EMOTIONS)),
                          "direction": _text(row.get("direction", ""), 64, "阶段读法"),
                          **_evidence(row, self.order)})
        seen.clear()
        for row in _rows(profile, "links", MAX_LINKS):
            if isinstance(row, dict) and row.get("inactive"):
                raise StoryError("有关系的对话对象已失效，请重选对象或移除这条关系。", 409)
            _keys(row, {"chapterId", "targetId", "target", "pending", "label", "delta", "emotion", "direction", "evidence"})
            key = self._chapter(row)
            target = self.actor(row.get("targetId", ""), row.get("target", ""))
            if target["id"] == actor["id"] or (target["id"], key) in seen:
                raise StoryError("不能选择自己，同一对象在同一章只能有一条关系。")
            seen.add((target["id"], key))
            links.append({"chapterId": key, "targetId": target["id"], "target": target["name"],
                          "pending": target["pending"], "label": _text(row.get("label"), 32, "关系名", required=True),
                          "delta": _num(row.get("delta", 0), -100),
                          "emotion": _choice(row.get("emotion", "inherit"), ("inherit", "auto", *acting.EMOTIONS)),
                          "direction": _text(row.get("direction", ""), 64, "对话读法"),
                          **_evidence(row, self.order)})
        return {"roleId": actor["id"], "name": actor["name"], "pending": actor["pending"], "base": base,
                "nodes": sorted(nodes, key=lambda row: self.order[row["chapterId"]]),
                "links": sorted(links, key=lambda row: (self.order[row["chapterId"]], row["target"]))}

    def summary(self):
        return {"token": self.token, "count": len(self.playing), "canUndo": self.can_undo}

    def public(self):
        profiles = []
        for rid, raw in self.profiles.items():
            item = copy.deepcopy(raw)
            new_id = self.effective(rid, raw["name"], raw["pending"])
            person = self.people.get(new_id)
            item["storedId"] = rid
            item["inactive"] = not new_id or self.playing.get(new_id) is not raw
            if not item["inactive"]:
                item.update(roleId=new_id, name=person["name"], pending=person["pending"])
            for rel in item["links"]:
                tid = self.effective(rel["targetId"], rel["target"], rel["pending"])
                if tid and tid not in (self.narrator, new_id):
                    rel.update(targetId=tid, target=self.people[tid]["name"], pending=self.people[tid]["pending"])
                else:
                    # Never re-bind a deleted cast member by name alone. The
                    # editor must ask which new person, if any, to use here.
                    rel["inactive"] = True
            profiles.append(item)
        return {**self.summary(), "profiles": profiles, "defaults": BASE,
                "people": [p for p in self.people.values() if p["id"] != self.narrator],
                "chapters": [{"id": k, "name": title, "chapterNumber": chapter_number(k, title)}
                             for k, title in self.catalog]}

    def validate_token(self, payload, key="token"):
        if payload.get(key, "") != self.token:
            raise StoryError("本书人物设定已变化，请刷新后再核对，未覆盖原稿。", 409)

    def at(self, chapter, rid):
        if rid not in self.playing or chapter not in self.order:
            return None
        if (chapter, rid) not in self._cache:
            self._cache[chapter, rid] = story_performance.stage(self, self.playing[rid], chapter)
        return self._cache[chapter, rid]

    def apply(self, chapter, rows, scenes, *, state=None):
        if self.playing:
            # Named presets can precede the first cast entry. Recognise a clear
            # direct address even in an analysis made before adding that preset.
            for row in rows:
                if row.get("target") or not row.get("speaker") or row.get("listenerCorrected"):
                    continue
                source = row.get("original") or (state["lines"][row["n"] - 1] if state else {})
                listener = story_rules._vocative(source.get("text", ""), self.labels)
                if listener and self.resolve(listener) != self.resolve(row["speaker"]):
                    row["target"] = listener
            story_performance.adjust(self, chapter, rows, scenes)

    def recast(self, chapter, row, edit, names, scenes):
        """Re-evaluate a manual speaker or listener correction from raw analysis."""
        speaker = edit.get("role", row["speakerId"])
        if speaker == row["speakerId"] and "listenerId" not in edit:
            return row
        if not isinstance(speaker, str) or speaker and speaker not in names:
            raise StoryError("请为本句选择本书中的说话人。")
        item = dict(row, speakerId=speaker, speaker=names.get(speaker, ""))
        arc = item.pop("arc", None)
        if arc:
            item.update(emotion=arc["sourceEmotion"], intensity=arc["sourceIntensity"],
                        direction=arc["sourceDirection"])
        if "listenerId" in edit:
            other = edit["listenerId"]
            if not isinstance(other, str) or other and (
                    other == self.narrator or other == speaker or other not in names):
                raise StoryError("对话对象须为本书中的其他人物，或选择未指定。")
            item["target"] = names.get(other, "")
            item["listenerId"] = other
        elif speaker and (speaker == self.resolve(item.get("target", "")) or
                          analysis.name_key(item.get("target", "")) == analysis.name_key(item["speaker"])):
            # A former listener reassigned as speaker does not address themself.
            item.update(target="", listenerId="")
        if self.playing:
            story_performance.adjust(self, chapter, [item], scenes)
        return item


def trial(jobs, payload):
    """Use the same acting pass on a synthetic mood, without text or persistence."""
    with jobs.studio.lock:
        jobs.check_target(payload, idle=False)
        _keys(payload, ANCHOR | {"roleId", "name", "profile", "at", "targetId", "target",
                                 "emotion", "intensity", "token"})
        book = Book(jobs)
        book.validate_token(payload)
        actor = book.actor(payload.get("roleId", ""), payload.get("name", ""))
        item = book.normalize(actor, payload.get("profile"))
        selected = payload.get("at")
        if not isinstance(selected, str) or selected not in book.order:
            raise StoryError("请选择要试算的章节。")
        if actor["pending"]:
            book._pending(actor["id"], actor["name"])
        book.playing[actor["id"]] = item
        for link in item["links"]:
            if link["pending"]:
                book._pending(link["targetId"], link["target"])
        listener = ""
        if payload.get("targetId") or payload.get("target"):
            other = book.actor(payload.get("targetId", ""), payload.get("target", ""))
            if other["id"] == actor["id"] or other["id"] not in book.people:
                raise StoryError("试算请选择关系中的其他人物。")
            listener = other["name"]
        mood = _choice(payload.get("emotion"), ("auto", *acting.EMOTIONS))
        power = _num(payload.get("intensity"))
        if mood == "auto":
            power = 0
        positions = {0, book.order[selected], len(book.catalog) - 1}
        if len(positions) < 3:
            positions.add(len(book.catalog) // 2)
        results = []
        for pos in sorted(positions):
            key = book.catalog[pos][0]
            sample = {"n": 1, "speaker": actor["name"], "target": listener, "emotion": mood,
                      "intensity": power, "direction": "", "delivery": "plain"}
            book.apply(key, [sample], [{"kind": "present", "first": 1, "last": 1}])
            if "arc" not in sample:
                raise StoryError("作品中有同名或别名冲突，请先核对人物。", 409)
            title = book.catalog[pos][1]
            results.append({"chapterId": key, "ordinal": pos + 1, "title": title,
                            "chapterNumber": chapter_number(key, title), "emotion": sample["emotion"],
                            "intensity": sample["intensity"], "limit": sample["arc"]["limit"],
                            "direction": sample["direction"]})
        return {"examples": results}


def proof(jobs, payload):
    """Read the exact cited line on demand. The arc table never stores quotations."""
    with jobs.studio.lock:
        jobs.check_target(payload, idle=False)
        _keys(payload, ANCHOR | {"evidence"})
        ref = _evidence({"evidence": payload.get("evidence")}, Book(jobs).order).get("evidence")
        if not ref:
            raise StoryError("请选择一条原文依据。")
        key, n = ref["chapterId"], ref["n"]
        state = jobs.state(key)
        if not _matches(ref, state["lines"]):
            raise StoryError("这处原文已修改，不能再用旧序号定位。", 409)
        numbers = sorted({n, ref.get("contextN", n)})
        return {"title": state["chapter"], "n": n, "numbers": numbers,
                "quote": " ".join(state["lines"][i - 1]["text"] for i in numbers)}


def edit(jobs, payload):
    """Read the book or explicitly save/reset one character. No external calls."""
    with jobs.studio.lock:
        mutate = "action" in payload
        jobs.check_target(payload, idle=mutate)
        book = Book(jobs)
        if not mutate:
            _keys(payload, ANCHOR)
            return book.public()
        if payload.get("confirmed") is not True or "token" not in payload:
            raise StoryError("请先核对并明确确认本次人物设定。")
        book.validate_token(payload)
        action = payload["action"]
        fields = ANCHOR | {"token", "action", "confirmed"}
        if action == "undo":
            _keys(payload, fields)
            jobs.db.save_arcs(book.scope, book.token, {}, undo=True)
            return Book(jobs).public()
        if action == "reset":
            _keys(payload, fields | {"roleId"})
            rid = payload.get("roleId")
            if not isinstance(rid, str) or rid not in book.profiles:
                raise StoryError("找不到要重置的人物设定。", 409)
            del book.profiles[rid]
        elif action == "save":
            _keys(payload, fields | {"roleId", "name", "profile"})
            actor = book.actor(payload.get("roleId", ""), payload.get("name", ""))
            rid = actor["id"]
            item = book.normalize(actor, payload.get("profile"))
            old = book.playing.get(rid)
            verify_evidence(jobs, item, old)
            if old == item:
                return {**book.public(), "savedId": rid}
            if old and old["roleId"] != rid:
                del book.profiles[old["roleId"]]
            book.profiles[rid] = item
            if len(book.profiles) > 1024:
                raise StoryError("本书人物设定已达上限，请先整理已停用的设定。", 413)
        else:
            raise StoryError("未知的人物设定操作。")
        jobs.db.save_arcs(book.scope, book.token, book.profiles)
        return {**Book(jobs).public(), "savedId": rid if action == "save" else ""}

