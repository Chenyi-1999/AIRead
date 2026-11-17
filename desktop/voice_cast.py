"""Book-local serial casting and explicit, reversible role voice adoption."""
from __future__ import annotations

import copy
from functools import lru_cache
import hashlib
import json
from pathlib import Path
import threading
import time
import uuid

from desktop.batch import DesktopBatch
from desktop.comparison import Comparison, MODELS
from desktop.workspace import write_json
from studio.server import APIError


def _read(data_dir):
    path = Path(data_dir) / "voice-cast.json"
    if not path.exists():
        return None
    if path.stat().st_size > 16 * 1024 * 1024:
        raise APIError(409, "角色试配记录过大，请检查数据目录。")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if (data["version"] != 1 or not isinstance(data["candidates"], list)
                or not isinstance(data["adoptions"], dict) or not isinstance(data["history"], list)):
            raise ValueError("schema")
        return data
    except (KeyError, TypeError, ValueError) as exc:
        raise APIError(409, "角色试配记录无法读取，原记录已保留。") from exc


@lru_cache(maxsize=12)
def _adoptions(data_dir, file_stamp):
    data = _read(data_dir)
    return data["adoptions"] if data else {}


def role_bindings(data_dir):
    """Atomic journal replacements invalidate the book-local bindings cache."""
    directory = Path(data_dir).resolve()
    try:
        stat = (directory / "voice-cast.json").stat()
    except FileNotFoundError:
        return {}
    return copy.deepcopy(_adoptions(directory, (stat.st_ino, stat.st_size, stat.st_mtime_ns)))


def role_models(data_dir):
    return {role: value["model"] for role, value in role_bindings(data_dir).items()}


class VoiceCast:
    def __init__(self, workspace, model_ready):
        self.workspace, self.model_ready = workspace, model_ready
        self._state = None
        self._thread = None
        self._wake = threading.Event()

    @property
    def active(self):
        return self._thread is not None and self._thread.is_alive()

    def _book(self, book_id):
        if book_id != self.workspace.config["active"]:
            raise APIError(409, "作品已切换，请重新载入角色列表。")

    def _save(self):
        write_json(self.workspace.directory(self._state["bookId"]) / "voice-cast.json", self._state)

    def _load(self):
        key = self.workspace.config["active"]
        if self._state is not None and self._state["bookId"] == key:
            return
        if self.active:
            raise APIError(409, "上一部作品仍在试配，请先等待当前片段结束。")
        data = _read(self.workspace.directory(key))
        if data and data.get("bookId") != key:
            raise APIError(409, "角色试配记录不属于当前作品。")
        self._state = data or {"version": 1, "bookId": key, "phase": "idle", "queue": [],
                               "candidates": [], "adoptions": {}, "history": [], "stopRequested": False}
        studio = self.workspace.studio
        jobs = {job["id"]: job for job in studio.store["jobs"]}
        for row in self._state["candidates"]:
            job = jobs.get(row.get("jobId"))
            if job and self._matches(row, job):
                Comparison._sync_row(studio, row, job)
            if row["status"] in ("queued", "running"):
                row.update(status="interrupted", error="上次试配中断，可继续未完成角色。")
            if row["status"] == "done" and (not job or not self._matches(row, job)):
                row.update(status="error", error="试听任务记录已缺失，请重新试配。")
                row.pop("url", None)
        if self._state["phase"] == "running":
            self._state.update(phase="stopped", stopRequested=False)

    @staticmethod
    def _matches(row, job):
        return (job.get("comparison") and job.get("model") == row["model"]
                and job.get("chapterId") == row["chapterId"] and job.get("lineId") == row["lineId"])

    def status(self):
        with self.workspace.lock, self.workspace.studio.lock:
            self._load()
            return dict(copy.deepcopy(self._state), active=self.active)

    def _sample(self, studio, chapter_id, line_id, reference_id):
        state, _ = studio._read_chapter(chapter_id)
        line = next((line for line in state["lines"] if line["id"] == line_id), None)
        if not line or not any(c.isalnum() for c in line["text"]):
            raise APIError(422, "代表台词不存在或没有朗读文字。")
        role = next(role for role in state["roles"] if role["id"] == line["role"])
        reference_url = None
        if reference_id is not None:
            from desktop.cast_reference import get_reference
            _, transcript, digest = get_reference(studio.data_dir, role["id"], reference_id)
        else:
            details = studio._voice_details(role, "qwen3")
            if not details:
                return {"id": role["id"], "name": role["name"], "chapterId": chapter_id,
                        "lineId": line_id, "text": line["text"], "ready": False,
                        "error": "请为人物准备参考声线。", "referenceId": None, "referenceUrl": None}
            transcript, digest = details["sampleText"], details["referenceSha256"]
            review = studio._voice_review(dict(state, model="qwen3", roleBindings={}), chapter_id, [line])
            reference_url = review["roles"][0]["sampleUrl"]
        raw = json.dumps([line_id, state["lines"], role, digest, transcript, reference_id],
                         ensure_ascii=False, sort_keys=True).encode("utf-8")
        return {"id": role["id"], "name": role["name"], "chapterId": chapter_id,
                "lineId": line_id, "text": line["text"], "ready": True,
                "referenceId": reference_id, "referenceSha256": digest, "referenceText": transcript, "referenceUrl": reference_url,
                "signature": hashlib.sha256(raw).hexdigest()}

    def selection(self, book_id, chapter_range=None, role_ids=None, only_missing=True,
                  samples=None, model=None, reference_ids=None, role_models=None):
        with self.workspace.lock, self.workspace.studio.lock:
            self._book(book_id)
            self._load()
            studio = self.workspace.studio
            if not studio.book:
                raise APIError(409, "请先导入书稿，再批量试配角色。")
            if model is not None and model not in MODELS:
                raise APIError(400, "未知的试配模型。")
            roles = {r["id"]: r for r in studio.store["library"]["roles"]}
            role_models = {} if role_models is None else role_models
            if not isinstance(role_models, dict):
                raise APIError(400, "人物模型设置须为角色与模型的对应表。")
            if any(key not in roles for key in role_models):
                raise APIError(422, "模型设置包含其他作品或不存在的人物。")
            if any(value not in MODELS for value in role_models.values()):
                raise APIError(400, "人物设置包含未知的配音模型。")
            if role_ids is not None and (not isinstance(role_ids, list) or not role_ids
                    or any(not isinstance(key, str) or key not in roles for key in role_ids)):
                raise APIError(422, "请选择本书已有角色。")
            samples = samples or {}
            reference_ids = reference_ids or {}
            if not isinstance(samples, dict) or not isinstance(reference_ids, dict):
                raise APIError(400, "代表台词或参考声线参数无效。")
            if any(key not in roles for key in set(samples) | set(reference_ids)):
                raise APIError(422, "代表台词或声线不属于本书角色。")
            _, chapters, _ = DesktopBatch._resolve_range(studio, chapter_range)
            wanted = set(role_ids) if role_ids is not None else set(roles)
            found = {}
            for chapter_id in chapters:
                state, _ = studio._read_chapter(chapter_id)
                for line in state["lines"]:
                    key = line["role"]
                    if key in wanted and key not in found and any(c.isalnum() for c in line["text"]):
                        found[key] = (chapter_id, line["id"])
                if wanted <= found.keys():
                    break
            for key, value in samples.items():
                if (not isinstance(value, dict) or value.get("chapterId") not in chapters
                        or not isinstance(value.get("lineId"), str)):
                    raise APIError(422, "指定的代表台词须位于所选章节范围。")
                found[key] = (value["chapterId"], value["lineId"])
            result = []
            for key in roles:
                if key not in wanted or key not in found:
                    continue
                row = self._sample(studio, *found[key], reference_ids.get(key))
                if row["id"] != key:
                    raise APIError(422, "指定台词的说话人与人物不符。")
                target_model = role_models.get(key, model)
                candidates = [c for c in self._state["candidates"] if c["roleId"] == key
                              and c["status"] == "done" and (target_model is None or c["model"] == target_model)
                              and c.get("signature") == row.get("signature")]
                row.update(candidate=copy.deepcopy(candidates[-1]) if candidates else None,
                           model=target_model,
                           adoption=copy.deepcopy(self._state["adoptions"].get(key)),
                           history=[copy.deepcopy(h) for h in self._state["history"] if h["roleId"] == key])
                compatible = any(c["roleId"] == key and c["status"] == "done" and c["model"] == target_model
                                 and c.get("referenceId") == row.get("referenceId")
                                 and c.get("referenceSha256") == row.get("referenceSha256")
                                 for c in self._state["candidates"]) if target_model and row["ready"] else False
                row["needsTrial"] = not candidates and (key in samples or not compatible)
                if not only_missing or row["needsTrial"]:
                    result.append(row)
            return {"bookId": book_id, "roles": result, "model": model,
                    "roleModels": copy.deepcopy(role_models), "chapterRange": chapter_range}

    def start(self, book_id, model=None, chapter_range=None, role_ids=None, only_missing=True,
              samples=None, reference_ids=None, role_models=None):
        with self.workspace.lock, self.workspace.studio.lock:
            self._book(book_id)
            if self.active:
                raise APIError(409, "人物试配正在进行，请先暂停。")
            self.workspace.require_idle()
            selected = self.selection(book_id, chapter_range, role_ids, only_missing, samples,
                                      model, reference_ids, role_models)
            if not selected["roles"]:
                raise APIError(409, "所选角色均已有试听，或所选章节没有这些人物台词。")
            targets = {role["model"] for role in selected["roles"]}
            if None in targets or any(not self.model_ready(target) for target in targets):
                raise APIError(409, "请先为所选人物选择并下载、校验配音模型。")
            rows = []
            for role in selected["roles"]:
                row = dict(role, id=uuid.uuid4().hex, roleId=role["id"], roleName=role["name"],
                           status="queued" if role["ready"] else "error",
                           createdAt=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
                for field in ("candidate", "history", "adoption"):
                    row.pop(field, None)
                rows.append(row)
            state = copy.deepcopy(self._state)
            state["candidates"].extend(rows)
            state.update(phase="running", queue=[r["id"] for r in rows], stopRequested=False)
            self._commit(state)
            self._launch()

    def _commit(self, state):
        write_json(self.workspace.directory(state["bookId"]) / "voice-cast.json", state)
        self._state = state

    def _launch(self):
        self._wake.clear()
        self._thread = threading.Thread(target=self._run, args=(self.workspace.studio,), daemon=True,
                                        name="desktop-voice-cast")
        try:
            self._thread.start()
        except RuntimeError:
            self._state.update(phase="error", error="无法启动试配线程，可继续未完成角色。")
            self._save()
            raise

    def resume(self, book_id):
        with self.workspace.lock:
            self._book(book_id)
            self._load()
            if self.active:
                raise APIError(409, "人物试配正在进行。")
            self.workspace.require_idle()
            rows = [r for r in self._state["candidates"] if r["id"] in self._state["queue"]
                    and r["status"] != "done"]
            if not rows:
                raise APIError(409, "没有待继续的试配角色。")
            if any(not self.model_ready(r["model"]) for r in rows):
                raise APIError(409, "请先下载并校验试配模型。")
            state = copy.deepcopy(self._state)
            ids = {r["id"] for r in rows}
            for row in state["candidates"]:
                if row["id"] in ids:
                    row.update(status="queued")
                    row.pop("error", None)
            state.update(phase="running", stopRequested=False)
            self._commit(state)
            self._launch()

    def stop(self, book_id):
        with self.workspace.lock:
            self._book(book_id)
            self._load()
            if self.active:
                state = dict(self._state, stopRequested=True)
                self._commit(state)
                self._wake.set()

    def _run(self, studio):
        try:
            for candidate_id in tuple(self._state["queue"]):
                with self.workspace.lock, studio.lock:
                    if studio is not self.workspace.studio or self._state["stopRequested"]:
                        self._state.update(phase="stopped", stopRequested=False)
                        self._save()
                        return
                    row = next(r for r in self._state["candidates"] if r["id"] == candidate_id)
                    if row["status"] != "queued":
                        continue
                    try:
                        fresh = self._sample(studio, row["chapterId"], row["lineId"], row.get("referenceId"))
                        if fresh.get("signature") != row.get("signature"):
                            raise APIError(409, "台词或参考声线已变化，请重新试配该角色。")
                        options = {"cast_reference_id": row["referenceId"]} if row.get("referenceId") else {}
                        ticket = studio.create_job({"kind": "line", "lineId": row["lineId"],
                            "modelOverride": row["model"], "rev": studio.store["state"]["rev"]},
                            target_chapter_id=row["chapterId"], **options)
                        row["jobId"] = ticket["id"]
                        job = next(j for j in studio.store["jobs"] if j["id"] == ticket["id"])
                        self._save()
                    except (APIError, ValueError, RuntimeError, OSError) as exc:
                        row.update(status="error", error=str(exc))
                        self._save()
                        continue
                while True:
                    with self.workspace.lock, studio.lock:
                        Comparison._sync_row(studio, row, job)
                        if row["status"] in ("done", "error"):
                            self._save()
                            break
                    self._wake.wait(.3)
                    self._wake.clear()
            with self.workspace.lock:
                rows = [r for r in self._state["candidates"] if r["id"] in self._state["queue"]]
                self._state.update(phase="error" if any(r["status"] == "error" for r in rows) else "done",
                                   stopRequested=False)
                self._save()
        except Exception as exc:
            with self.workspace.lock:
                self._state.update(phase="error", error=str(exc), stopRequested=False)
                self._save()

    def adopt(self, book_id, candidate_ids):
        with self.workspace.lock, self.workspace.studio.lock:
            self._book(book_id)
            self._load()
            if self.active:
                raise APIError(409, "请先完成或暂停人物试配。")
            self.workspace.require_idle()
            if (not isinstance(candidate_ids, list) or not candidate_ids
                    or any(not isinstance(key, str) for key in candidate_ids)):
                raise APIError(400, "请选择要采用的试听版本。")
            selected = [r for r in self._state["candidates"] if r["id"] in candidate_ids]
            if len(selected) != len(set(candidate_ids)) or len({r["roleId"] for r in selected}) != len(selected):
                raise APIError(422, "每个人物只能采用一个已有版本。")
            state = copy.deepcopy(self._state)
            for row in selected:
                if row["status"] != "done":
                    raise APIError(409, "只能采用已成功生成的试听版本。")
                job = next((j for j in self.workspace.studio.store["jobs"] if j["id"] == row.get("jobId")), None)
                verified = dict(row)
                if not job or not self._matches(row, job):
                    raise APIError(409, "该试听任务已缺失，请重新生成。")
                Comparison._sync_row(self.workspace.studio, verified, job)
                fresh = self._sample(self.workspace.studio, row["chapterId"], row["lineId"], row.get("referenceId"))
                if (verified["status"] != "done" or fresh["id"] != row["roleId"]
                        or fresh.get("signature") != row.get("signature")):
                    raise APIError(409, "该试听或参考声线已变化，请重新生成。")
                current = state["adoptions"].get(row["roleId"], {})
                if current.get("candidateId") == row["id"]:
                    continue
                version = {"id": uuid.uuid4().hex, "roleId": row["roleId"], "candidateId": row["id"],
                           "model": row["model"], "referenceId": row.get("referenceId"),
                           "referenceSha256": row["referenceSha256"], "referenceText": fresh["referenceText"],
                           "jobId": row["jobId"], "sampleUrl": verified["url"],
                           "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
                state["history"].append(version)
                state["adoptions"][row["roleId"]] = dict(version, versionId=version["id"])
            self._commit(state)

    def rollback(self, book_id, role_id, version_id="original"):
        with self.workspace.lock, self.workspace.studio.lock:
            self._book(book_id)
            self._load()
            if self.active:
                raise APIError(409, "请先完成或暂停人物试配。")
            self.workspace.require_idle()
            roles = self.workspace.studio.store.get("library", {}).get("roles", [])
            if not any(r["id"] == role_id for r in roles):
                raise APIError(422, "角色不属于当前书籍。")
            if version_id != "original":
                version = next((v for v in self._state["history"] if v["id"] == version_id and v["roleId"] == role_id), None)
                if version is None:
                    raise APIError(404, "没有找到该人物的历史版本。")
                if version.get("candidateId") is not None:
                    studio = self.workspace.studio
                    if version.get("referenceId"):
                        from desktop.cast_reference import get_reference
                        _, transcript, digest = get_reference(studio.data_dir, role_id, version["referenceId"])
                    else:
                        role = next(r for r in roles if r["id"] == role_id)
                        details = studio._voice_details(role, "qwen3") or {}
                        transcript, digest = details.get("sampleText"), details.get("referenceSha256")
                    if digest != version["referenceSha256"] or version.get("referenceText", transcript) != transcript:
                        raise APIError(409, "该历史声线的参考录音或原文已变化，请重新试配。")
                    state = copy.deepcopy(self._state)
                    state["adoptions"][role_id] = dict(version, versionId=version["id"])
                    self._commit(state)
                    return
            state = copy.deepcopy(self._state)
            state["adoptions"].pop(role_id, None)
            state["history"].append({"id": uuid.uuid4().hex, "roleId": role_id, "candidateId": None,
                                     "model": None, "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())})
            self._commit(state)
