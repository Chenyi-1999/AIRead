"""Map verified story annotations back onto lines with an explicit, reversible edit.

No provider field can set an original sentence, line identifier, existing
voice, book title, model, path or approval. Only selected acting fields change.
"""
from __future__ import annotations

from collections import defaultdict
import copy
import time

try:
    from . import acting, prosody, story_arcs, story_drafts
    from .story_analysis import digest, name_key, narrator, source_digest, manuscript_digest, performance_digests
    from .story_jobs import _accepted
    from .story_provider import StoryError
except ImportError:
    import acting
    import story_arcs
    import story_drafts
    import prosody
    from story_analysis import digest, name_key, narrator, source_digest, manuscript_digest, performance_digests
    from story_jobs import _accepted
    from story_provider import StoryError


_EDIT = {"role", "direction", "delivery", "emotion", "intensity"}
_PALETTE = ("#287F73", "#8261B9", "#BD6847", "#396FAA", "#AA516C", "#827132", "#597E43")
_MAX_EDIT_LINES = 50000


def _new_role(scope, name, info):
    # Stable within a book. No voice or role is copied from another work.
    identity = digest([scope, name_key(name)])
    return {"id": "story-" + identity[:24], "name": name,
            "gender": info.get("gender", ""), "voice": info.get("voice") or "自然清晰，咬字准确，保持稳定的音色。",
            "traits": info.get("traits", ""), "seed": int(identity[:7], 16),
            "color": _PALETTE[int(identity[7:9], 16) % len(_PALETTE)],
            "speed": 1.0, "gain": 0, "pause": 240}


def _role_map(roles):
    known = defaultdict(set)
    for role in roles:
        for label in (role["name"], *role.get("aliases", ())):
            known[name_key(label)].add(role["id"])
    return known


def _review(scope, state, meta, result, ref):
    current = source_digest(state)
    snapshots = result.get("performances", ())
    comparable = len(snapshots) == len(state["lines"]) and meta.get("manuscript") == manuscript_digest(state)
    identical = current == ref.get("source", meta["source"])
    if not (identical or comparable) or len(result["lines"]) != len(state["lines"]):
        return {"stale": True, "meta": meta, "lines": [], "scenes": [], "characters": []}
    now = performance_digests(state) if comparable else ()
    known = _role_map(state["roles"])
    existing_ids = {r["id"] for r in state["roles"]}
    profiles = {name_key(r["name"]): r for r in result["characters"]}
    voice = narrator(state)
    checked = set(ref.get("checked", []))
    proposed, lines, counts = {}, [], defaultdict(int)
    for index, (line, item) in enumerate(zip(state["lines"], result["lines"])):
        row = dict(item)
        applied = row["n"] in checked
        corrected = applied and str(row["n"]) in ref.get("speakers", {})
        if corrected:
            row.update(sourceSpeaker=row["speaker"], speaker=ref["speakers"][str(row["n"])])
        if applied and str(row["n"]) in ref.get("listeners", {}):
            row.update(target=ref["listeners"][str(row["n"])], listenerCorrected=True)
        edited = bool(comparable and not applied and snapshots[index] != now[index])
        key = name_key(row["speaker"])
        ids = known.get(key) or set()
        speaker_id = next(iter(ids)) if len(ids) == 1 else ""
        prior_id = result.get("knownRoles", {}).get(key)
        if corrected:
            speaker_id = line["role"]
        elif prior_id and prior_id != speaker_id:
            speaker_id = ""
            row.update(review=True, warning="原角色已更名或被移除，请重新指定")
        elif not speaker_id and key and not ids:
            profile = _new_role(scope, row["speaker"], profiles.get(key, {}))
            if profile["id"] not in existing_ids:
                speaker_id = profile["id"]
                proposed[speaker_id] = profile
        changed_assignment = line["role"] != voice["id"] and line["role"] != speaker_id
        if changed_assignment and not row["warning"]:
            row.update(review=True, warning="与原台本说话人不同")
        if not speaker_id:
            row.update(review=True, warning=row["warning"] or "请指定说话人")
        protected = (edited or bool(line.get("direction", "").strip()) or line.get("delivery", "auto") != "auto"
                     or line.get("emotion", "auto") != "auto")
        locked = bool(line.get("storyLocked")) or not any(c.isalnum() for c in line["text"])
        if edited and not row["warning"] and not locked:
            row["warning"] = "分析后手动改过本句，默认保留现在的演绎"
        safe = not (row["review"] or applied or protected or locked)
        row.update(speakerId=speaker_id, original=line, protected=protected, locked=locked,
                   applied=applied, suggested=safe, edited=edited)
        lines.append(row)
        if speaker_id and not applied:
            counts[speaker_id] += 1
    return {"meta": meta, "stale": False, "lines": lines, "scenes": result["scenes"],
            "editedCount": sum(row["edited"] for row in lines),
            "characters": [dict(r, lineCount=counts[r["id"]]) for r in proposed.values() if counts[r["id"]]],
            "suggestedCount": sum(row["suggested"] for row in lines),
            "appliedCount": len(checked), "lockedCount": sum(row["locked"] for row in lines),
            "pendingCount": sum(row["review"] and not row["locked"] and not row["applied"] for row in lines)}


def _manuscript(lines):
    return [(row["id"], row["text"]) for row in lines]


def _edit_line(source, suggestion, selection, allowed):
    """Only a human selection can override a suggestion. Locks are absolute."""
    if not isinstance(selection, dict) or set(selection) - (_EDIT | {"n", "keep", "listenerId"}):
        raise StoryError("仅可调整说话人、演绎和情绪。")
    if suggestion["locked"] or suggestion["applied"]:
        raise StoryError(f"第 {suggestion['n']} 句已锁定或已校对，请重新读取。", 409)
    if type(selection.get("keep", False)) is not bool:
        raise StoryError("保留原句选项无效。")
    if selection.get("keep"):
        return dict(source)
    role = selection.get("role", suggestion["speakerId"])
    if not isinstance(role, str) or role not in allowed:
        raise StoryError(f"请先为第 {suggestion['n']} 句指定说话人。")
    direction = selection.get("direction", suggestion["direction"])
    if (not isinstance(direction, str) or len(direction) > 300 or "\x00" in direction):
        raise StoryError("演绎指令不能超过 300 字。")
    mode = selection.get("delivery", suggestion["delivery"])
    if not isinstance(mode, str) or mode not in prosody.DELIVERIES:
        raise StoryError("无效的演绎节奏。")
    feeling = {"emotion": selection.get("emotion", suggestion["emotion"]),
               "intensity": selection.get("intensity", suggestion["intensity"])}
    try:
        emotion = acting.fields(feeling)
    except ValueError as error:
        raise StoryError(str(error)) from None
    line = {k: v for k, v in source.items() if k not in _EDIT}
    line.update(role=role, direction=direction, **emotion)
    if mode != "auto" or "delivery" in source:
        line["delivery"] = mode
    return line


class StoryReview:
    def __init__(self, jobs, validate_state, role_limit):
        self.jobs = jobs
        self.studio = jobs.studio
        self.validate = validate_state
        self.role_limit = role_limit

    def read(self, chapter=None, proposal_id=None):
        with self.studio.lock:
            jobs = self.jobs
            key = jobs.chapter if chapter is None else chapter
            state = jobs.state(key)
            if proposal_id is not None and (not isinstance(proposal_id, str) or not 1 <= len(proposal_id) <= 80):
                raise StoryError("请指定有效的制本版本。")
            versions = jobs.db.versions(jobs.scope, key)
            # Bind a default read to the exact listing obtained above, even
            # if another chapter completes in the middle of a read.
            latest = versions[0]["id"] if versions else None
            proposal = jobs.db.proposal(jobs.scope, key, proposal_id or latest) if latest else None
            if proposal_id and not proposal:
                raise StoryError("本书这一章没有对应的分析版本。", 404)
            if proposal and proposal_id and not any(row["id"] == proposal_id for row in versions):
                versions.append(proposal[0])
            basic = {"bookId": jobs.book_id, "chapterId": key or None, "rev": state["rev"],
                     "versions": versions, "latestId": latest,
                     "available": bool(proposal), "title": state["chapter"],
                     "roles": [{"id": role["id"], "name": role["name"]} for role in state["roles"]]}
            if not proposal:
                return basic
            meta, data = proposal
            report = dict(basic, **_review(jobs.scope, state, meta, data, _accepted(jobs.refs, key, meta)))
            if not report["stale"]:
                arcs = story_arcs.Book(jobs)
                self._perform(arcs, key, report)
                token, rows = jobs.db.draft(jobs.scope, key, meta["id"])
                report["draft"] = story_drafts.restore(report, token, rows)
            return report

    @staticmethod
    def _perform(arcs, key, report):
        report["arcToken"] = arcs.token
        report["listeners"] = [r for r in arcs.people.values() if r["id"] != arcs.narrator]
        report["narratorId"] = arcs.narrator
        arcs.apply(key, report["lines"], report["scenes"])

    def recast(self, payload):
        """Preview corrections without writing a draft or applying suggestions."""
        with self.studio.lock:
            jobs = self.jobs
            jobs.check_target(payload, idle=False)
            if set(payload) != story_arcs.ANCHOR | {"proposalId", "reviewChapterId", "rows", "arcToken"}:
                raise StoryError("请指定候选版本和需要重算的台词。")
            key, changes = payload["reviewChapterId"], payload["rows"]
            if (not isinstance(changes, list) or not 1 <= len(changes) <= 256
                    or not isinstance(payload["proposalId"], str)
                    or not (isinstance(key, str) and key if jobs.chapter else key is None)):
                raise StoryError("请选择本书中的章节，一次最多重算 256 句。")
            arcs = story_arcs.Book(jobs)
            arcs.validate_token(payload, "arcToken")
            report = self.read(key, payload["proposalId"])
            if report.get("stale") or not report["available"]:
                raise StoryError("台词已修改，请刷新后重试。", 409)
            names = story_drafts.names(report)
            output = []
            for change in changes:
                story_arcs._keys(change, {"n", "role", "listenerId"})
                n = story_arcs._num(change.get("n"), 1, len(report["lines"]))
                original = report["lines"][n - 1]
                if original["locked"] or original["applied"]:
                    raise StoryError("该句已锁定或已校对。", 409)
                item = arcs.recast(key or "", original, change, names, report["scenes"])
                output.append({k: item.get(k) for k in
                               ("n", "speakerId", "target", "emotion", "intensity", "direction", "arc")})
            return {"rows": output, "arcToken": arcs.token}

    def save_draft(self, payload):
        """Never mutate studio.json, register a voice, edit the script or contact a provider."""
        with self.studio.lock:
            jobs = self.jobs
            jobs.check_target(payload, idle=False)
            if set(payload) != {"bookId", "chapterId", "rev", "reviewChapterId", "proposalId", "token", "rows"}:
                raise StoryError("请提供要保存的校对版本与修改。")
            key = payload["reviewChapterId"]
            proposal, expected = payload["proposalId"], payload["token"]
            if ((not jobs.chapter and key is not None) or (jobs.chapter and (not isinstance(key, str) or not key))
                    or not isinstance(proposal, str) or not 1 <= len(proposal) <= 80
                    or expected is not None and (not isinstance(expected, str) or len(expected) != 32)):
                raise StoryError("校对草稿需要有效的章节和候选版本。")
            report = self.read(key, proposal)
            if report.get("stale") or not report["available"]:
                raise StoryError("台词已变化，请重新分析。未覆盖之前的草稿。", 409)
            changes = story_drafts.prepare(report, payload["rows"])
            token = jobs.db.save_draft(jobs.scope, key or "", proposal, expected, changes)
            return {"proposalId": proposal, "token": token, "count": len(changes)}

    def _check(self, payload):
        self.jobs.check_target(payload)
        if any(job["status"] in ("queued", "running") for job in self.studio.store["jobs"]):
            raise StoryError("请等本次配音或试听完成后再修改台本。", 409)

    def _inspect(self, item, statuses, refs, lookup, arcs):
        jobs = self.jobs
        if (not isinstance(item, dict) or "chapterId" not in item or
                set(item) - {"chapterId", "proposalId", "latestId", "rows", "draftToken"}):
            raise StoryError("请指定章节和对应的候选台本。")
        key = "" if item["chapterId"] is None else item["chapterId"]
        if (not isinstance(key, str) or key not in statuses or not isinstance(item.get("proposalId"), str) or
                not 1 <= len(item["proposalId"]) <= 80 or
                statuses[key]["id"] != item.get("latestId", item["proposalId"])):
            raise StoryError("候选台本已更新，请重新核对。", 409)
        if statuses[key]["id"] != item["proposalId"] and "rows" not in item:
            raise StoryError("历史版本请先核对并选定台词，不能整批自动覆盖。", 409)
        snapshot = jobs.state(key)
        meta, data, token, draft = lookup(key, item["proposalId"])
        ref = _accepted(refs, key, meta)
        reviewed = _review(jobs.scope, snapshot, meta, data, ref)
        if not reviewed["stale"]:
            self._perform(arcs, key, reviewed)
        reserved = {change["n"] for change in draft}
        return key, snapshot, meta, ref, reviewed, token, reserved

    def preview(self, payload):
        """Show only counts and additions from the exact versions to be adopted."""
        with self.studio.lock:
            self._check(payload)
            items = payload.get("items")
            if not isinstance(items, list) or not 1 <= len(items) <= 250:
                raise StoryError("一次请预览 1 至 250 章。")
            jobs, rows, seen, total = self.jobs, [], set(), 0
            arcs = story_arcs.Book(jobs)
            if "arcToken" in payload:
                arcs.validate_token(payload, "arcToken")
            statuses = jobs.db.latest_chapters(jobs.scope)
            refs = jobs.refs
            with jobs.db.review_reader(jobs.scope) as lookup:
                for item in items:
                    if not isinstance(item, dict) or set(item) != {"chapterId", "proposalId"}:
                        raise StoryError("批量预览只接受章节与最新分析版本。")
                    key, snapshot, meta, _, report, token, reserved = self._inspect(item, statuses, refs, lookup, arcs)
                    if key in seen:
                        raise StoryError("同一章节不可重复预览。")
                    seen.add(key)
                    total += meta["lineCount"]
                    if total > _MAX_EDIT_LINES:
                        raise StoryError("一次最多预览 5 万句台词，请分批查看。", 413)
                    counts = dict(suggested=0, applied=0, locked=0, draft=0, protected=0, review=0)
                    speakers = set()
                    for line in report["lines"]:
                        if line["applied"]:
                            reason = "applied"
                        elif line["locked"]:
                            reason = "locked"
                        elif line["n"] in reserved:
                            reason = "draft"
                        elif line["suggested"]:
                            reason = "suggested"
                            speakers.add(line["speakerId"])
                        else:
                            reason = "protected" if line["protected"] else "review"
                        counts[reason] += 1
                    new = [{"id": role["id"], "name": role["name"]}
                           for role in report["characters"] if role["id"] in speakers]
                    rows.append(dict(item, title=snapshot["chapter"], lineCount=meta["lineCount"],
                                     draftToken=token, counts=counts, newRoles=new, stale=report["stale"]))
            return {"chapters": rows, "bookId": jobs.book_id, "rev": self.studio.store["state"]["rev"],
                    "arcToken": arcs.token,
                    "roleCount": len(self.studio.store["state"]["roles"]), "roleLimit": self.role_limit}

    def _stage(self, item, statuses, refs, original_roles, added, lookup, arcs):
        key, snapshot, meta, ref, reviewed, token, reserved = self._inspect(item, statuses, refs, lookup, arcs)
        if reviewed["stale"]:
            raise StoryError(f"《{snapshot['chapter']}》的原句或角色已变化，未写入任何章节。请重新分析。", 409)
        if ("draftToken" in item or "rows" in item and reserved) and item.get("draftToken") != token:
            raise StoryError("核对草稿已更新，请载入最新草稿后再采用。", 409)
        # Automatic batches must neither adopt private overrides nor undo a
        # user's choice to leave specific suggestions unchecked.
        rows = item.get("rows", [{"n": row["n"]} for row in reviewed["lines"]
                                 if row["suggested"] and row["n"] not in reserved])
        if not isinstance(rows, list) or len(rows) > len(reviewed["lines"]):
            raise StoryError("要采用的台词范围无效。")
        if not rows:
            return None
        candidates = {r["id"]: {k: v for k, v in r.items() if k != "lineCount"} for r in reviewed["characters"]}
        allowed = original_roles | set(candidates)
        names = {r["id"]: r["name"] for r in snapshot["roles"] + reviewed["characters"] + reviewed["listeners"]}
        before, selected = [], set()
        listeners = dict(ref.get("listeners", {}))
        speakers = dict(ref.get("speakers", {}))
        script = snapshot["lines"][:]
        for selection in rows:
            n = selection.get("n") if isinstance(selection, dict) else None
            if type(n) is not int or not 1 <= n <= len(script) or n in selected:
                raise StoryError("台词序号缺失、重复或超出章节范围。")
            selected.add(n)
            source = script[n - 1]
            prior = reviewed["lines"][n - 1]
            row = arcs.recast(key, prior, selection, names, reviewed["scenes"])
            changed = _edit_line(source, row, selection, allowed)
            if not selection.get("keep"):
                if "listenerId" in selection or row.get("target") != prior.get("target"):
                    listeners[str(n)] = row["target"]
                if "role" in selection and changed["role"] != prior["speakerId"]:
                    speakers[str(n)] = names[changed["role"]]
            if changed["role"] in candidates:
                added.setdefault(changed["role"], candidates[changed["role"]])
            if source != changed:
                before.append({"n": n, "id": source["id"],
                               "fields": {k: v for k, v in source.items() if k in _EDIT}})
                script[n - 1] = changed
        if _manuscript(script) != _manuscript(snapshot["lines"]):
            raise StoryError("校对前后正文无法逐句对应，已停止写入。", 409)
        checked = sorted(set(ref.get("checked", [])) | selected)
        pending = sum(row["review"] and not row["locked"] and row["n"] not in checked for row in reviewed["lines"])
        saved = self.studio.store.get("library", {}).get("chapters", {}).get(key)
        return {"chapter": key, "state": dict(snapshot, lines=script), "before": before,
                "selected": len(selected), "unassigned": pending,
                "oldUnassigned": saved.get("unassignedQuotes", 0) if saved else self.studio._read_chapter(key)[1] if key else 0,
                "ref": {"id": meta["id"], "checked": checked, **({"listeners": listeners} if listeners else {}),
                        **({"speakers": speakers} if speakers else {})}}

    def apply(self, payload):
        with self.studio.lock:
            self._check(payload)
            jobs = self.jobs
            arcs = story_arcs.Book(jobs)
            arcs.validate_token(payload, "arcToken")
            items = payload.get("items")
            if not isinstance(items, list) or not 1 <= len(items) <= 10000:
                raise StoryError("请至少选择一章有候选台本的内容。")
            statuses = jobs.db.latest_chapters(jobs.scope)
            added, stages, seen = {}, [], set()
            count = 0
            refs = jobs.refs
            original = self.studio.store["state"]["roles"]
            role_ids = {role["id"] for role in original}
            with jobs.db.review_reader(jobs.scope) as lookup:
                for item in items:
                    stage = self._stage(item, statuses, refs, role_ids, added, lookup, arcs)
                    if not stage:
                        continue
                    if stage["chapter"] in seen:
                        raise StoryError("同一章节不可重复提交。")
                    seen.add(stage["chapter"])
                    count += len(stage["state"]["lines"])
                    if count > _MAX_EDIT_LINES:
                        raise StoryError("单次采用最多涉及 5 万句台词，请分批应用。", 413)
                    stages.append(stage)
            if not stages:
                raise StoryError("没有可直接采用的台词。请检查待核句或勾选要调整的行。", 409)
            roles = original + list(added.values())
            if len(roles) > self.role_limit:
                raise StoryError(f"新增后会超过全书 {self.role_limit} 位角色，请先合并别名或缩小采用范围。")
            changes = []
            new_refs = dict(refs.get("chapters", {}))
            for stage in stages:
                key = stage["chapter"]
                updated = self._checked(stage["state"], roles)
                stage["state"] = updated
                after = source_digest(updated)
                new_refs[key] = dict(stage["ref"], source=after)
                changes.append({"chapter": key, "after": after, "lines": stage["before"],
                                "prior": refs.get("chapters", {}).get(key), "unassigned": stage["oldUnassigned"]})
            record = {"prior": refs.get("undo"), "chapters": changes, "introduced": list(added.values())}
            edition = jobs.db.save_edition(jobs.scope, record)
            total = sum(stage["selected"] for stage in stages)
            undo = {"id": edition, "chapters": len(stages), "lines": total,
                    "createdAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
            self._commit(stages, roles, {"undo": undo, "chapters": new_refs}, analyzed=statuses)
            return {"chapters": len(stages), "selected": total, "changed": sum(len(s["before"]) for s in stages),
                    "newRoles": [r["name"] for r in added.values()], "undo": undo,
                    "rev": self.studio.store["state"]["rev"], "bookId": jobs.book_id}

    def _checked(self, state, roles):
        value = self.validate(dict(state, roles=roles), desktop_mode=self.studio.desktop_mode)
        if _manuscript(value["lines"]) != _manuscript(state["lines"]):
            raise StoryError("原句校验不符。", 409)
        return value

    def undo(self, payload):
        with self.studio.lock:
            self._check(payload)
            jobs = self.jobs
            refs = jobs.refs
            undo = refs.get("undo")
            if not undo or undo["id"] != payload.get("editionId"):
                raise StoryError("可撤销的版本已变化，请刷新。", 409)
            record = jobs.db.edition(jobs.scope, undo["id"])
            stages = []
            new_refs = dict(refs.get("chapters", {}))
            for chapter in record["chapters"]:
                key = chapter["chapter"]
                state = jobs.state(key)
                if source_digest(state) != chapter["after"]:
                    raise StoryError(f"《{state['chapter']}》采用后又有修改。为保留新编辑，本次未撤销。", 409)
                for item in chapter["lines"]:
                    index = item["n"] - 1
                    old = state["lines"][index]
                    if item["id"] != old["id"] or set(item["fields"]) - _EDIT:
                        raise StoryError("撤销记录与当前台词不对应，未写入。", 409)
                    state["lines"][index] = dict({k: v for k, v in old.items() if k not in _EDIT}, **item["fields"])
                if chapter["prior"]:
                    new_refs[key] = chapter["prior"]
                else:
                    new_refs.pop(key, None)
                stages.append({"chapter": key, "state": state, "unassigned": chapter["unassigned"]})
            roles = self._restore_cast(record["introduced"], stages)
            for stage in stages:
                stage["state"] = self._checked(stage["state"], roles)
            self._commit(stages, roles, {"undo": record["prior"], "chapters": new_refs})
            return {"rev": self.studio.store["state"]["rev"], "bookId": jobs.book_id,
                    "chapters": len(stages), "lines": undo["lines"]}

    def _restore_cast(self, added, stages):
        """Only unreferenced, unchanged and unvoiced new roles can disappear."""
        studio = self.studio
        roles = studio.store["state"]["roles"]
        if not added:
            return roles
        restored = {s["chapter"] for s in stages}
        used = {line["role"] for stage in stages for line in stage["state"]["lines"]}
        saved = studio.store.get("library", {}).get("chapters", {})
        for key, entry in saved.items():
            if key not in restored:
                used.update(line["role"] for line in entry["state"]["lines"])
        if studio.book:
            for key, chapter in studio.book.chapters.items():
                if key not in restored and key not in saved:
                    used.update(line["role"] for line in chapter.get("lines", []))
        adopted = studio._cast_for([{"role": role["id"]} for role in added])
        removable = {role["id"] for role in added if role["id"] not in used and role["id"] not in adopted
                     and not studio.voice_sample(role) and not studio._voice_details(role, "qwen3")}
        return [role for role in roles if role["id"] not in removable or role not in added]

    def _commit(self, stages, roles, refs, analyzed=()):
        """Replace touched chapter objects only. Running job snapshots stay intact."""
        studio, jobs = self.studio, self.jobs
        store = studio.store
        old = store["state"]
        updates = {stage["chapter"]: stage for stage in stages}
        active = updates.get(jobs.chapter)
        state = dict(old, roles=roles, rev=old["rev"] + 1)
        if active:
            state["lines"] = active["state"]["lines"]
        reviews = dict(store.get("storyReviews", {}))
        reviews[jobs.scope] = refs
        replacement = {"state": state, "storyReviews": reviews}
        if jobs.chapter:
            library = store["library"]
            chapters = dict(library["chapters"])
            for key, stage in updates.items():
                entry = dict(chapters.get(key, {"preview": None}))
                saved = {k: v for k, v in stage["state"].items()
                         if k not in ("roles", "rev", "roleBindings", "comparisonReferences")}
                if studio.desktop_mode:
                    # Keep the existing book default; chapter scheduling remains
                    # a property of the immutable manifest.
                    saved["model"] = entry.get("state", {}).get("model", old["model"])
                entry.update(state=saved, unassignedQuotes=stage["unassigned"])
                chapters[key] = entry
            exceptions = {}
            active_ids = {role["id"] for role in roles}
            added = active_ids - {role["id"] for role in old["roles"]}
            existing = library.get("storySplitExceptions", {})
            for key in (set(existing) | (set(analyzed) if added else set())) - set(chapters):
                if key not in studio.book.chapters or "lines" in studio.book.chapters[key]:
                    continue
                excluded = (set(existing.get(key, ())) | added) & active_ids
                if excluded:
                    exceptions[key] = sorted(excluded)
            replacement["library"] = dict(library, roles=copy.deepcopy(roles), chapters=chapters,
                                          storySplitExceptions=exceptions)
        previous = {k: store[k] for k in replacement if k in store}
        store.update(replacement)
        try:
            studio._save()
        except Exception:
            for key in replacement:
                if key not in previous:
                    store.pop(key, None)
                else:
                    store[key] = previous[key]
            raise
