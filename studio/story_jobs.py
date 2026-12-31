"""Chapter-range analysis queue. Never starts itself or writes the active script.

A frozen plan binds the operator's review to the destination, book, selected
chapters, cast names and source contents. Work stops at a chunk boundary. Both
progress and validated responses are committed before the next paid request.
"""
from __future__ import annotations

import copy
from contextlib import nullcontext
import threading
import time

try:
    from . import story_analysis as analysis, story_arcs, story_brief, story_compact, story_continuity
    from . import story_grounding, story_retry, story_rules, story_step, story_usage
    from .story_provider import StoryError
    from .story_store import StoryStore, uid
except ImportError:
    import story_analysis as analysis
    import story_arcs
    import story_brief
    import story_compact
    import story_continuity
    import story_grounding
    import story_retry
    import story_rules
    import story_step
    import story_usage
    from story_provider import StoryError
    from story_store import StoryStore, uid


def _now():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _id(value):
    return value or None


def _progress(progress):
    # Prompt context is not a part of the status polling API.
    return {key: value for key, value in progress.items() if key != "context"}


def _cast(state):
    return analysis.digest([(role["id"], role["name"], role.get("aliases", [])) for role in state["roles"]])


def _accepted(refs, chapter, proposal):
    info = refs.get("chapters", {}).get(chapter, {})
    return info if info.get("id") == proposal["id"] else {}


class StoryJobs:
    def __init__(self, studio):
        self.studio = studio
        self.db = StoryStore(studio.data_dir)
        self._thread = None
        self._stop = threading.Event()
        # Only the embedded reader can reserve memory. Voice generation has
        # priority, but never interrupts a part or an in-flight checkpoint.
        self._voice_ready = threading.Event()
        self._voice_ready.set()
        self._waiting_for_voice = False
        self._plan = None
        self.arc_plan = None
        self.arc_busy = threading.Lock()
        self._retry = None
        self._last = None
        self._last_scope = None

    @property
    def active(self):
        return self._thread is not None and self._thread.is_alive()

    def close(self):
        # The current request can finish and checkpoint. Never resume on boot.
        self._stop.set()

    def wait_for_reader(self, announce):
        """Called by the voice worker after marking its job running."""
        if self._voice_ready.is_set():
            return
        announce()
        self._voice_ready.wait()

    def _reserve_reader(self, session):
        # A running or queued job and the decision to reserve the next part
        # share one lock. Release it before waiting or stopping a subprocess.
        while not self._stop.is_set():
            with self.studio.lock:
                if self.studio.closed:
                    return False
                if not any(job["status"] in ("queued", "running") for job in self.studio.store["jobs"]):
                    self._waiting_for_voice = False
                    self._voice_ready.clear()
                    return True
                self._waiting_for_voice = True
            if not self._voice_ready.is_set():
                session.suspend()
                self._voice_ready.set()
            self._stop.wait(.24)
        return False

    @property
    def chapter(self):
        return self.studio.store.get("library", {}).get("activeChapterId") or ""

    @property
    def book_id(self):
        return self.studio.book.id if self.studio.book and self.chapter else "draft"

    @property
    def scope(self):
        state = self.studio.store["state"]
        return analysis.digest(self.studio._voice_scope(state, self.chapter or None))

    @property
    def refs(self):
        return self.studio.store.get("storyReviews", {}).get(self.scope, {})

    def state(self, chapter):
        """Call under the studio lock. Reading a candidate never opens a chapter."""
        if chapter == self.chapter:
            return copy.deepcopy(self.studio.store["state"])
        if not self.chapter or not isinstance(chapter, str) or chapter not in self.studio.book.chapters:
            raise StoryError("未找到所选章节。", 404)
        return self.studio._read_chapter(chapter)[0]

    def check_target(self, payload, *, idle=True, revision=True):
        if not isinstance(payload, dict):
            raise StoryError("请提交制本参数。")
        if payload.get("bookId") != self.book_id or payload.get("chapterId") != _id(self.chapter):
            raise StoryError("作品或当前章节已切换，请重新核对范围。", 409)
        if revision and (type(payload.get("rev")) is not int or
                         payload["rev"] != self.studio.store["state"]["rev"]):
            raise StoryError("剧本有新修改，请保存并刷新后再试。", 409)
        if self.studio.closed:
            raise StoryError("这部作品已经关闭。", 409)
        if idle and self.active:
            raise StoryError("本书正在制本，请等待本段结束或先暂停。", 409)

    def status(self, compact=False):
        with self.studio.lock:
            scope = self.scope
            if self._last_scope != scope:
                self._last = self.db.latest(scope)
                self._last_scope = scope
            job = _progress(self._last) if self._last else None
            if job and job["status"] in ("running", "pausing"):
                if not self.active:
                    job.update(status="paused", error="上次分析中断。已完成的分段已保留，请核对后继续。")
                elif self._stop.is_set():
                    job["status"] = "pausing"
                elif self._waiting_for_voice:
                    job["waitingForVoice"] = True
            result = {"bookId": self.book_id, "chapterId": _id(self.chapter), "job": job,
                      "active": self.active, "rev": self.studio.store["state"]["rev"]}
            if compact and not self.active:
                recent = self.db.versions(scope, self.chapter, limit=1)
                result["currentResult"] = bool(recent)
            if not compact:
                refs = self.refs
                result["brief"] = story_brief.current(self)[0]
                result["arcSettings"] = story_arcs.Book(self).summary()
                result["undo"] = refs.get("undo")
                result["chapters"] = []
                for chapter, meta in self.db.latest_chapters(scope).items():
                    selected = _accepted(refs, chapter, meta)
                    result["chapters"].append(dict(meta, chapterId=_id(chapter),
                                                   applied=len(selected.get("checked", []))))
            return result

    def chapter_range(self, payload):
        """Resolve current, whole book or inclusive endpoints in catalog order."""
        if "chapterRange" not in payload:
            return [self.chapter]
        if not self.chapter:
            raise StoryError("自由剧本只支持当前内容。")
        keys = list(self.studio.book.chapters)
        selection = payload["chapterRange"]
        if selection is None:
            return keys
        if not isinstance(selection, dict) or set(selection) != {"startChapterId", "endChapterId"}:
            raise StoryError("请选择完整的起止章节。")
        try:
            first = keys.index(selection["startChapterId"])
            last = keys.index(selection["endChapterId"])
        except ValueError:
            raise StoryError("未找到所选的起止章节。") from None
        if first > last:
            raise StoryError("结束章节不能早于起始章节。")
        return keys[first:last + 1]

    def plan(self, payload, profiles):
        with self.studio.lock:
            self.check_target(payload)
            self._plan = None
            method = payload.get("method")
            if method not in ("api", "rules"):
                raise StoryError("请选择 API 深读或本机规则。")
            profile = profiles.require(payload.get("profileId")) if method == "api" else None
            brief = story_brief.choose(self, payload.get("briefToken", ""), profile)
            brief_id = analysis.digest(brief) if brief else ""
            skip = payload.get("skipExisting", True)
            size = payload.get("chunkLines", analysis.DEFAULT_LINES)
            if type(skip) is not bool or type(size) is not int or not 4 <= size <= 32:
                raise StoryError("分段或跳过已分析章节的设置无效。")
            compact = bool(getattr(profile, "compact", False))
            if compact:
                size = story_compact.MAX_LINES
            keys = self.chapter_range(payload)
            scope, refs = self.scope, self.refs
            existing = self.db.latest_chapters(scope) if skip else {}
            total = sentences = skipped = parts = silent = 0
            targets = []
            for index, key in enumerate(keys):
                state = self.state(key)
                rows = state["lines"]
                if not rows or not any(any(c.isalnum() for c in row["text"]) for row in rows):
                    silent += 1
                    continue
                digest = analysis.source_digest(state)
                prior = existing.get(key)
                # An offline pass is a starting point, not an API response.
                # Changing model or service is also a new analysis choice.
                same = (prior and prior["method"] == method and prior.get("briefId", "") == brief_id and
                        (not profile or prior.get("profileId") == profile.signature))
                if same and (digest in (prior["source"], _accepted(refs, key, prior).get("source"))
                             or prior.get("manuscript") == analysis.manuscript_digest(state)):
                    skipped += 1
                    continue
                count = sum(1 for _ in analysis.chunks(rows, size)) if profile else 1
                total += sum(len(row["text"]) for row in rows)
                sentences += len(rows)
                parts += count
                targets.append({"chapter": key, "title": state["chapter"], "source": digest, "parts": count,
                                "ordinal": index})
            if not targets:
                if skipped:
                    raise StoryError("所选章节已有相同的分析结果。要重新分析，请取消“跳过相同分析”。", 409)
                raise StoryError("所选章节没有可分析的正文。")
            identifier = uid()
            info = {"planId": identifier, "method": method, "compact": compact,
                    "briefId": brief_id, "protectPlot": story_continuity.restricted(brief),
                    "managedReader": bool(getattr(profile, "managed", False)),
                    "profileId": profile.signature if profile else "",
                    "destination": profile.public()["destination"] if profile else "",
                    "model": profile.model if profile else "本机规则", "total": len(targets), "skipped": skipped,
                    "silent": silent, "first": targets[0]["title"], "last": targets[-1]["title"],
                    "parts": parts, "requests": parts if profile else 0, "characters": total, "lines": sentences,
                    "castCount": len(self.studio.store["state"]["roles"]), "chunkLines": size,
                    "aliasCount": sum(len(r.get("aliases", [])) for r in self.studio.store["state"]["roles"]),
                    "bookId": self.book_id, "chapterId": _id(self.chapter), "rev": payload["rev"]}
            if info["managedReader"] and hasattr(profile, "policy"):
                info["readerPolicy"] = profile.policy()
            sample = story_step.preview(self.state(targets[0]["chapter"]), info, brief) if profile and parts > 1 else None
            self._plan = (time.monotonic() + 600, {"schema": analysis.SCHEMA, "scope": scope, "info": info,
                                                   "cast": _cast(self.studio.store["state"]), "targets": targets,
                                                   "stepKey": sample["requestKey"] if sample else ""})
            return dict(info, briefPreview=brief, stepPreview=sample)

    def _approve(self, payload, profiles, plan):
        info = plan["info"]
        if (plan["scope"] != self.scope or info["bookId"] != self.book_id or
                plan["schema"] != analysis.SCHEMA or plan["cast"] != _cast(self.studio.store["state"])):
            raise StoryError("作品、角色或制本规则已变化，请重新核算分析范围。", 409)
        if info["method"] == "api":
            if payload.get("shareText") is not True or payload.get("profileId") != info["profileId"]:
                raise StoryError("请先核对服务、模型和发送的正文范围。", 409)
            if payload.get("briefId", "") != info.get("briefId", ""):
                raise StoryError("请先核对本次使用的制本说明。", 409)
            story_brief.verify(self, plan)
            return profiles.require(info["profileId"])
        return None

    def start(self, payload, profiles):
        with self.studio.lock:
            self.check_target(payload)
            if (not self._plan or self._plan[0] < time.monotonic()
                    or self._plan[1]["info"]["planId"] != payload.get("planId")):
                raise StoryError("分析预览已过期，请重新核对。", 409)
            plan = self._plan[1]
            info = plan["info"]
            if info["rev"] != payload.get("rev") or info["chapterId"] != _id(self.chapter):
                raise StoryError("预览后剧本已变化，请重新核对范围。", 409)
            profile = self._approve(payload, profiles, plan)
            single = story_step.confirm(payload, plan.get("stepKey"))
            progress = dict(info, id=uid(), status="running", completed=0, completedParts=0,
                            nextLine=1, localParts=0, stepOnly=single,
                            currentPart=0, currentTitle=plan["targets"][0]["title"], startedAt=_now(),
                            updatedAt=_now(), error="", context={})
            story_usage.configure(progress, payload)
            self.db.start(plan["scope"], plan, progress)
            self._plan = None
            self._launch(plan, progress, profile)
            return _progress(progress)

    def _stopped(self, payload):
        saved = self.db.latest(self.scope, with_plan=True)
        if not saved or saved[0]["id"] != payload.get("runId") or saved[0]["status"] == "done":
            raise StoryError("未找到可继续的制本任务，请刷新。", 409)
        return saved

    def replan(self, payload, profiles):
        """Preview without charging or touching the durable cursor."""
        with self.studio.lock:
            self.check_target(payload)
            self._retry = None
            progress, plan = self._stopped(payload)
            if (progress["method"] != "api" or payload.get("profileId") != progress["profileId"]
                    or plan["scope"] != self.scope or plan["schema"] != analysis.SCHEMA
                    or plan["cast"] != _cast(self.studio.store["state"])):
                raise StoryError("服务、角色或制本规则与原任务不符，请重新核对。", 409)
            profile = profiles.require(progress["profileId"])
            brief = story_brief.verify(self, plan)
            current = plan["targets"][progress["completed"]]
            parts = self.db.parts(progress["id"], current["chapter"])
            options = story_retry.preview(progress, plan["targets"], parts, self.state,
                                          payload.get("chunkLines", progress["chunkLines"]),
                                          payload.get("localOnce", False))
            sample = story_step.preview(self.state(current["chapter"]), {**progress, **options}, brief,
                                        context=progress["context"])
            options["stepKey"] = sample["requestKey"] if sample else ""
            preview_id = uid()
            self._retry = (time.monotonic() + 600, preview_id, analysis.digest(progress), self.chapter,
                           payload["rev"], options)
            if progress.get("managedReader") and hasattr(profile, "policy"):
                progress["readerPolicy"] = profile.policy()
            return {**_progress(progress), **{k: v for k, v in options.items() if k != "stepKey"},
                    "stepPreview": sample, "briefPreview": brief, "retryPlanId": preview_id}

    def resume(self, payload, profiles):
        with self.studio.lock:
            self.check_target(payload)
            progress, plan = self._stopped(payload)
            profile = self._approve(payload, profiles, plan)
            if "chunkLines" in payload or "localOnce" in payload:
                raise StoryError("调整续跑方式前请先核对剩余范围。", 409)
            approved_key = ""
            if "retryPlanId" in payload:
                retry = self._retry
                if (not retry or retry[0] < time.monotonic() or retry[1] != payload["retryPlanId"]
                        or retry[2] != analysis.digest(progress) or retry[3:5] != (self.chapter, payload["rev"])):
                    raise StoryError("续跑预览已过期，请重新核对。", 409)
                options = retry[-1]
                progress.update(chunkLines=options["chunkLines"], parts=options["parts"],
                                nextLine=options["nextLine"])
                # One-time permission applies to this launch only. If interrupted
                # before a checkpoint the next launch asks again.
                plan["localOnce"] = options["localOnce"]
                approved_key = options.get("stepKey", "")
            single = story_step.confirm(payload, approved_key, previous=progress.get("stepOnly"))
            plan["stepKey"] = approved_key
            progress["stepOnly"] = single
            progress.pop("stepResult", None)
            story_usage.configure(progress, payload, local_once=bool(plan.get("localOnce")))
            if profile:
                progress["requests"] = progress["parts"] - progress.get("localParts", 0)
                if progress.get("managedReader") and hasattr(profile, "policy"):
                    progress["readerPolicy"] = profile.policy()
            progress.update(status="running", error="", updatedAt=_now())
            self.db.checkpoint(progress)
            self._retry = None
            self._launch(plan, progress, profile)
            return _progress(progress)

    def pause(self, payload):
        with self.studio.lock:
            self.check_target(payload, idle=False, revision=False)
            if not self.active or not self._last or payload.get("runId") != self._last["id"]:
                raise StoryError("制本任务已经结束或发生变化，请刷新。", 409)
            self._stop.set()
            return self.status(compact=True)

    def _launch(self, plan, progress, profile):
        self._stop.clear()
        self._last, self._last_scope = copy.deepcopy(progress), plan["scope"]
        self._thread = threading.Thread(target=self._run, args=(plan, copy.deepcopy(progress), profile),
                                        name="AIRead-story", daemon=True)
        self._thread.start()

    def _save(self, progress, *, piece=None, proposals=()):
        progress["updatedAt"] = _now()
        self.db.checkpoint(progress, piece=piece, proposals=proposals)
        with self.studio.lock:
            self._last = copy.deepcopy(progress)

    def _run(self, plan, progress, profile):
        try:
            # A desktop CPU model belongs to this job. Keep it loaded across
            # segments, then release memory on pause, error and normal exit.
            session = profile.session() if getattr(profile, "managed", False) is True else nullcontext(profile)
            with session as engine:
                self._process(plan, progress, engine)
            done = progress["completed"] == len(plan["targets"])
            if done and progress["status"] == "done":
                return
            progress.update(status="done" if done else "paused", error="")
            self._save(progress)
        except Exception as exc:
            # Never advance a cursor after a failed commit. The durable cursor
            # is authoritative even when the last write failed for lack of disk.
            message = str(exc) if isinstance(exc, StoryError) else "分析意外中断，请检查本书制本记录后重试。"
            with self.studio.lock:
                last = dict(self._last, status="failed", error=message, updatedAt=_now())
                # Even a rejected or incomplete response may have reported
                # usage. Keep it without advancing the durable text cursor.
                if "usage" in progress:
                    last["usage"] = dict(progress["usage"])
                self._last = last
            try:
                self.db.checkpoint(last)
            except StoryError:
                pass
        finally:
            # Includes reader launch errors, cancellation while waiting and
            # failures committing the last part. Never strand a render job.
            self._waiting_for_voice = False
            self._voice_ready.set()

    def _process(self, plan, progress, profile):
        # API calls are always checkpointed individually before any next
        # request. Offline initial passes can combine short chapters into a
        # single durable transaction on mechanical disks. Publish the first
        # chapter immediately. Never display progress beyond a committed row.
        pending = []
        saved = None
        lines = 0
        since = time.monotonic()
        try:
            for proposal in self._completed(plan, progress, profile):
                pending.append(proposal)
                lines += proposal[2]["lineCount"]
                saved = copy.deepcopy(progress)
                if (profile or progress["completed"] == 1 or self._stop.is_set() or
                        lines >= 2000 or len(pending) >= 12 or time.monotonic() - since >= .75):
                    group, pending = pending, []
                    self._save(saved, proposals=group)
                    lines, since = 0, time.monotonic()
        finally:
            # A pause or a source change in a later chapter still preserves
            # all earlier verified chapters at their own cursor. A failed
            # transaction was already removed from pending, so never retry it.
            if pending:
                self._save(saved, proposals=pending)

    def _completed(self, plan, progress, profile):
        targets = plan["targets"]
        local_once = bool(plan.get("localOnce"))
        sampled = False
        while progress["completed"] < len(targets) and not self._stop.is_set():
            target = targets[progress["completed"]]
            key = target["chapter"]
            with self.studio.lock:
                if self.scope != plan["scope"] or self.studio.closed:
                    raise StoryError("当前作品已变化，已停止制本。", 409)
                state = self.state(key)
                if _cast(state) != plan["cast"] or analysis.source_digest(state) != target["source"]:
                    raise StoryError("待分析的章节或人物已经修改。为避免发送未确认的内容，请重新选择范围。", 409)
            progress["currentTitle"] = target["title"]
            if profile:
                parts = self.db.parts(progress["id"], key)
                hints = story_rules.analyze(state)["lines"]
                cursor = story_retry.offset(parts, progress, len(state["lines"]))
                pending = analysis.chunks(state["lines"], progress["chunkLines"], resume_at=cursor)
                for index, (first, end) in enumerate(pending, len(parts)):
                    if self._stop.is_set():
                        return
                    if local_once:
                        part = story_retry.manual_part(state, hints, first, end)
                        progress["localParts"] = progress.get("localParts", 0) + 1
                        progress["requests"] -= 1
                    else:
                        if (progress.get("managedReader") and progress.get("readerPolicy", {}).get("serializeVoice")
                                and not self._reserve_reader(profile)):
                            return
                        with self.studio.lock:
                            if self._stop.is_set():
                                return
                            brief = story_brief.verify(self, plan)
                        with story_usage.measure(progress):
                            grounding_state, grounding_hints = state, hints
                            if progress.get("stepOnly"):
                                part, grounding_state, grounding_hints = story_step.run(
                                    profile, state, first, end, progress, brief, plan["stepKey"])
                                sampled = True
                            elif progress.get("compact"):
                                part = story_compact.read(profile, state, first, end, hints, progress["context"], brief)
                            else:
                                messages = analysis.prompt(state, first, end, progress["context"], brief)
                                raw = profile.complete(messages)
                                part = analysis.validate(raw, state, first, end, progress["context"])
                            story_grounding.check(part, grounding_state, grounding_hints, progress["context"], brief=brief)
                        story_usage.account(progress)
                    parts.append(part)
                    progress.update(currentPart=index + 1, completedParts=progress["completedParts"] + 1,
                                    nextLine=end + 1 if end < len(state["lines"]) else None,
                                    context={} if local_once else analysis.continuity(part, progress["context"]))
                    if sampled:
                        progress["stepResult"] = {"chapterId": _id(key), "target": progress["completed"],
                                                  "first": first + 1, "last": end, "title": state["chapter"]}
                    self._save(progress, piece=(key, index, part))
                    local_once = False
                    if (sampled or progress.get("limitReached")) and end < len(state["lines"]):
                        return
            else:
                parts = [story_rules.analyze(state)]
                progress["completedParts"] += 1
            result = analysis.combine(parts)
            if len(result["lines"]) != len(state["lines"]):
                raise StoryError("台词覆盖不完整，已保留现有剧本。", 409)
            speakers = {analysis.name_key(row["speaker"]) for row in result["lines"] if row["speaker"]}
            result["knownRoles"] = {analysis.name_key(r["name"]): r["id"] for r in state["roles"]
                                    if analysis.name_key(r["name"]) in speakers}
            # Record digests, not a second copy of the manuscript. Editorial
            # changes can be protected individually if the words still match.
            result["performances"] = analysis.performance_digests(state)
            meta = {"id": uid(), "runId": progress["id"], "title": target["title"],
                    "briefId": progress.get("briefId", ""),
                    "source": target["source"], "method": progress["method"], "model": progress["model"],
                    "manuscript": analysis.manuscript_digest(state), "profileId": progress.get("profileId", ""),
                    "createdAt": _now(), "compact": bool(progress.get("compact")),
                    "localLines": sum(bool(row.get("manualPart")) for row in result["lines"]),
                    "lineCount": len(result["lines"]), "sceneCount": len(result["scenes"]),
                    "reviewCount": result["reviewCount"]}
            progress.update(completed=progress["completed"] + 1, currentPart=0, lastChapterId=_id(key),
                            nextLine=1 if progress["completed"] + 1 < len(targets) else None)
            if progress["completed"] < len(targets):
                following = targets[progress["completed"]]
                progress["currentTitle"] = following["title"]
                # Never bridge unselected, empty or already analyzed chapters.
                # Adjacent chapters may share events, never a speaking turn.
                adjacent = target.get("ordinal", -2) + 1 == following.get("ordinal")
                events = progress["context"].get("events", []) if adjacent else []
                progress["context"] = {"events": events, "relation": "previousChapter"} if events else {}
            elif not profile:
                # The final rule-based chapter has no external session to
                # close. Commit its result and terminal state together.
                progress.update(status="done", error="")
            if sampled:
                progress["stepResult"]["proposalId"] = meta["id"]
            yield plan["scope"], key, meta, result
            if sampled or progress.get("limitReached"):
                return
