"""Opt-in, one-chapter-at-a-time desktop book rendering.

Invariants: bind a run to one book and Studio; never select the editor chapter;
hold the workspace lock across checking and enqueueing; persist only a small
per-book checkpoint. Existing MP3s are replaced only by explicit chapter jobs.
Each run uses an immutable inclusive directory slice. An omitted range resumes
the book checkpoint; explicit None selects the whole book, never a fallback.
"""
from __future__ import annotations

import copy
import json
import threading
import time

from studio.server import APIError
from desktop.workspace import write_json


_RANGE_UNSET = object()
_MODEL_UNSET = object()


class DesktopBatch:
    def __init__(self, workspace, models, *, model_ready=None):
        self.workspace, self.models = workspace, models
        self.model_ready = model_ready or (lambda model: models.status()["ready"])
        self._thread = None
        self._job = None
        self._studio = None
        self._state = self._empty()
        self._records = {}
        self._overview_key = None
        self._overview = None
        self._overview_checked = 0

    @staticmethod
    def _empty():
        return {"phase": "idle", "active": False, "bookId": "", "total": 0, "processed": 0,
                "recastRoleIds": [],
                "generationModel": "script",
                "chapterRange": None, "rangeTitle": "全书", "rangeRecoveryRequired": False,
                "completed": 0, "skippedGenerated": 0, "skippedEmpty": 0,
                "currentChapterId": "", "currentChapter": "", "currentJobId": "",
                "nextChapterId": "", "nextChapter": "", "updatedAt": "",
                "error": "", "stopRequested": False}

    def _record(self, book_id):
        if book_id not in self._records:
            state = dict(self._empty(), bookId=book_id)
            path = self.workspace.directory(book_id) / "batch.json"
            if path.exists():
                try:
                    if path.stat().st_size > 16384:
                        raise ValueError("续配记录过大")
                    saved = json.loads(path.read_text(encoding="utf-8"))
                    if not isinstance(saved, dict) or saved.get("bookId") != book_id:
                        raise ValueError("续配记录不属于当前作品")
                    state.update({key: value for key, value in saved.items() if key in state})
                    # A new process always waits for an explicit user action.
                    if state["phase"] in ("running", "stopping"):
                        # Only the resume cursor survives a crashed worker.
                        state.update(phase="stopped", error="上次配音已中断，可从未完成章节继续",
                                     currentChapterId="", currentChapter="", currentJobId="")
                    state.update(active=False, stopRequested=False)
                except (OSError, ValueError, TypeError):
                    # A damaged checkpoint may have selected a narrow range.
                    # Require an explicit new selection instead of widening it.
                    state.update(phase="paused", active=False, stopRequested=False, rangeRecoveryRequired=True,
                                 error="续配记录无法读取，请重新选择章节范围或明确选择全书后开始")
            self._records[book_id] = state
        return self._records[book_id]

    def _persist(self):
        state = copy.deepcopy(self._state)
        state["updatedAt"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        write_json(self.workspace.directory(state["bookId"]) / "batch.json", state)
        self._state["updatedAt"] = state["updatedAt"]
        self._records[state["bookId"]] = copy.deepcopy(self._state)

    def _select_record(self):
        book_id = self.workspace.config["active"]
        if not self._state["active"] and self._state["bookId"] != book_id:
            self._state = copy.deepcopy(self._record(book_id))
            self._studio, self._job = None, None

    def record(self, book_id):
        """Read small book checkpoints without loading another manuscript."""
        with self.workspace.lock:
            if self._state["bookId"] == book_id:
                return copy.deepcopy(self._state)
            return copy.deepcopy(self._record(book_id))

    def _check_book(self, book_id):
        if book_id is not None and book_id != self.workspace.config["active"]:
            raise APIError(409, "作品已切换，请在当前作品重新操作")

    @property
    def active(self):
        with self.workspace.lock:
            return self._state["active"]

    def status(self):
        with self.workspace.lock:
            self._select_record()
            result = copy.deepcopy(self._state)
            result["progress"] = result["processed"] / result["total"] if result["total"] else 0.0
            result.update(jobProgress=0, jobTotal=0, jobLabel="")
            if self._job is not None:
                with self._studio.lock:
                    result.update(jobProgress=self._job.get("progress", 0), jobTotal=self._job.get("total", 0),
                                  jobLabel=self._job.get("label", ""))
            return result

    def book_summary(self):
        """Count available outputs, without segmenting or hashing every chapter."""
        with self.workspace.lock:
            studio = self.workspace.studio
            with studio.lock:
                if studio.book is None:
                    return None
                jobs_key = tuple((job["id"], job["status"]) for job in studio.store["jobs"]
                                 if job.get("kind") == "chapter")
                key = (studio, studio.store["state"]["rev"], jobs_key)
                if key != self._overview_key or time.monotonic() - self._overview_checked > 5:
                    _, published = studio._chapter_jobs()
                    self._cache_overview(studio, published, key)
                result = dict(self._overview)
                chapter_id = studio.store["library"].get("activeChapterId")
                result.update(currentChapterId=chapter_id,
                              currentChapter=studio.book.chapters[chapter_id]["name"] if chapter_id else "")
                return result

    def _cache_overview(self, studio, published, key=None):
        pending = [chapter_id for chapter_id in studio.book.chapters if chapter_id not in published
                   and studio.chapter_has_speech(chapter_id)]
        next_id = pending[0] if pending else ""
        self._overview = {"id": self.workspace.config["active"], "title": studio.book.title,
            "totalChapters": len(studio.book.chapters), "completedChapters": len(published),
            "pendingChapters": len(pending), "nextChapterId": next_id,
            "nextChapter": studio.book.chapters[next_id]["name"] if next_id else ""}
        self._overview_key = key
        self._overview_checked = time.monotonic()

    @staticmethod
    def _resolve_range(studio, chapter_range):
        chapters = tuple(studio.book.chapters)
        if chapter_range is None:
            return None, chapters, "全书"
        if (not isinstance(chapter_range, dict)
                or set(chapter_range) != {"startChapterId", "endChapterId"}
                or any(not isinstance(value, str) or not value for value in chapter_range.values())):
            raise APIError(422, "章节范围须提供有效的起始和结束章节 ID")
        start, end = chapter_range["startChapterId"], chapter_range["endChapterId"]
        if start not in studio.book.chapters or end not in studio.book.chapters:
            raise APIError(422, "章节范围不属于当前作品目录，请重新选择")
        first, last = chapters.index(start), chapters.index(end)
        if first > last:
            raise APIError(422, "结束章节不能早于起始章节")
        title = studio.book.chapters[start]["name"]
        if start != end:
            title += " 至 " + studio.book.chapters[end]["name"]
        return {"startChapterId": start, "endChapterId": end}, chapters[first:last + 1], title

    def recast(self, book_id, role_ids, chapter_range, *, generation_model="script"):
        with self.workspace.lock:
            self._check_book(book_id)
            studio = self.workspace.studio
            ids = {r["id"] for r in studio.store["state"]["roles"]}
            if (not isinstance(role_ids, list) or not role_ids or
                    any(not isinstance(role, str) or role not in ids for role in role_ids)):
                raise APIError(422, "请勾选要重配的本书人物。")
            return self.start(book_id, chapter_range, recast_roles=list(dict.fromkeys(role_ids)),
                              generation_model=generation_model)

    def _require_models(self, studio, state, generation_model, *, recast_roles=None, previous=None):
        """Check the engines this chapter will use, including retained speakers."""
        from studio.engine import _has_speech
        bindings = studio._cast_for(state["lines"])
        fallback = state["model"]
        if recast_roles:
            selected = set(recast_roles)
            retained = {role: binding for role, binding in previous.get("roleBindings", {}).items()
                        if role not in selected}
            retained.update({role: binding for role, binding in bindings.items() if role in selected})
            bindings, fallback = retained, previous["model"]
        required = set()
        for line in state["lines"]:
            if not _has_speech(line["text"]):
                continue
            model = bindings.get(line["role"], {}).get("model", fallback)
            if generation_model != "script" and (not recast_roles or line["role"] in recast_roles):
                model = generation_model
            required.add(model)
        if any(not self.model_ready(model) for model in required):
            raise APIError(409, "本章所需模型缺失或校验已失效，请在「本地模型」检查后继续")

    def start(self, book_id=None, chapter_range=_RANGE_UNSET, *, recast_roles=None, generation_model=_MODEL_UNSET):
        with self.workspace.lock:
            self._check_book(book_id)
            self._select_record()
            studio = self.workspace.studio
            if studio.book is None:
                raise APIError(409, "请先导入整本书稿，再连续生成章节")
            if chapter_range is _RANGE_UNSET and self._state["rangeRecoveryRequired"]:
                raise APIError(422, self._state["error"])
            if (chapter_range is _RANGE_UNSET and generation_model is _MODEL_UNSET and recast_roles is None
                    and self._state["phase"] in ("stopped", "paused", "voiceReview")):
                recast_roles = self._state.get("recastRoleIds") or None
            with studio.lock:
                requested = self._state["chapterRange"] if chapter_range is _RANGE_UNSET else chapter_range
                selected_range, chapters, range_title = self._resolve_range(studio, requested)
                selected_model = studio.validate_generation_model(
                    self._state["generationModel"] if generation_model is _MODEL_UNSET else generation_model)
            if self.active:
                if selected_range != self._state["chapterRange"] or selected_model != self._state["generationModel"]:
                    raise APIError(409, "当前正在连续配音，请先停止后再更改章节范围或生成模型")
                return self.status()
            self.workspace.require_idle()
            with studio.lock:
                if studio.closed:
                    raise APIError(409, "工作区已关闭，请重新打开作品")
                # One O(chapters + jobs) index per manual run, not per chapter or poll.
                _, published = studio._chapter_jobs()
                if recast_roles:
                    def needs_recast(chapter):
                        if chapter not in published:
                            return False
                        previous = published[chapter].get("snapshot", {})
                        state, _ = studio._read_chapter(chapter)
                        current = studio._with_generation_model(studio._with_cast(state), selected_model,
                            role_ids=recast_roles, chapter_id=chapter)
                        speaking = {line["role"] for line in state["lines"]}
                        return any(role in speaking and current.get("roleBindings", {}).get(role) != previous.get("roleBindings", {}).get(role)
                                   for role in recast_roles)
                    chapters = tuple(ch for ch in chapters if needs_recast(ch))
                    if not chapters:
                        raise APIError(409, "所选范围内没有需要更新这些角色的已有成片。")
                self._cache_overview(studio, published)
                next_id = self._next_chapter(studio, chapters, published, recast_roles)
                if next_id:
                    state, _ = studio._read_chapter(next_id)
                    self._require_models(studio, state, selected_model, recast_roles=recast_roles,
                        previous=published[next_id]["snapshot"] if recast_roles else None)
            self._studio, self._job = studio, None
            previous = self._state
            self._state = self._empty()
            self._state.update(phase="running", active=True, bookId=self.workspace.config["active"], total=len(chapters),
                               recastRoleIds=recast_roles or [],
                               generationModel=selected_model,
                               chapterRange=selected_range, rangeTitle=range_title,
                               nextChapterId=next_id, nextChapter=studio.book.chapters[next_id]["name"] if next_id else "")
            try:
                self._persist()
            except Exception:
                self._state = previous
                raise
            self._thread = threading.Thread(target=self._run, args=(studio, chapters, published),
                                            name="desktop-book-batch", daemon=True)
            try:
                self._thread.start()
            except Exception as exc:
                self._state.update(phase="paused", active=False, error=str(exc))
                self._persist()
                raise
            return self.status()

    def stop(self, book_id=None):
        """Finish the current chapter, then stop; never cancel native rendering."""
        with self.workspace.lock:
            self._check_book(book_id)
            if self.active:
                self._state.update(stopRequested=True, phase="stopping")
                self._persist()
            return self.status()

    def _finish(self, phase, error=""):
        self._state.update(phase=phase, active=False, error=error)
        if phase == "done":
            self._state.update(currentChapterId="", currentChapter="", currentJobId="", nextChapterId="", nextChapter="")
            self._job = None
        self._persist()

    def _same_workspace(self, studio):
        if self.workspace.studio is not studio or studio.closed:
            raise RuntimeError("作品已切换或关闭，连续生成已暂停，请在目标作品手动继续")

    @staticmethod
    def _next_chapter(studio, chapters, published, recast_roles, start=0):
        # Do not copy the entire remaining range for every completed chapter.
        for index in range(start, len(chapters)):
            key = chapters[index]
            if (recast_roles or key not in published) and studio.chapter_has_speech(key):
                return key
        return ""

    def _run(self, studio, chapters, published):
        try:
            for position, chapter_id in enumerate(chapters):
                with self.workspace.lock:
                    self._same_workspace(studio)
                    if self._state["stopRequested"]:
                        self._finish("stopped")
                        return
                    self._state.update(currentChapterId=chapter_id,
                                       currentChapter=studio.book.chapters[chapter_id]["name"], currentJobId="")
                    self._job = None
                    with studio.lock:
                        recast_roles = self._state["recastRoleIds"]
                        if not recast_roles and chapter_id in published and studio._published_chapter(published[chapter_id]):
                            self._state["skippedGenerated"] += 1
                            self._state["processed"] += 1
                            continue
                        if not studio.chapter_has_speech(chapter_id):
                            self._state["skippedEmpty"] += 1
                            self._state["processed"] += 1
                            continue
                        self._state.update(nextChapterId=chapter_id, nextChapter=self._state["currentChapter"])
                        # Start and each successful publication already commit
                        # the next chapter. Persist again only after real skips
                        # or when a previously published file disappeared.
                        saved = self._records.get(self._state["bookId"], {})
                        if saved.get("nextChapterId") != chapter_id or saved.get("processed") != self._state["processed"]:
                            self._persist()
                        state, _ = studio._read_chapter(chapter_id)
                        selected_model = self._state["generationModel"]
                        self._require_models(studio, state, selected_model, recast_roles=recast_roles,
                            previous=published[chapter_id]["snapshot"] if recast_roles else None)
                        options = {}
                        if recast_roles:
                            options["recast_from"] = (published[chapter_id]["snapshot"], recast_roles)
                        ticket = studio.create_job({"kind": "chapter", "rev": state["rev"],
                                                   "generationModel": selected_model},
                                                   target_chapter_id=chapter_id, **options)
                        # create_job appends under this same lock. Hold this one
                        # stable object instead of scanning/copying all jobs on polls.
                        self._job = studio.store["jobs"][-1]
                        self._state["currentJobId"] = ticket["id"]
                # Drop the temporary manuscript before waiting for a long render.
                del state
                while True:
                    with self.workspace.lock:
                        self._same_workspace(studio)
                        with studio.lock:
                            job_status = self._job["status"]
                            if job_status == "failed":
                                self._finish("paused", self._job.get("error") or "当前章节生成失败，请检查后重试")
                                return
                            if job_status == "done":
                                if not studio._published_chapter(self._job):
                                    raise RuntimeError("章节任务结束但缺少有效 MP3，请检查存储后重试")
                                self._state["completed"] += 1
                                self._state["processed"] += 1
                                following = self._next_chapter(studio, chapters, published, recast_roles, position + 1)
                                self._state.update(nextChapterId=following,
                                    nextChapter=studio.book.chapters[following]["name"] if following else "")
                                # The terminal checkpoint already includes the last
                                # publication. Never expose a completed range as
                                # running, or write and flush that extra checkpoint.
                                # Trailing empty/published entries must still be counted.
                                if position + 1 == len(chapters):
                                    self._finish("stopped" if self._state["stopRequested"] else "done")
                                    return
                                self._persist()
                                break
                    studio.wait_for_render(self._job)
            with self.workspace.lock:
                self._finish("stopped" if self._state["stopRequested"] else "done")
        except APIError as exc:
            with self.workspace.lock:
                self._finish("voiceReview" if exc.voice_review else "paused", str(exc))
        except Exception as exc:
            with self.workspace.lock:
                self._finish("paused", str(exc))
