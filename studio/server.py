"""Loopback-only studio API. Authentication belongs to the outer reverse proxy.

Invariants: state revisions are monotonic; each job owns an immutable state
snapshot; a single worker calls the renderer; only published MP3 paths are served.
All durable metadata changes are serialized and replaced atomically in one file.
"""

import copy
from contextlib import contextmanager
import errno
import hashlib
import importlib
import json
import math
import mimetypes
import os
from pathlib import Path
import queue
import re
import threading
import time
from http.server import BaseHTTPRequestHandler
from urllib.parse import parse_qs, quote, unquote, urlsplit
import uuid

try:
    from . import acting, engine, story_arc_ai, story_arcs, story_audition, story_brief, story_outline, story_step
    from .local_http import LocalHTTPServer
    from .audio_names import audio_names
    from .library import Book, DESKTOP_MANIFEST_LIMIT, MANIFEST_LIMIT, SAFE_ID, chapter_lines, chapter_number, fingerprint
    from .story_jobs import StoryJobs
    from .story_provider import Profiles, StoryError
    from .story_review import StoryReview
except ImportError:
    import acting
    import engine
    import story_audition
    import story_arcs
    import story_arc_ai
    import story_step
    import story_outline
    import story_brief
    from audio_names import audio_names
    from library import Book, DESKTOP_MANIFEST_LIMIT, MANIFEST_LIMIT, SAFE_ID, chapter_lines, chapter_number, fingerprint
    from local_http import LocalHTTPServer
    from story_jobs import StoryJobs
    from story_provider import Profiles, StoryError
    from story_review import StoryReview


HERE = Path(__file__).resolve().parent
STATE_LIMIT = 4 * 1024 * 1024
IMPORT_LIMIT = 32 * 1024 * 1024
JOB_ID = re.compile(r"^[0-9a-f]{32}$")
_WINDOWS = os.name == "nt"
DESKTOP_MAX_ROLES = 128
DELIVERY_PRESETS = frozenset(engine.scene_prosody.DELIVERIES)


def replace_state_file(source, target):
    """Keep the previous JSON intact while a short-lived Windows reader releases it."""
    for attempt in range(7):
        try:
            os.replace(source, target)
            return
        except PermissionError as exc:
            if not _WINDOWS or getattr(exc, "winerror", None) not in (5, 32, 33) or attempt == 6:
                raise
            time.sleep(0.025 * 2 ** attempt)


@contextmanager
def single_instance(data_dir):
    """Hold an OS lock before loading/mutating state; never unlink its inode."""
    directory = Path(data_dir).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    handle = (directory / ".studio.lock").open("a+b")
    acquired = False
    try:
        if os.name == "nt":
            import msvcrt
            if os.fstat(handle.fileno()).st_size == 0:
                handle.write(b"0")
                handle.flush()
            handle.seek(0)
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as error:
                raise RuntimeError("Another studio process already owns AIREAD_DATA") from error
        else:
            import fcntl
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as error:
                raise RuntimeError("Another studio process already owns AIREAD_DATA") from error
        acquired = True
        yield
    finally:
        if acquired:
            if os.name == "nt":
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        handle.close()


@contextmanager
def render_resource_lock(data_dir, on_wait=None):
    """Share the project's synthesis CPU with its offline recording runner."""
    if _WINDOWS:
        # Windows deployments already serialize synthesis through the sole
        # Studio worker; the offline runner's POSIX flock protocol is absent.
        yield False
        return
    import fcntl

    directory = Path(data_dir).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    handle = (directory / "render-resource.lock").open("a+b")
    acquired = False
    waited = False
    try:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            acquired = True
        except OSError as error:
            if error.errno not in (errno.EACCES, errno.EAGAIN):
                raise
            waited = True
            if on_wait is not None:
                on_wait()
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            acquired = True
        yield waited
    finally:
        if acquired:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        handle.close()


class APIError(Exception):
    def __init__(self, status, message, voice_review=None):
        super().__init__(message)
        self.status = status
        self.voice_review = voice_review


def text(value, field, limit, empty=True):
    if not isinstance(value, str) or len(value) > limit or (not empty and not value.strip()):
        raise APIError(400, "Invalid " + field)
    if "\x00" in value:
        raise APIError(400, "Invalid " + field)
    try:
        value.encode("utf-8")
    except UnicodeError:
        raise APIError(400, "Invalid UTF-8 in " + field)
    return value


def number(value, field, low, high, integer=False):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise APIError(400, "Invalid " + field)
    if not low <= value <= high or not math.isfinite(value):
        raise APIError(400, "Invalid " + field)
    if integer and not isinstance(value, int):
        raise APIError(400, "Invalid " + field)
    return value


def validate_state(value, *, desktop_mode=False):
    if not isinstance(value, dict):
        raise APIError(400, "State must be an object")
    result = {
        "rev": number(value.get("rev"), "revision", 0, 2 ** 53 - 1, True),
        "title": text(value.get("title"), "title", 300),
        "chapter": text(value.get("chapter"), "chapter", 300),
        "model": value.get("model"),
    }
    if result["model"] not in ("q4", "q8", "zipvoice", "qwen3", *(engine.NATIVE_CLONE_MODELS if desktop_mode else ())):
        raise APIError(400, "Invalid model")
    if "draftSourceId" in value:
        source_id = value["draftSourceId"]
        if not isinstance(source_id, str) or not re.fullmatch(r"[0-9a-f]{64}", source_id):
            raise APIError(400, "Invalid draft source ID")
        result["draftSourceId"] = source_id
    roles, lines = value.get("roles"), value.get("lines")
    role_limit = DESKTOP_MAX_ROLES if desktop_mode else 64
    if not isinstance(roles, list) or not 1 <= len(roles) <= role_limit:
        raise APIError(400, f"Provide between 1 and {role_limit} roles")
    if not isinstance(lines, list) or len(lines) > 10000:
        raise APIError(400, "Too many lines")
    result["roles"], result["lines"] = [], []
    role_ids, line_ids = set(), set()
    for role in roles:
        if not isinstance(role, dict):
            raise APIError(400, "Invalid role")
        role_id = text(role.get("id"), "role ID", 100, False)
        if role_id in role_ids:
            raise APIError(400, "Duplicate role ID")
        role_ids.add(role_id)
        traits = text(role.get("traits", ""), "traits", 300)
        result["roles"].append({
            "id": role_id,
            "name": text(role.get("name"), "role name", 80, False),
            "gender": text(role.get("gender", ""), "gender", 40),
            "voice": text(role.get("voice", ""), "voice", 300),
            "traits": traits,
            "speed": number(role.get("speed"), "speed", .65, 1.6),
            "gain": number(role.get("gain"), "gain", -18, 12),
            "pause": number(role.get("pause"), "pause", 0, 2500, True),
            "seed": number(role.get("seed"), "seed", 0, 2147483647, True),
            # This is inert data. The UI must apply color through a style property.
            "color": text(role.get("color", "#c59b62"), "color", 100),
        })
        if "aliases" in role:
            aliases = role["aliases"]
            if not isinstance(aliases, list) or len(aliases) > 64:
                raise APIError(400, "每个角色最多设置 64 个别名。")
            result["roles"][-1]["aliases"] = list(dict.fromkeys(
                text(alias, "alias", 80, False).strip() for alias in aliases))
    for line in lines:
        if not isinstance(line, dict):
            raise APIError(400, "Invalid line")
        line_id = text(line.get("id"), "line ID", 100, False)
        if line_id in line_ids:
            raise APIError(400, "Duplicate line ID")
        line_ids.add(line_id)
        if not isinstance(line.get("role"), str) or line["role"] not in role_ids:
            raise APIError(400, "Unknown line role")
        delivery = line.get("delivery", "auto")
        if not isinstance(delivery, str) or delivery not in DELIVERY_PRESETS:
            raise APIError(400, "Invalid delivery preset")
        clean_line = {
            "id": line_id, "role": line["role"],
            "text": text(line.get("text"), "line text", 20000),
            "direction": text(line.get("direction", ""), "direction", 2000),
        }
        if "delivery" in line:
            clean_line["delivery"] = delivery
        try:
            clean_line.update(acting.fields(line))
        except ValueError as error:
            raise APIError(400, str(error)) from error
        if type(line.get("storyLocked", False)) is not bool:
            raise APIError(400, "台本锁定标记必须是布尔值")
        if line.get("storyLocked"):
            clean_line["storyLocked"] = True
        result["lines"].append(clean_line)
    return result


class Studio:
    def __init__(self, data_dir, model_root, renderer=None, start_worker=True, desktop_mode=None):
        self.data_dir = Path(data_dir).resolve()
        self.model_root = Path(model_root).resolve()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.store_path = self.data_dir / "studio.json"
        self.lock = threading.RLock()
        self._render_settled = threading.Condition(self.lock)
        self.queue = queue.Queue()
        self.closed = False
        self.story = StoryJobs(self)
        self.desktop_mode = (os.environ.get("AIREAD_DESKTOP") == "1"
                             if desktop_mode is None else bool(desktop_mode))
        self.story_review = StoryReview(self.story, validate_state, DESKTOP_MAX_ROLES if self.desktop_mode else 64)
        self.desktop_renderer = None
        if self.desktop_mode:
            try:
                from .desktop_render import DesktopRenderer
            except ImportError:
                from desktop_render import DesktopRenderer
            self.desktop_renderer = DesktopRenderer(self.model_root, self.data_dir)
        self.renderer = renderer or self.desktop_renderer
        self.chapter_exporter = None
        self.worker = None
        if self.store_path.exists():
            with self.store_path.open(encoding="utf-8") as handle:
                self.store = json.load(handle)
            self.store["state"] = validate_state(self.store["state"], desktop_mode=self.desktop_mode)
            if not isinstance(self.store.get("jobs"), list):
                raise ValueError("Invalid persisted jobs")
        else:
            seed_path = HERE / "seed.json"
            if seed_path.exists() and not self.desktop_mode:
                with seed_path.open(encoding="utf-8") as handle:
                    seed = json.load(handle)
            else:
                seed = {"rev": 0, "title": "有声书工作台", "chapter": "第一章",
                        "model": "q4", "roles": [{"id": "narrator", "name": "旁白",
                        "gender": "", "voice": "", "traits": "", "speed": 1,
                        "gain": 0, "pause": 300, "seed": 42, "color": "#c59b62"}],
                        "lines": []}
            seed.setdefault("rev", 0)
            if self.desktop_mode:
                seed["model"] = "qwen3"
            self.store = {"state": validate_state(seed, desktop_mode=self.desktop_mode), "preview": seed.get("preview"), "jobs": []}
        # Approval is local to this editable book, independent of chapter revisions.
        # Imported references and historical productions are never user approval.
        self.store.setdefault("voiceReviewBookId", uuid.uuid4().hex)
        self.store.setdefault("voiceApprovals", {})
        # A crashed synthesis cannot safely resume midway or silently be repeated.
        for job in self.store["jobs"]:
            if job.get("status") in ("queued", "running"):
                job.update(status="failed", error="任务因服务重启中断，请重新生成")
        self.book = None
        manifest = self.data_dir / "library-book.json"
        if manifest.is_file():
            self.book = Book(manifest, max_bytes=DESKTOP_MANIFEST_LIMIT if self.desktop_mode else MANIFEST_LIMIT)
            base = {"rev": 0, "title": self.book.title, "chapter": "", "model": "q8",
                    "roles": self.book.roles, "lines": []}
            validate_state(base, desktop_mode=self.desktop_mode)
            for chapter in self.book.chapters.values():
                if "lines" in chapter:
                    validate_state(dict(base, chapter=chapter["name"], lines=chapter["lines"]), desktop_mode=self.desktop_mode)
            library = self.store.get("library")
            if library and library["id"] != self.book.id:
                raise ValueError("Library ID changed; preserve/migrate the existing library explicitly")
            if not library:
                # Keep the original editable demo as well as its published audio.
                self.store["library"] = {"id": self.book.id, "activeChapterId": None,
                    "roles": copy.deepcopy(self.book.roles), "chapters": {},
                    "previousState": copy.deepcopy(self.store["state"]),
                    "previousPreview": copy.deepcopy(self.store.get("preview"))}
            elif any(chapter_id not in self.book.chapters for chapter_id in library["chapters"]):
                raise ValueError("Manifest removed a saved library chapter")
        self._save()
        if start_worker:
            self.worker = threading.Thread(target=self._work, daemon=True, name="studio-renderer")
            self.worker.start()

    def _save(self):
        temporary = self.store_path.with_suffix(".tmp")
        with temporary.open("w", encoding="utf-8") as handle:
            json.dump(self.store, handle, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
            handle.flush()
            os.fsync(handle.fileno())
        replace_state_file(temporary, self.store_path)

    def models(self):
        if self.desktop_mode:
            return self.desktop_renderer.models()
        models = [{"id": kind, "label": label,
                 "available": (self.model_root / "models" / filename).is_file()}
                for kind, label, filename in (
                    ("q4", "Breeze 2 · Q4", "breeze-tts-2-q4_k.gguf"),
                    ("q8", "Breeze 2 · Q8", "breeze-tts-2-q8_0.gguf"))]
        zip_root = self.model_root / "studio" / "zipvoice"
        interpreters = [zip_root / directory / executable for directory in ("venv", ".venv")
                        for executable in ("bin/python", "Scripts/python.exe")]
        zip_ready = ((zip_root / "model" / "ready").is_file() and
                     any(path.is_file() for path in interpreters))
        models.append({"id": "zipvoice", "label": "ZipVoice 声线复用 · CPU", "available": zip_ready})
        try:
            engine.qwen_files(self.model_root)
            qwen_ready = True
        except RuntimeError:
            qwen_ready = False
        models.append({"id": "qwen3", "label": "Qwen3 全角色 · CPU", "available": qwen_ready})
        return models

    @staticmethod
    def _public_job(job):
        row = copy.deepcopy({key: value for key, value in job.items() if key != "snapshot"})
        if job.get("url") and job.get("kind") in ("chapter", "line"):
            row["downloadName"] = audio_names(job)[1]
        return row

    def _public_jobs(self):
        return [self._public_job(job) for job in reversed(self.store["jobs"])]

    def voice_sample(self, role):
        if not SAFE_ID.fullmatch(role["id"]):
            return None
        if self.desktop_mode or self.store["state"]["model"] == "qwen3" or engine.qwen_cast_role(role, self.data_dir):
            identity, _ = engine._identity(role)
            folder = self.data_dir / "voice-anchors" / identity
            target = folder / "sample.mp3"
            url = "/audio/voices/" + role["id"] + "/" + identity + ".mp3"
            if self.desktop_mode and not target.is_file():
                try:
                    anchor = json.loads((folder / "anchor.json").read_text(encoding="utf-8"))
                    marker = json.loads((folder / "qwen3.json").read_text(encoding="utf-8"))
                    name = anchor["audio"]
                    if (anchor["identity"] != identity or not re.fullmatch(r"[0-9a-f]{32}\.wav", name)
                            or marker.get("version") != 1 or marker["sha256"] != anchor["sha256"]):
                        return None
                    target = folder / name
                    url = "/audio/voices/" + role["id"] + "/" + identity + ".wav"
                except (ValueError, OSError, TypeError, KeyError, AttributeError):
                    return None
        else:
            target = self.data_dir / "voice-samples" / (role["id"] + ".mp3")
            url = "/audio/voices/" + role["id"] + ".mp3"
        return (url, target) if target.is_file() else None

    def state(self):
        with self.lock:
            result = copy.deepcopy(self.store["state"])
            result.update(preview=copy.deepcopy(self.store.get("preview")),
                          models=self.models(), jobs=self._public_jobs())
            library = self.store.get("library")
            result.update(chapterId=library.get("activeChapterId") if library else None,
                          libraryId=library["id"] if library else None)
            if self.book and result["chapterId"]:
                _, published = self._chapter_jobs(result["chapterId"])
                result["preview"] = self._chapter_preview(result["chapterId"],
                                                          published.get(result["chapterId"]), result)
            result["roleSamples"] = {}
            for role in result["roles"]:
                sample = self.voice_sample(role)
                if sample:
                    result["roleSamples"][role["id"]] = sample[0]
            result["voiceReview"] = self._voice_review(result, result["chapterId"])
            return result

    def _voice_scope(self, state, chapter_id):
        library = self.store.get("library")
        if library and chapter_id:
            return "library:" + library["id"]
        return "draft:" + self.store["voiceReviewBookId"] + ":" + state.get("draftSourceId", state["title"])

    def _voice_details(self, role, model):
        return engine.voice_sample_details(role, model, data_dir=self.data_dir)

    def _cast_for(self, lines):
        if not self.desktop_mode:
            return {}
        from desktop.voice_cast import role_bindings
        active = role_bindings(self.data_dir)
        ids = {line["role"] for line in lines}
        return {key: binding for key, binding in active.items() if key in ids}

    def _with_cast(self, state):
        bindings = self._cast_for(state["lines"])
        clean = {key: value for key, value in state.items() if key not in ("roleBindings", "comparisonReferences")}
        if bindings:
            clean["roleBindings"] = bindings
        return clean

    def validate_generation_model(self, model):
        if (not self.desktop_mode or not isinstance(model, str)
                or model not in ("script", "qwen3", *engine.NATIVE_CLONE_MODELS)):
            raise APIError(422, "请选择按台本调度或有效的本地配音模型")
        return model

    def _with_generation_model(self, state, model, *, role_ids=None, chapter_id=None):
        """Apply an explicit engine to a job snapshot, preserving its references."""
        if model == "script":
            return state
        bindings = copy.deepcopy(state.get("roleBindings", {}))
        if role_ids is None:
            for binding in bindings.values():
                binding["model"] = model
            return dict(state, model=model, roleBindings=bindings)
        selected = set(role_ids)
        lines = [line for line in state["lines"] if line["role"] in selected]
        self._require_confirmed_voices(state, chapter_id, lines)
        scope = self._voice_scope(state, chapter_id)
        speaking = {line["role"] for line in lines if engine._has_speech(line["text"])}
        for role in state["roles"]:
            role_id = role["id"]
            if role_id not in speaking:
                continue
            if role_id in bindings:
                bindings[role_id]["model"] = model
                continue
            details = self._voice_details(role, "qwen3")
            if details is None:
                raise APIError(409, "请先准备人物参考声线：" + role["name"])
            token = self._voice_token(scope, role, "qwen3", details)
            bindings[role_id] = {"model": model, "referenceSha256": details["referenceSha256"],
                                 "referenceText": details.get("sampleText", ""),
                                 "versionId": token, "generationApprovalToken": token}
        return dict(state, roleBindings=bindings)

    @staticmethod
    def _voice_token(scope, role, model, details):
        identity, _ = engine._identity(role)
        # These engines clone the same immutable Qwen WAV; confirming that
        # reference once is independent of the synthesis engine used later.
        model = "qwen3" if model in engine.NATIVE_CLONE_MODELS else model
        encoded = json.dumps([scope, role["id"], model, identity,
            details["referenceSha256"], details["sampleSha256"], details.get("sampleText", "")],
            ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    def _voice_review(self, state, chapter_id, lines=None, scope=None):
        """Only real speech needs a voice; approvals bind the exact audible source."""
        scope = scope or self._voice_scope(state, chapter_id)
        speaking = {line["role"] for line in (state["lines"] if lines is None else lines)
                    if engine._has_speech(line["text"])}
        rows = []
        bindings = state.get("roleBindings")
        if bindings is None:
            bindings = self._cast_for(state["lines"] if lines is None else lines)
        for role in state["roles"]:
            if role["id"] not in speaking:
                continue
            identity, _ = engine._identity(role)
            row = {"roleId": role["id"], "name": role["name"], "identity": identity,
                   "status": "missing", "sampleUrl": None, "sampleToken": None}
            binding = bindings.get(role["id"])
            if binding:
                if binding.get("referenceId"):
                    from desktop.cast_reference import get_reference
                    _, transcript, sha = get_reference(self.data_dir, role["id"], binding["referenceId"])
                else:
                    original = self._voice_details(role, "qwen3")
                    sha = original and original["referenceSha256"]
                    transcript = original and original["sampleText"]
                approval = binding.get("generationApprovalToken")
                if (sha == binding["referenceSha256"] and binding.get("referenceText", transcript) == transcript
                        and (approval is None or approval in self.store["voiceApprovals"])):
                    row.update(status="confirmed", sampleToken=binding["versionId"], boundModel=binding.get("model"))
                    if binding.get("jobId"):
                        row["sampleUrl"] = "/audio/" + binding["jobId"] + ".mp3"
                rows.append(row)
                continue
            details = self._voice_details(role, state["model"])
            if details:
                token = self._voice_token(scope, role, state["model"], details)
                extension = Path(details["samplePath"]).suffix.lower()
                role_key = hashlib.sha256(role["id"].encode("utf-8")).hexdigest()
                row.update(sampleToken=token, sampleText=details.get("sampleText", ""),
                           sampleUrl="/audio/voices/review/" + state["model"] + "/" + role_key + "/" + token + extension,
                           status="confirmed" if token in self.store["voiceApprovals"] else "ready")
            rows.append(row)
        library = self.store.get("library")
        script_model = None
        if self.desktop_mode and self.book and chapter_id in self.book.chapters:
            script_model = self.book.chapters[chapter_id].get("model") or self.book.model
        return {"libraryId": library["id"] if library and chapter_id else None,
                "chapterId": chapter_id, "model": state["model"], "roles": rows,
                "scriptModel": script_model,
                "pendingCount": sum(row["status"] != "confirmed" for row in rows)}

    def _review_target(self, chapter_id=None):
        if chapter_id is not None:
            if not isinstance(chapter_id, str):
                raise APIError(400, "Invalid chapter ID")
            state, _ = self._read_chapter(chapter_id)
            return state, chapter_id
        library = self.store.get("library")
        return self.store["state"], library.get("activeChapterId") if library else None

    def voice_review(self, chapter_id=None):
        with self.lock:
            state, chapter_id = self._review_target(chapter_id)
            return self._voice_review(state, chapter_id)

    def _check_review_request(self, payload):
        if not isinstance(payload, dict):
            raise APIError(400, "Invalid voice review request")
        revision = number(payload.get("rev"), "revision", 0, 2 ** 53 - 1, True)
        if self.closed:
            raise APIError(409, "工作区已关闭，请重新打开作品")
        if revision != self.store["state"]["rev"]:
            raise APIError(409, "内容已更新，请保存或刷新后重试")
        state, chapter_id = self._review_target(payload.get("chapterId"))
        library = self.store.get("library")
        library_id = library["id"] if library and chapter_id else None
        if "libraryId" in payload and payload["libraryId"] != library_id:
            raise APIError(409, "当前作品已切换，请重新打开声线设置")
        return state, chapter_id

    def confirm_voice(self, payload):
        with self.lock:
            state, chapter_id = self._check_review_request(payload)
            review = self._voice_review(state, chapter_id)
            selected = payload.get("samples") if "samples" in payload else [payload]
            if not isinstance(selected, list) or not selected or len(selected) > len(review["roles"]):
                raise APIError(400, "请选择当前章节已就绪的声线")
            rows = {row["roleId"]: row for row in review["roles"]}
            additions = {}
            for item in selected:
                if not isinstance(item, dict) or not isinstance(item.get("roleId"), str):
                    raise APIError(400, "声线确认参数无效")
                row = rows.get(item["roleId"])
                if row is None:
                    raise APIError(400, "当前章节没有该角色的有声台词")
                token = item.get("sampleToken")
                if not token or token != row["sampleToken"]:
                    raise APIError(409, "声线已变更或尚未就绪，请核对后重新确认", review)
                if token not in self.store["voiceApprovals"]:
                    additions[token] = {"roleId": row["roleId"],
                        "confirmedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
            if additions:
                self.store["voiceApprovals"].update(additions)
                try:
                    self._save()
                except Exception:
                    for token in additions:
                        self.store["voiceApprovals"].pop(token)
                    raise
            result = self.state()
            result["voiceReview"] = self._voice_review(state, chapter_id)
            return result

    def prepare_voices(self, payload):
        with self.lock:
            state, chapter_id = self._check_review_request(payload)
            review = self._voice_review(state, chapter_id)
            selected = payload.get("roleIds")
            allowed = {row["roleId"] for row in review["roles"]}
            if selected is not None and (not isinstance(selected, list) or not selected
                    or any(not isinstance(role_id, str) or role_id not in allowed for role_id in selected)):
                raise APIError(400, "请选择当前章节有台词的角色")
            requested = set(selected) if selected is not None else allowed
            role_ids = [row["roleId"] for row in review["roles"]
                        if row["roleId"] in requested and row["status"] == "missing"]
            if not role_ids:
                return {"id": None, "voiceReview": review}
            # Desktop clone engines share exact Qwen/imported references. A
            # missing reference is designed by Qwen, independent of the job's
            # selected dialogue engine; existing references need no model load.
            if self.desktop_mode:
                state = dict(state, model="qwen3")
            if not any(model["id"] == state["model"] and model["available"] for model in self.models()):
                if self.desktop_mode:
                    raise APIError(422, "生成新人物参考声线需要 Qwen3，请先在「本地模型」安装并校验，或为角色导入参考音并采用")
                raise APIError(422, "所选模型尚未安装")
            scope = self._voice_scope(state, chapter_id)
            for job in self.store["jobs"]:
                if (job.get("kind") == "voices" and job["status"] in ("queued", "running")
                        and job.get("voiceScope") == scope and job.get("roleIds") == role_ids
                        and job["snapshot"]["model"] == state["model"]
                        and job["snapshot"]["roles"] == state["roles"]):
                    return {"id": job["id"], "voiceReview": review}
            if sum(job["status"] in ("queued", "running") for job in self.store["jobs"]) >= 32:
                raise APIError(429, "任务队列已满")
            job_id = uuid.uuid4().hex
            job = {"id": job_id, "kind": "voices", "status": "queued", "progress": 0,
                   "total": len(role_ids), "label": "等待准备人物声线", "roleIds": role_ids,
                   "createdAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                   "model": state["model"], "snapshot": copy.deepcopy(state),
                   "voiceScope": scope, "chapterId": chapter_id,
                   "libraryId": review["libraryId"]}
            self.store["jobs"].append(job)
            try:
                self._save()
            except Exception:
                self.store["jobs"].pop()
                raise
            self.queue.put(job_id)
            return {"id": job_id, "voiceReview": review}

    def _require_confirmed_voices(self, state, chapter_id, lines=None, scope=None):
        review = self._voice_review(state, chapter_id, lines, scope)
        if review["pendingCount"]:
            names = "、".join(row["name"] for row in review["roles"] if row["status"] != "confirmed")
            raise APIError(409, "请先确认人物声线：" + names, review)

    def review_audio(self, url):
        """Resolve only current book/cast references, including an unopened chapter."""
        with self.lock:
            match = re.fullmatch(r"/audio/voices/review/(q4|q8|zipvoice|qwen3|indextts2|indextts25|cosyvoice3|voxcpm1)/([0-9a-f]{64})/([0-9a-f]{64})\.(wav|mp3)", url)
            if match is None:
                raise APIError(404, "Voice sample unavailable")
            model, role_key, sample_token, extension = match.groups()
            state, chapter_id = self._review_target()
            candidates = [(state, chapter_id)] if state["model"] == model else []
            library = self.store.get("library")
            if self.book and library:
                # A chapter's model may differ from the model in the active editor.
                candidates.append((dict(state, roles=library["roles"], model=model),
                                   next(iter(self.book.chapters))))
            for candidate, target_chapter in candidates:
                scope = self._voice_scope(candidate, target_chapter)
                for role in candidate["roles"]:
                    if hashlib.sha256(role["id"].encode("utf-8")).hexdigest() != role_key:
                        continue
                    details = self._voice_details(role, candidate["model"])
                    if details:
                        token = self._voice_token(scope, role, candidate["model"], details)
                        target = Path(details["samplePath"])
                        if token == sample_token and target.suffix.lower() == "." + extension:
                            return target
            raise APIError(404, "Voice sample unavailable")

    def chapter_has_speech(self, chapter_id):
        saved = self.store["library"]["chapters"].get(chapter_id)
        chapter = saved["state"] if saved else self.book.chapters[chapter_id]
        if "lines" in chapter:
            return any(engine._has_speech(line["text"]) for line in chapter["lines"])
        return engine._has_speech(chapter["text"])

    def library(self, *, summary=False):
        with self.lock:
            result, _, published = self._catalog_metadata()
            if summary:
                for row in result["chapters"]:
                    row["hasSpeech"] = self.chapter_has_speech(row["id"])
                return result
            for row in result["chapters"]:
                preview = self._chapter_preview(row["id"], published.get(row["id"]))
                if preview:
                    row["preview"] = preview
            return result

    def _chapter_jobs(self, chapter_id=None):
        """Index available chapter audio in one pass without reading manuscripts."""
        latest, published = {}, {}
        if self.book is None:
            return latest, published
        for job in reversed(self.store["jobs"]):
            target = job.get("chapterId")
            if (job.get("libraryId") != self.book.id or job.get("kind") != "chapter"
                    or target not in self.book.chapters or (chapter_id is not None and target != chapter_id)):
                continue
            latest.setdefault(target, job)
            if target not in published and self._published_chapter(job):
                published[target] = job
            if chapter_id is not None and target in published:
                break
        return latest, published

    def _chapter_metadata(self, chapter_id, latest, published):
        chapter = self.book.chapters[chapter_id]
        saved = self.store["library"]["chapters"].get(chapter_id)
        return {"id": chapter_id, "name": chapter["name"], "charCount": len(chapter["text"]),
                "chapterNumber": chapter_number(chapter_id, chapter["name"]),
                "prepared": bool(saved), "lineCount": len(saved["state"]["lines"]) if saved else
                len(chapter["lines"]) if "lines" in chapter else None,
                "unassignedQuotes": saved.get("unassignedQuotes", 0) if saved else None,
                "audioStatus": "generated" if published else "ungenerated",
                "status": latest["status"] if latest else "unrendered"}

    def _catalog_metadata(self):
        latest, published = self._chapter_jobs()
        rows = [self._chapter_metadata(chapter_id, latest.get(chapter_id), published.get(chapter_id))
                for chapter_id in self.book.chapters] if self.book else []
        result = {"id": self.book.id if self.book else None, "title": self.book.title if self.book else "",
                  "activeChapterId": self.store.get("library", {}).get("activeChapterId") if self.book else None,
                  "chapters": rows,
                  "counts": {"all": len(rows), "generated": len(published),
                             "ungenerated": len(rows) - len(published)}}
        return result, latest, published

    @staticmethod
    def _publication_stale(state, source_hash, snapshot):
        if not source_hash:
            return None
        if fingerprint(state) == source_hash:
            return False
        # Existing publications include the entire book cast in their fingerprint.
        # Compare with the original cast if every role used in this chapter still
        # matches; a later chapter can introduce or edit its own characters.
        original_roles = snapshot.get("roles")
        if isinstance(original_roles, list) and original_roles != state["roles"]:
            used_ids = {line["role"] for line in state["lines"]}
            def used_cast(roles):
                return {role["id"]: role for role in roles if isinstance(role, dict) and role.get("id") in used_ids}
            if used_cast(original_roles) == used_cast(state["roles"]):
                return fingerprint(dict(state, roles=original_roles)) != source_hash
        return True

    def _chapter_preview(self, chapter_id, published, state=None):
        """Use the same playable render and content identity in every interface."""
        if published is None:
            return None
        if state is None:
            state, _ = self._read_chapter(chapter_id)
        elif self.desktop_mode and "model" in self.book.chapters[chapter_id]:
            state = dict(state, model=self.book.chapters[chapter_id]["model"])
        snapshot = published.get("snapshot")
        if not isinstance(snapshot, dict):
            snapshot = {}
        source_hash = published.get("sourceContentHash", published.get("contentHash"))
        if not source_hash and snapshot:
            try:
                source_hash = fingerprint(snapshot)
            except (KeyError, TypeError):
                pass
        stale = self._publication_stale(self._with_cast(state), source_hash, snapshot)
        url = "/audio/" + published["id"] + ".mp3"
        saved = self.store["library"]["chapters"].get(chapter_id)
        previous = saved.get("preview") if saved else None
        preview = copy.deepcopy(previous) if previous and previous.get("url") == url else {}
        preview.update(url=url, jobId=published["id"], duration=published.get("duration"),
                       title=published.get("chapter", state["chapter"]), contentHash=source_hash, stale=stale,
                       rev=state["rev"] if stale is False else snapshot.get("rev"))
        return preview

    def _published_chapter(self, job):
        """An unsuccessful retry never hides a previously published chapter."""
        job_id = job.get("id")
        if (job.get("status") != "done" or not isinstance(job_id, str)
                or not JOB_ID.fullmatch(job_id) or job.get("chapterId") not in self.book.chapters):
            return False
        target = (self.data_dir / "jobs" / job_id / "audio.mp3").resolve()
        try:
            target.relative_to(self.data_dir)
            return target.is_file() and target.stat().st_size > 0
        except (ValueError, OSError):
            return False

    def _read_chapter(self, chapter_id):
        """Materialize one chapter without selecting it or writing durable state.

        Callers hold self.lock so shared cast and manuscript form one snapshot.
        Unprepared chapters use the same deterministic segmentation as the editor.
        """
        if self.book is None or chapter_id not in self.book.chapters:
            raise APIError(404, "Unknown library chapter")
        library = self.store["library"]
        saved = library["chapters"].get(chapter_id)
        if saved:
            state = self._chapter_state(chapter_id)
            if self.desktop_mode:
                state["model"] = self.book.chapters[chapter_id].get("model", state["model"])
            return state, saved.get("unassignedQuotes", 0)
        chapter = self.book.chapters[chapter_id]
        lines, unassigned = chapter_lines(chapter_id, chapter, library["roles"],
                                          library.get("storySplitExceptions", {}))
        state = {"rev": self.store["state"]["rev"], "title": self.book.title,
                 "chapter": chapter["name"], "model": chapter.get("model", self.store["state"]["model"]) if self.desktop_mode else self.book.model or self.store["state"]["model"],
                 "roles": copy.deepcopy(library["roles"]), "lines": lines}
        return state, unassigned

    def chapter_catalog(self, query):
        with self.lock:
            result, _, published = self._catalog_metadata()
            rows = result.pop("chapters")
            audio_status = query.get("audioStatus", "all")
            if audio_status not in ("all", "generated", "ungenerated"):
                raise APIError(400, "Invalid audioStatus")
            search = query.get("q", "").strip().casefold()
            numeric_query = int(search) if re.fullmatch(r"[0-9]+", search) else None
            has_matching_chapter = numeric_query is not None and any(row["chapterNumber"] == numeric_query for row in rows)
            rows = [dict(row, number=index + 1) for index, row in enumerate(rows)
                    if (audio_status == "all" or row["audioStatus"] == audio_status)
                    and (not search or (numeric_query is None and search in row["name"].casefold())
                         or (numeric_query is not None and numeric_query ==
                             (row["chapterNumber"] if has_matching_chapter else index + 1)))]
            result["libraryId"] = result.pop("id")
            result.update(self._page(rows, query, 50, 200))
            result["chapters"] = result.pop("items")
            for row in result["chapters"]:
                preview = self._chapter_preview(row["id"], published.get(row["id"]))
                if preview:
                    row["preview"] = preview
            return result

    def chapter_detail(self, chapter_id, query):
        with self.lock:
            state, unassigned = self._read_chapter(chapter_id)
            role_id = query.get("roleId", "")
            if role_id and not any(role["id"] == role_id for role in state["roles"]):
                raise APIError(400, "Unknown roleId")
            search = query.get("q", "").strip().casefold()
            counts = dict.fromkeys((role["id"] for role in state["roles"]), 0)
            rows = []
            for index, line in enumerate(state["lines"]):
                counts[line["role"]] += 1
                if (not role_id or line["role"] == role_id) and (not search or search in line["text"].casefold()):
                    rows.append(dict(line, number=index + 1))
            latest, published = self._chapter_jobs(chapter_id)
            chapter = self._chapter_metadata(chapter_id, latest.get(chapter_id), published.get(chapter_id))
            preview = self._chapter_preview(chapter_id, published.get(chapter_id), state)
            if preview:
                chapter["preview"] = preview
            chapter.update(lineCount=len(state["lines"]), unassignedQuotes=unassigned)
            result = {"libraryId": self.book.id, "chapter": chapter,
                      "rev": state["rev"], "model": state["model"],
                      "roles": [dict(role, lineCount=counts[role["id"]]) for role in state["roles"]]}
            result.update(self._page(rows, query, 100, 500))
            result["lines"] = result.pop("items")
            return result

    @staticmethod
    def _page(rows, query, default_limit, maximum_limit):
        values = {}
        for name, default, low, high in (("offset", 0, 0, 10 ** 7),
                                          ("limit", default_limit, 1, maximum_limit)):
            value = query.get(name, str(default))
            if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,8}", value) or not low <= int(value) <= high:
                raise APIError(400, "Invalid " + name)
            values[name] = int(value)
        offset, limit = values["offset"], values["limit"]
        return {"items": rows[offset:offset + limit], "total": len(rows),
                "offset": offset, "limit": limit, "hasMore": offset + limit < len(rows)}

    def _chapter_state(self, chapter_id):
        library = self.store["library"]
        saved = library["chapters"][chapter_id]["state"]
        state = dict(copy.deepcopy(saved), rev=self.store["state"]["rev"], roles=copy.deepcopy(library["roles"]))
        state.pop("roleBindings", None)
        state.pop("comparisonReferences", None)
        if self.desktop_mode:
            state["model"] = self.store["state"]["model"]
        return state

    def _retain_active(self):
        library = self.store.get("library")
        if not library or not library.get("activeChapterId"):
            return
        saved = library["chapters"][library["activeChapterId"]]
        saved["state"] = {key: copy.deepcopy(value) for key, value in self.store["state"].items()
                          if key not in ("roles", "rev", "roleBindings", "comparisonReferences")}
        saved["preview"] = copy.deepcopy(self.store.get("preview"))

    def open_chapter(self, payload):
        if not isinstance(payload, dict):
            raise APIError(400, "Invalid chapter request")
        revision = number(payload.get("rev"), "revision", 0, 2 ** 53 - 1, True)
        chapter_id = payload.get("chapterId")
        with self.lock:
            if self.book is None or not isinstance(chapter_id, str) or chapter_id not in self.book.chapters:
                raise APIError(404, "Unknown library chapter")
            if revision != self.store["state"]["rev"]:
                raise APIError(409, "内容已更新，请保存或刷新后重试")
            library = self.store["library"]
            if chapter_id == library["activeChapterId"]:
                return self.state()
            if self.story.active and library["activeChapterId"] is None:
                raise APIError(409, "请先暂停自由剧本的分析，再打开书中章节。")
            # Keep job objects stable: the renderer holds references while this
            # transaction runs under the lock, and resumes after rollback.
            previous = {"state": self.store["state"], "preview": self.store.get("preview"),
                        "library": copy.deepcopy(library)}
            try:
                if library["activeChapterId"] is None:
                    library["previousState"] = copy.deepcopy(self.store["state"])
                    library["previousPreview"] = copy.deepcopy(self.store.get("preview"))
                self._retain_active()
                if chapter_id not in library["chapters"]:
                    proposed, unassigned = self._read_chapter(chapter_id)
                    if self.desktop_mode:
                        proposed["model"] = self.store["state"]["model"]
                    clean = validate_state(proposed, desktop_mode=self.desktop_mode)
                    library.get("storySplitExceptions", {}).pop(chapter_id, None)
                    library["chapters"][chapter_id] = {"state": {key: value for key, value in clean.items()
                        if key not in ("roles", "rev")}, "preview": None, "unassignedQuotes": unassigned}
                library["activeChapterId"] = chapter_id
                self.store["state"] = self._chapter_state(chapter_id)
                self.store["state"]["rev"] = revision + 1
                _, published = self._chapter_jobs(chapter_id)
                self.store["preview"] = self._chapter_preview(chapter_id, published.get(chapter_id), self.store["state"])
                self._save()
            except Exception:
                self.store.update(previous)
                raise
            return self.state()

    def put_state(self, payload):
        clean = validate_state(payload, desktop_mode=self.desktop_mode)
        with self.lock:
            if clean["rev"] != self.store["state"]["rev"]:
                raise APIError(409, "内容已更新，请刷新后重试")
            if "draftSourceId" not in clean and "draftSourceId" in self.store["state"]:
                clean["draftSourceId"] = self.store["state"]["draftSourceId"]
            library = self.store.get("library")
            active = library.get("activeChapterId") if library else None
            if (self.story.active and not active and
                    self._voice_scope(clean, None) != self._voice_scope(self.store["state"], None)):
                raise APIError(409, "请先暂停当前剧本的分析，再切换书稿。")
            if "chapterId" in payload and payload["chapterId"] != active:
                raise APIError(409, "章节已切换，请刷新后重试")
            if active:
                role_ids = {role["id"] for role in clean["roles"]}
                if any(line["role"] not in role_ids for chapter_id, chapter in library["chapters"].items()
                       if chapter_id != active for line in chapter["state"]["lines"]):
                    raise APIError(400, "其他章节仍在使用该角色，请保留角色")
                if any(line["role"] not in role_ids for chapter_id, chapter in self.book.chapters.items()
                       if chapter_id != active and chapter_id not in library["chapters"] for line in chapter.get("lines", [])):
                    raise APIError(400, "预设章节仍在使用该角色，请保留角色")
            clean["rev"] += 1
            previous = {"state": self.store["state"]}
            if library:
                previous["library"] = copy.deepcopy(library)
            self.store["state"] = clean
            try:
                if active:
                    library["roles"] = copy.deepcopy(clean["roles"])
                    self._retain_active()
                self._save()
            except Exception:
                self.store.update(previous)
                raise
            return self.state()

    def jobs(self):
        with self.lock:
            return {"jobs": self._public_jobs()}

    def job_status(self, job_id):
        """A single progress card should not poll the entire production history."""
        with self.lock:
            job = next((item for item in reversed(self.store["jobs"]) if item["id"] == job_id), None)
            if job is None:
                raise APIError(404, "本书中没有这条生成记录。")
            return self._public_job(job)

    def cues(self, job_id):
        """Return playback offsets only for a published, immutable render."""
        with self.lock:
            job = next((job for job in self.store["jobs"] if job["id"] == job_id and job["status"] == "done"), None)
            if job is None or not JOB_ID.fullmatch(job_id):
                raise APIError(404, "Cue mapping unavailable")
            audio = self.data_dir / "jobs" / job_id / "audio.mp3"
            snapshot = job.get("snapshot")
            if (not audio.is_file() or audio.stat().st_size == 0 or not isinstance(snapshot, dict)
                    or not isinstance(snapshot.get("lines"), list)):
                raise APIError(404, "Cue mapping unavailable")
            duration = job["duration"]
            line_ids = {line["id"] for line in snapshot["lines"]}
            result = {"jobId": job_id, "url": "/audio/" + job_id + ".mp3",
                      "chapterId": job.get("chapterId"), "libraryId": job.get("libraryId")}
        source = self.data_dir / "jobs" / job_id / "qc.json"
        if not source.is_file() or source.stat().st_size > 8 * 1024 * 1024:
            raise APIError(404, "Cue mapping unavailable")
        try:
            with source.open(encoding="utf-8") as handle:
                qc = json.load(handle)
            rows = qc["cues"]
            if not isinstance(rows, list) or len(rows) > 10000:
                raise ValueError("Invalid cue count")
            clean = []
            for index, cue in enumerate(rows):
                if cue["lineId"] not in line_ids or not isinstance(cue.get("pauseOnly"), bool):
                    raise ValueError("Invalid cue")
                start = number(cue["start"], "cue start", 0, duration + .05)
                end = number(cue["end"], "cue end", start, duration + .05)
                row = {"index": index, "lineId": cue["lineId"],
                       "roleId": text(cue["roleId"], "cue role", 100, False),
                       "start": start, "end": end, "pauseOnly": cue["pauseOnly"]}
                if cue.get("speechDuration") is not None:
                    row["speechDuration"] = number(cue["speechDuration"], "speech duration", 0, end - start + .05)
                clean.append(row)
            result["cues"] = clean
            return result
        except (ValueError, KeyError, TypeError, APIError) as error:
            raise APIError(422, "Cue mapping is invalid") from error

    def create_job(self, payload, *, target_chapter_id=None, cast_reference_id=None, recast_from=None,
                   story_sample=None):
        """Queue one immutable snapshot; desktop batches may target another chapter.

        target_chapter_id and story_sample are internal, never read from HTTP payloads.
        It does not select or change the editor's current chapter or revision.
        """
        if not isinstance(payload, dict) or payload.get("kind") not in ("line", "chapter"):
            raise APIError(400, "Invalid job kind")
        revision = number(payload.get("rev"), "revision", 0, 2 ** 53 - 1, True)
        comparison = "modelOverride" in payload
        audition = payload.get("voiceAudition")
        if "voiceAudition" in payload and (not comparison or not isinstance(audition, dict)
                or target_chapter_id is not None or cast_reference_id is not None):
            raise APIError(400, "请从声线确认窗口选择一个本机模型试听。")
        if story_sample and (comparison or recast_from is not None or not self.desktop_mode
                             or payload["kind"] != "line"):
            raise APIError(400, "候选台本仅可在桌面版逐句试听。")
        override = payload.get("modelOverride")
        generation_model = payload.get("generationModel", "script")
        if "generationModel" in payload:
            self.validate_generation_model(generation_model)
            if comparison:
                raise APIError(400, "试听试配与正式生成须分别选择模型")
        if comparison and (not self.desktop_mode or payload["kind"] != "line" or
                           override not in ("qwen3", *engine.NATIVE_CLONE_MODELS)):
            raise APIError(400, "模型对照仅支持桌面版逐句生成及已支持的克隆模型")
        with self.lock:
            if self.closed:
                raise APIError(409, "工作区已关闭，请刷新后重试")
            state = self.store["state"]
            if revision != state["rev"]:
                raise APIError(409, "内容已更新，请保存后重试")
            unassigned = 0
            if target_chapter_id is not None:
                if not self.desktop_mode or (payload["kind"] != "chapter" and not comparison and not story_sample):
                    raise APIError(400, "Target chapters are only supported by desktop chapter batches")
                state, unassigned = self._read_chapter(target_chapter_id)
                state = validate_state(state, desktop_mode=self.desktop_mode)
            elif self.desktop_mode and self.book is not None:
                active_chapter = self.store["library"].get("activeChapterId")
                if active_chapter and "model" in self.book.chapters[active_chapter]:
                    state = dict(state, model=self.book.chapters[active_chapter]["model"])
            if comparison:
                # Keep the full chapter in the immutable snapshot for identical
                # beat/context planning, while never editing the active state.
                state = dict(state, model=override)
            source_state = state
            lines = state["lines"]
            line_id = payload.get("lineId")
            if story_sample:
                trial = story_sample["line"]
                original = next((line for line in lines if line["id"] == line_id), None)
                if (not original or original.get("storyLocked") or trial["id"] != line_id
                        or trial["text"] != original["text"]):
                    raise APIError(409, "本句已变化，请重新核对。")
                lines = [trial if line is original else line for line in lines]
                state = validate_state(dict(state, lines=lines), desktop_mode=True)
                lines = state["lines"]
            if payload["kind"] == "line":
                lines = [line for line in lines if line["id"] == line_id]
                if not lines:
                    raise APIError(400, "Unknown line ID")
            if not any(line["text"].strip() for line in lines):
                raise APIError(400, "没有可生成的台词")
            line_limit = engine.DESKTOP_MAX_LINES if self.desktop_mode else engine.MAX_LINES
            if len(lines) > line_limit or sum(len(line["text"].strip()) for line in lines) > 40000:
                raise APIError(422, f"每次最多生成{line_limit}条台词、40000字，请缩短章节或逐句生成")
            if any(len(line["text"].strip()) > 2400 or len(line["direction"].strip()) > 300 for line in lines):
                raise APIError(422, "单条台词最多2400字，表演指示最多300字，请拆分台词")
            library = self.store.get("library")
            chapter_id = target_chapter_id or (library.get("activeChapterId") if library else None)
            voice_scope = self._voice_scope(state, chapter_id)
            if audition is not None:
                # Only the active script line may be previewed, with the exact
                # reference shown in the dialog. This does not approve a voice.
                role_id = lines[0]["role"]
                review = self._voice_review(self.store["state"], chapter_id, lines)
                row = next((r for r in review["roles"] if r["roleId"] == role_id), None)
                if (not row or not row["sampleToken"] or row["sampleToken"] != audition.get("sampleToken")
                        or role_id != audition.get("roleId") or chapter_id != audition.get("chapterId")
                        or review["libraryId"] != audition.get("libraryId")):
                    raise APIError(409, "试听的台词或声线已变化，请重新选择。")
                cast_reference_id = self._cast_for(lines).get(role_id, {}).get("referenceId")
                audition = {"roleId": role_id, "sampleToken": row["sampleToken"], "rev": revision}
                for existing in reversed(self.store["jobs"]):
                    if (existing.get("voiceAudition") == audition and existing.get("lineId") == line_id
                            and existing.get("model") == override and existing.get("chapterId") == chapter_id
                            and existing.get("libraryId") == review["libraryId"]
                            and (existing["status"] in ("queued", "running") or
                                 (existing["status"] == "done" and JOB_ID.fullmatch(existing["id"])
                                  and (self.data_dir / "jobs" / existing["id"] / "audio.mp3").is_file()))):
                        return {"id": existing["id"]}
            if comparison and cast_reference_id is not None:
                from desktop.cast_reference import get_reference
                role_id = lines[0]["role"]
                _, transcript, sha = get_reference(self.data_dir, role_id, cast_reference_id)
                state = dict(state, roleBindings={role_id: {"model": override, "referenceId": cast_reference_id,
                                                            "referenceSha256": sha}})
                references = {role_id: {"referenceId": cast_reference_id, "sampleText": transcript, "referenceSha256": sha}}
            else:
                references = self._comparison_references(state, lines) if comparison else None
            if not comparison:
                state = self._with_cast(state)
                source_cast = state
                state = self._with_generation_model(state, generation_model,
                    role_ids=recast_from[1] if recast_from is not None else None, chapter_id=chapter_id)
                if recast_from is not None:
                    previous, recast_roles = recast_from
                    untouched = {line["role"] for line in lines} - set(recast_roles)
                    def unchanged_cast(snapshot):
                        return {r["id"]: r for r in snapshot["roles"] if r["id"] in untouched}
                    if previous.get("lines") != state["lines"] or unchanged_cast(previous) != unchanged_cast(state):
                        raise APIError(409, "章节台词或其他角色设定已编辑，请核对后用「生成本章」制作新版。")
                    bindings = {key: value for key, value in previous.get("roleBindings", {}).items() if key in untouched}
                    bindings.update({key: value for key, value in state.get("roleBindings", {}).items() if key in recast_roles})
                    state = dict(state, roleBindings=bindings, model=previous["model"])
                    previous_source = previous.get("generationSource", previous)
                    source_bindings = {key: value for key, value in previous_source.get("roleBindings", {}).items()
                                       if key in untouched}
                    source_bindings.update({key: value for key, value in source_cast.get("roleBindings", {}).items()
                                            if key in recast_roles})
                    source_model = source_cast["model"]
                    if untouched - previous_source.get("roleBindings", {}).keys():
                        source_model = previous_source["model"]
                    source_cast = dict(source_cast, model=source_model, roleBindings=source_bindings)
                self._require_confirmed_voices(state, chapter_id, lines, voice_scope)
                if generation_model != "script" or recast_from is not None:
                    state = dict(state, generationSource={"model": source_cast["model"],
                        "roleBindings": copy.deepcopy(source_cast.get("roleBindings", {}))})
            used_models = {state.get("roleBindings", {}).get(line["role"], {}).get("model", state["model"])
                           for line in lines if engine._has_speech(line["text"])}
            available = {row["id"] for row in self.models() if row["available"]}
            if used_models - available:
                raise APIError(422, "所选模型尚未安装")
            if sum(job["status"] in ("queued", "running") for job in self.store["jobs"]) >= 32:
                raise APIError(429, "任务队列已满")
            job_id = uuid.uuid4().hex
            job = {"id": job_id, "kind": payload["kind"], "status": "queued",
                   "progress": 0, "total": len(lines), "label": "等待生成",
                   "createdAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                   "model": state["model"], "snapshot": copy.deepcopy(state),
                   "voiceScope": voice_scope}
            if "generationModel" in payload:
                job["generationModel"] = generation_model
            if not comparison and (generation_model != "script" or recast_from is not None):
                # An intentional engine override is not a manuscript edit.
                job["sourceContentHash"] = fingerprint(source_cast)
            if comparison:
                job["comparison"] = True
                if audition is not None:
                    job["voiceAudition"] = audition
                    job["label"] = "等待声线试读"
                job["snapshot"]["comparisonReferences"] = references
            if story_sample:
                job["storySample"] = story_sample["detail"]
                job["snapshot"].update(auditionKey=story_sample["key"],
                                       auditionReference=story_sample["reference"])
            prepared = False
            if library and chapter_id:
                job.update(libraryId=library["id"], chapterId=chapter_id,
                           chapter=state["chapter"], contentHash=fingerprint(state))
                if not comparison and not story_sample and target_chapter_id is not None and chapter_id not in library["chapters"]:
                    # Only materialize the single chapter being queued. The
                    # existing completion path can publish it without selection.
                    library["chapters"][chapter_id] = {"state": {key: copy.deepcopy(value)
                        for key, value in source_state.items() if key not in ("roles", "rev", "roleBindings", "comparisonReferences")},
                        "preview": None, "unassignedQuotes": unassigned}
                    prepared = True
            if payload["kind"] == "line":
                job["lineId"] = line_id
            self.store["jobs"].append(job)
            try:
                self._save()
            except Exception:
                self.store["jobs"].pop()
                if prepared:
                    library["chapters"].pop(chapter_id)
                raise
            self.queue.put(job_id)
            return {"id": job_id}

    def _comparison_references(self, state, lines):
        """Bind explicit A/B requests to existing exact Qwen references only.

        This checks imported speaker binding, never creates a voice or an
        approval. Worker-time equality prevents a replacement changing a take.
        """
        speaking = {line["role"] for line in lines if engine._has_speech(line["text"])}
        references = {}
        for role in state["roles"]:
            if role["id"] not in speaking:
                continue
            details = self._voice_details(role, "qwen3")
            if details is None:
                raise APIError(409, "对照需要已绑定人物的原 Qwen 参考音：" + role["name"])
            references[role["id"]] = {key: details[key] for key in
                ("identity", "referenceSha256", "sampleText")}
        return references

    def close_worker(self):
        """Stop an idle consumer before switching a desktop workspace.

        The caller must hold its workspace-switch lock. The Studio lock closes
        the create_job race; active jobs are never cancelled or replayed here.
        """
        with self.lock:
            if any(job["status"] in ("queued", "running") for job in self.store["jobs"]):
                raise RuntimeError("请等待当前工作区生成任务结束后再切换")
            if self.closed:
                return
            self.closed = True
            self.story.close()
            worker = self.worker
            if worker is not None:
                self.queue.put(None)
        if worker is not None:
            worker.join(timeout=5)
            if worker.is_alive():
                raise RuntimeError("工作区后台线程未能退出")

    def wait_for_render(self, job, timeout=2.0):
        """Wait without the workspace lock. Checking under the same lock avoids missed finishes."""
        with self._render_settled:
            return self._render_settled.wait_for(
                lambda: job["status"] not in ("queued", "running"), timeout=timeout)

    def _work(self):
        while True:
            job_id = self.queue.get()
            try:
                if job_id is None:
                    return
                self._render(job_id)
            except Exception:
                # A storage failure must not kill the sole consumer forever.
                # If storage recovers, subsequent jobs may still be processed.
                with self.lock:
                    job = next(job for job in self.store["jobs"] if job["id"] == job_id)
                    job.update(status="failed", label="生成失败", error="任务记录写入失败，请检查存储空间")
                    self._render_settled.notify_all()
            finally:
                # An idle book may be closed while the caller still holds the
                # Studio lock. Never reacquire it after settling a job or on None.
                self.queue.task_done()

    def _commit_render(self, job):
        """Publish and wake waiters atomically under the Studio lock."""
        try:
            self._save()
        except Exception:
            # The outer handler will record failure. A polling client must
            # never see a completed job in between these two attempts.
            job["status"] = "running"
            raise
        if job["status"] == "done" and job["kind"] == "chapter" and self.chapter_exporter:
            # Never export an uncommitted render. A copy failure must not mark
            # the already durable internal chapter as failed or trigger new TTS.
            try:
                source = self.data_dir / "jobs" / job["id"] / "audio.mp3"
                job["outputName"] = self.chapter_exporter(job, source).name
            except (OSError, ValueError, RuntimeError) as exc:
                job["outputError"] = "成品另存失败，可在存储设置中重新导出。" + str(exc)[:240]
            try:
                self._save()
            except OSError:
                # The playback record was committed above. Retain the export
                # result in memory even if the disk filled during the copy.
                pass
        self._render_settled.notify_all()

    def _render(self, job_id):
        with self.lock:
            job = next(job for job in self.store["jobs"] if job["id"] == job_id)
            job.update(status="running", label="准备模型")
            snapshot = copy.deepcopy(job["snapshot"])
            # A desktop job was just committed as queued. Both queued and
            # running recover as interrupted on restart. Persist the next
            # distinct state (failure or publication), not this transient label.
            if not self.desktop_mode:
                self._save()
        job_dir = self.data_dir / "jobs" / job_id
        try:
            job_dir.mkdir(parents=True, exist_ok=True)
            def progress(current, total, label):
                current = number(current, "progress", 0, 1000000)
                total = number(total, "total", 1, 1000000)
                with self.lock:
                    job.update(progress=min(current, total), total=total,
                               label=text(str(label), "label", 300))
                    # A desktop book can have hundreds of completed chapter snapshots.
                    # Progress is read live; enqueue, failure and publication remain durable.
                    if not self.desktop_mode:
                        self._save()
            render = self.renderer or engine.render
            self.story.wait_for_reader(lambda: progress(0, job["total"], "等待本机情节模型保存当前分段"))
            def waiting_for_recording():
                with self.lock:
                    job.update(label="等待章节录制释放CPU")
                    self._save()
            with render_resource_lock(self.data_dir, waiting_for_recording) as waited:
                if waited:
                    with self.lock:
                        job.update(label="准备模型")
                        self._save()
                if job["kind"] == "voices":
                    roles = {role["id"]: role for role in snapshot["roles"]}
                    for index, role_id in enumerate(job["roleIds"]):
                        role = roles[role_id]
                        def sample_progress(current, total, label):
                            progress(index, len(job["roleIds"]), label)
                        progress(index, len(job["roleIds"]), "准备声线 · " + role["name"])
                        engine.prepare_voice_sample(role, snapshot["model"], job_dir,
                                                    sample_progress, backend=self.desktop_renderer)
                        if self._voice_details(role, snapshot["model"]) is None:
                            raise RuntimeError("人物声线试听未保存成功，请重试")
                    with self.lock:
                        job.update(status="done", label="声线已就绪，请试听并确认", progress=job["total"])
                        self._commit_render(job)
                    return
                lines = snapshot["lines"]
                if job["kind"] == "line":
                    lines = [line for line in lines if line["id"] == job["lineId"]]
                with self.lock:
                    if job.get("comparison"):
                        if not snapshot.get("roleBindings") and self._comparison_references(snapshot, lines) != snapshot.get("comparisonReferences"):
                            raise RuntimeError("对照参考声线已改变，请重新发起对照")
                    elif job.get("storySample"):
                        checked = self._voice_review(snapshot, job.get("chapterId"), lines, job.get("voiceScope"))
                        if (checked["pendingCount"] or len(checked["roles"]) != 1
                                or checked["roles"][0]["sampleToken"] != snapshot["auditionReference"]):
                            raise RuntimeError("试听声线已变化，请重新选择。")
                    else:
                        self._require_confirmed_voices(snapshot, job.get("chapterId"), lines,
                                                       job.get("voiceScope"))
                result = render(snapshot, job["kind"], job.get("lineId"), job_dir, progress)
            if not (job_dir / "audio.mp3").is_file() or (job_dir / "audio.mp3").stat().st_size == 0:
                raise RuntimeError("生成器未产生音频")
            duration = number(result.get("duration"), "duration", 0, 864000)
            metrics = {key: number(result[key], key, 0, 10 ** 12)
                       for key in ("elapsed", "peakMemoryMiB") if result.get(key) is not None}
            for key in ("integratedLufs", "truePeakDbtp", "loudnessTargetLufs"):
                if key in result:
                    metrics[key] = number(result[key], key, -200, 100) if result[key] is not None else None
            for key in ("cueCount", "cacheHits"):
                if key in result:
                    metrics[key] = number(result[key], key, 0, 1000000, True)
            if "manualGainPreserved" in result:
                if not isinstance(result["manualGainPreserved"], bool):
                    raise ValueError("Invalid manual gain measurement")
                metrics["manualGainPreserved"] = result["manualGainPreserved"]
            if result.get("memoryMeasurement") is not None:
                metrics["memoryMeasurement"] = text(result["memoryMeasurement"], "memory measurement", 100)
            peaks = result.get("peaks")
            if isinstance(peaks, list) and 0 < len(peaks) <= 256:
                try:
                    peaks = [float(number(value, "peak", 0, 1)) for value in peaks]
                except APIError:
                    peaks = None
            else:
                peaks = None
            if job["kind"] == "chapter" and self.chapter_exporter:
                progress(job["total"], job["total"], "正在保存成品")
            with self.lock:
                previous_preview = self.store.get("preview")
                chapter_record = None
                previous_chapter_preview = None
                job.update(status="done", label="生成完成", progress=job["total"],
                           duration=duration, url="/audio/" + job_id + ".mp3")
                job.update(metrics)
                library = self.store.get("library")
                if job["kind"] == "chapter" and job.get("chapterId") and library and job.get("libraryId") == library["id"]:
                    chapter_record = library["chapters"].get(job["chapterId"])
                    if chapter_record:
                        previous_chapter_preview = chapter_record.get("preview")
                preview = {"url": job["url"], "duration": duration,
                                              "title": snapshot["chapter"] or snapshot["title"],
                                              "rev": snapshot["rev"]}
                if peaks is not None:
                    preview["peaks"] = peaks
                if chapter_record:
                    # A chapter switch changes the global revision, not content.
                    # Older renders remain accessible in jobs but cannot replace
                    # a current chapter preview after manuscript/cast edits.
                    if self._publication_stale(self._with_cast(self._read_chapter(job["chapterId"])[0]),
                                               job.get("sourceContentHash", job["contentHash"]), snapshot) is False:
                        preview["contentHash"] = job["contentHash"]
                        chapter_record["preview"] = copy.deepcopy(preview)
                        if library["activeChapterId"] == job["chapterId"]:
                            preview["rev"] = self.store["state"]["rev"]
                            self.store["preview"] = preview
                elif not job.get("chapterId") and job["kind"] == "chapter" and not (library and library.get("activeChapterId")) and self.store["state"]["rev"] == snapshot["rev"]:
                    self.store["preview"] = preview
                try:
                    self._commit_render(job)
                except Exception:
                    self.store["preview"] = previous_preview
                    if chapter_record:
                        chapter_record["preview"] = previous_chapter_preview
                    raise
        except Exception as error:
            with self.lock:
                job.update(status="failed", label="生成失败", error=str(error)[:1000])
                self._commit_render(job)


class Server(LocalHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, studio, web_root=None, handler_class=None, *, profiles=None):
        if address[0] != "127.0.0.1":
            raise ValueError("Studio must bind to 127.0.0.1")
        self.studio = studio
        self.profiles = profiles if profiles is not None else Profiles()
        self.web_root = Path(web_root or HERE / "web").resolve()
        super().__init__(address, handler_class or Handler)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "AIReadStudio/1"

    def setup(self):
        super().setup()
        self.connection.settimeout(30)

    def handle_one_request(self):
        self._body_started = False
        super().handle_one_request()
        # An early rejection (e.g. a stale book header) can precede the TCP
        # packet carrying the JSON body. Closing with unread data on Windows
        # can reset the connection and hide the 409 from the editor. Drain only
        # small, framed requests, after sending the error and releasing locks.
        if (not self.close_connection or self._body_started or
                getattr(self, "command", None) not in ("POST", "PUT") or
                not hasattr(self, "headers") or self.headers.get("Transfer-Encoding")):
            return
        length = self.headers.get("Content-Length", "")
        if not re.fullmatch(r"[0-9]{1,5}", length) or int(length) > 65536:
            return
        remaining = int(length)
        deadline = time.monotonic() + .25
        try:
            while remaining and (timeout := deadline - time.monotonic()) > 0:
                self.connection.settimeout(timeout)
                part = self.rfile.read1(remaining)
                if not part:
                    break
                remaining -= len(part)
        except OSError:
            pass  # The response was already sent.

    def log_message(self, format, *args):
        # Avoid logging manuscript data, query strings, or authentication headers.
        pass

    def _json(self, payload, status=200):
        body = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if self.close_connection:
            self.send_header("Connection", "close")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _origin(self):
        if self.headers.get("Sec-Fetch-Site", "").lower() == "cross-site":
            raise APIError(403, "Cross-site requests are forbidden")
        origin = self.headers.get("Origin")
        if origin:
            parsed = urlsplit(origin)
            if parsed.scheme not in ("http", "https") or parsed.netloc.lower() != self.headers.get("Host", "").lower():
                raise APIError(403, "Origin does not match host")

    def _body(self, limit):
        if self.headers.get("Transfer-Encoding"):
            raise APIError(400, "Chunked bodies are unsupported")
        length = self.headers.get("Content-Length")
        if length is None or not length.isdigit():
            raise APIError(411, "Content-Length required")
        length = int(length)
        if length > limit:
            raise APIError(413, "Request body too large")
        self._body_started = True
        body = self.rfile.read(length)
        if len(body) != length:
            raise APIError(400, "Incomplete body")
        return body

    def _payload(self, limit=STATE_LIMIT):
        if self.headers.get_content_type() != "application/json":
            raise APIError(415, "Use application/json")
        try:
            return json.loads(self._body(limit).decode("utf-8"),
                              parse_constant=lambda value: (_ for _ in ()).throw(ValueError(value)))
        except (UnicodeError, ValueError, RecursionError):
            raise APIError(400, "Invalid JSON")

    def _query(self, raw_query, allowed):
        values = parse_qs(raw_query, keep_blank_values=True, max_num_fields=16,
                          encoding="utf-8", errors="strict")
        if any(key not in allowed or len(value) != 1 for key, value in values.items()):
            raise APIError(400, "Unknown or repeated query parameter")
        result = {key: value[0] for key, value in values.items()}
        if "q" in result:
            text(result["q"], "query", 120)
        if "roleId" in result:
            text(result["roleId"], "role ID", 100)
        return result

    def do_GET(self):
        self._dispatch()

    def do_HEAD(self):
        self._dispatch()

    def do_PUT(self):
        self._dispatch()

    def do_POST(self):
        self._dispatch()

    def _story(self, path, query, studio):
        jobs, profiles = studio.story, self.server.profiles
        if self.command in ("GET", "HEAD") and path == "/api/story/status":
            args = self._query(query, {"compact"})
            return self._json(dict(jobs.status(args.get("compact") == "1"), profile=profiles.public()))
        if self.command in ("GET", "HEAD") and path == "/api/story/review":
            args = self._query(query, {"chapterId", "proposalId"})
            return self._json(studio.story_review.read(args.get("chapterId"), args.get("proposalId")))
        if self.command != "POST":
            raise StoryError("不支持的制本操作。", 405)
        if query:
            raise StoryError("制本参数只接受 JSON 请求体。")
        body = self._payload(STATE_LIMIT if path in (
            "/api/story/apply", "/api/story/draft", "/api/story/batch-preview",
            "/api/story/arcs", "/api/story/arc-trial", "/api/story/recast") else 16384)
        if not isinstance(body, dict):
            raise StoryError("制本参数需要 JSON 对象。")
        if path == "/api/story/profile":
            if jobs.active:
                raise StoryError("请先暂停制本，再修改服务。", 409)
            return self._json(profiles.replace(body))
        if path == "/api/story/models":
            if jobs.active:
                raise StoryError("请先暂停制本，再读取服务模型。", 409)
            return self._json(profiles.list_models(body))
        if path == "/api/story/check":
            return self._json(profiles.check(body.get("profileId")))
        if path == "/api/story/brief":
            return self._json(story_brief.edit(jobs, body))
        if path == "/api/story/arcs":
            return self._json(story_arcs.edit(jobs, body))
        if path == "/api/story/arc-proof":
            return self._json(story_arcs.proof(jobs, body))
        if path == "/api/story/arc-trial":
            return self._json(story_arcs.trial(jobs, body))
        if path == "/api/story/arc-plan":
            return self._json(story_arc_ai.plan(jobs, body, profiles))
        if path == "/api/story/arc-suggest":
            return self._json(story_arc_ai.suggest(jobs, body, profiles))
        if path == "/api/story/recast":
            return self._json(studio.story_review.recast(body))
        if path == "/api/story/plan":
            return self._json(jobs.plan(body, profiles))
        if path == "/api/story/replan":
            return self._json(jobs.replan(body, profiles))
        if path == "/api/story/step-result":
            return self._json(story_step.read(jobs, body))
        if path == "/api/story/start":
            return self._json(jobs.start(body, profiles), 202)
        if path == "/api/story/pause":
            return self._json(jobs.pause(body), 202)
        if path == "/api/story/resume":
            return self._json(jobs.resume(body, profiles), 202)
        if path == "/api/story/draft":
            return self._json(studio.story_review.save_draft(body))
        if path in ("/api/story/audition-options", "/api/story/audition"):
            render = path == "/api/story/audition"
            result = story_audition.handle(studio, body, render=render,
                                           ready=getattr(self.server, "model_ready", None))
            return self._json(result, 202 if render and not result["reused"] else 200)
        if path == "/api/story/outline":
            return self._json(story_outline.explore(jobs, body))
        if path == "/api/story/batch-preview":
            return self._json(studio.story_review.preview(body))
        if path == "/api/story/apply":
            return self._json(studio.story_review.apply(body))
        if path == "/api/story/undo":
            return self._json(studio.story_review.undo(body))
        raise StoryError("未知制本操作。", 404)

    def _dispatch(self):
        try:
            parsed = urlsplit(self.path)
            if parsed.scheme or parsed.netloc:
                raise APIError(400, "Use a relative request target")
            path = unquote(parsed.path, errors="strict")
            studio = self.server.studio
            if self.command in ("POST", "PUT"):
                self._origin()
            if path.startswith("/api/story/"):
                return self._story(path, parsed.query, studio)
            if path == "/api/state" and self.command in ("GET", "HEAD"):
                return self._json(studio.state())
            if path == "/api/state" and self.command == "PUT":
                return self._json(studio.put_state(self._payload()))
            if path == "/api/voice-review" and self.command in ("GET", "HEAD"):
                query = self._query(parsed.query, {"chapterId"})
                return self._json(studio.voice_review(query.get("chapterId")))
            if path == "/api/voice-review/prepare" and self.command == "POST":
                return self._json(studio.prepare_voices(self._payload()), 202)
            if path == "/api/voice-review/confirm" and self.command == "POST":
                return self._json(studio.confirm_voice(self._payload()))
            if path == "/api/library" and self.command in ("GET", "HEAD"):
                return self._json(studio.library(summary=parse_qs(parsed.query).get("summary") == ["1"]))
            if path == "/api/v1/library/chapters" and self.command in ("GET", "HEAD"):
                return self._json(studio.chapter_catalog(self._query(parsed.query,
                                  {"audioStatus", "q", "offset", "limit"})))
            chapter_route = re.fullmatch(r"/api/v1/library/chapters/([A-Za-z0-9][A-Za-z0-9_-]{0,99})", path)
            if chapter_route and self.command in ("GET", "HEAD"):
                return self._json(studio.chapter_detail(chapter_route[1], self._query(parsed.query,
                                  {"roleId", "q", "offset", "limit"})))
            if path == "/api/library/open" and self.command == "POST":
                return self._json(studio.open_chapter(self._payload()))
            if path == "/api/jobs" and self.command in ("GET", "HEAD"):
                return self._json(studio.jobs())
            if path == "/api/jobs" and self.command == "POST":
                return self._json(studio.create_job(self._payload()), 202)
            job_route = re.fullmatch(r"/api/jobs/([0-9a-f]{32})", path)
            if job_route and self.command in ("GET", "HEAD"):
                return self._json(studio.job_status(job_route[1]))
            cue_route = re.fullmatch(r"/api/jobs/([0-9a-f]{32})/cues", path)
            if cue_route and self.command in ("GET", "HEAD"):
                return self._json(studio.cues(cue_route[1]))
            if path == "/api/import" and self.command == "POST":
                name = parse_qs(parsed.query).get("name", ["book.txt"])[0]
                name = text(name, "filename", 250, False)
                data = self._body(IMPORT_LIMIT)
                if not data:
                    raise APIError(400, "Empty book")
                try:
                    module = importlib.import_module(".book_import", __package__) if __package__ else importlib.import_module("book_import")
                    result = module.parse_book(data, name)
                    result["draftSourceId"] = hashlib.sha256(data).hexdigest()
                except (ValueError, UnicodeError) as error:
                    raise APIError(400, str(error)[:500])
                return self._json(result)
            if self.command not in ("GET", "HEAD"):
                raise APIError(405, "Method not allowed")
            if path.startswith("/audio/"):
                download_name = None
                filename = path[len("/audio/"):]
                review_audio = re.fullmatch(r"voices/review/(q4|q8|zipvoice|qwen3|indextts2|indextts25|cosyvoice3|voxcpm1)/([0-9a-f]{64})/([0-9a-f]{64})\.(wav|mp3)", filename)
                if review_audio:
                    target = studio.review_audio(path)
                elif filename.startswith("voices/") and filename.endswith((".mp3", ".wav")):
                    with studio.lock:
                        roles = studio.store["state"]["roles"] + studio.store.get("library", {}).get("roles", [])
                        samples = [studio.voice_sample(role) for role in roles]
                        sample = next((item for item in samples if item and item[0] == path), None)
                        if sample is None:
                            raise APIError(404, "Voice sample unavailable")
                    target = sample[1]
                elif filename == "demo.mp3":
                    target = studio.data_dir / "media" / "demo.mp3"
                elif filename.endswith(".mp3") and JOB_ID.fullmatch(filename[:-4]):
                    with studio.lock:
                        job = next((item for item in studio.store["jobs"]
                                    if item["id"] == filename[:-4] and item["status"] == "done"), None)
                        if job is None:
                            raise APIError(404, "Audio unavailable")
                        download_name = audio_names(job)[1]
                    target = studio.data_dir / "jobs" / filename[:-4] / "audio.mp3"
                else:
                    raise APIError(404, "Audio unavailable")
                return self._file(target, "audio/wav" if target.suffix == ".wav" else "audio/mpeg", studio.data_dir, download_name)
            relative = "index.html" if path == "/" else path.lstrip("/")
            if relative not in ("index.html", "style.css", "app.js") and not relative.startswith("assets/"):
                raise APIError(404, "Not found")
            target = self.server.web_root / relative
            content_type = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
            return self._file(target, content_type, self.server.web_root)
        except StoryError as error:
            self.close_connection = True
            self._json({"error": str(error)}, error.status)
        except APIError as error:
            self.close_connection = True
            payload = {"error": str(error)}
            if error.voice_review is not None:
                payload["voiceReview"] = error.voice_review
            self._json(payload, error.status)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            self.close_connection = True
        except (ValueError, UnicodeError):
            self.close_connection = True
            self._json({"error": "Invalid request"}, 400)
        except Exception:
            self.close_connection = True
            self._json({"error": "Internal server error"}, 500)

    def _file(self, target, content_type, boundary, download_name=None):
        target, boundary = Path(target).resolve(), Path(boundary).resolve()
        try:
            target.relative_to(boundary)
        except ValueError:
            raise APIError(404, "Not found")
        if not target.is_file():
            raise APIError(404, "Not found")
        # Open before headers so errors never produce a partial successful response.
        with target.open("rb") as handle:
            size = os.fstat(handle.fileno()).st_size
            start, end, status = 0, size - 1, 200
            range_header = self.headers.get("Range")
            if range_header:
                match = re.fullmatch(r"bytes=(\d*)-(\d*)", range_header.strip())
                if not match or not any(match.groups()) or size == 0:
                    return self._range_error(size)
                left, right = match.groups()
                if left:
                    start = int(left)
                    end = min(int(right), size - 1) if right else size - 1
                else:
                    count = int(right)
                    if count <= 0:
                        return self._range_error(size)
                    start, end = max(0, size - count), size - 1
                if start > end or start >= size:
                    return self._range_error(size)
                status = 206
            length = max(0, end - start + 1)
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(length))
            self.send_header("Accept-Ranges", "bytes")
            if download_name:
                self.send_header("Content-Disposition", "inline; filename*=UTF-8''" + quote(download_name, safe=""))
            self.send_header("Cache-Control", "no-cache")
            self.send_header("X-Content-Type-Options", "nosniff")
            if status == 206:
                self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, size))
            self.end_headers()
            if self.command != "HEAD":
                handle.seek(start)
                remaining = length
                while remaining:
                    chunk = handle.read(min(65536, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)

    def _range_error(self, size):
        self.send_response(416)
        self.send_header("Content-Range", "bytes */%d" % size)
        self.send_header("Content-Length", "0")
        self.end_headers()


def main():
    data_dir = Path(os.environ.get("AIREAD_DATA", str(HERE / "data")))
    model_root = Path(os.environ.get("AIREAD_ROOT", str(HERE.parent)))
    port = int(os.environ.get("AIREAD_PORT", "18648"))
    if not 1 <= port <= 65535:
        raise ValueError("Invalid AIREAD_PORT")
    with single_instance(data_dir):
        studio = Studio(data_dir, model_root)
        server = Server(("127.0.0.1", port), studio)
        # Native renderers and external media tools never need an analysis key.
        os.environ.pop("AIREAD_STORY_KEY", None)
        print("AIRead Studio listening on 127.0.0.1:%d" % port, flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            studio.story.close()
            server.server_close()


if __name__ == "__main__":
    main()
