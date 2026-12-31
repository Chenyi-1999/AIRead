"""Own one locally configured foreground transcription worker."""

from contextlib import nullcontext
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import threading
import time
import uuid


STATUS_LIMIT = 4096
RUN_ID = re.compile(r"[0-9a-f]{32}")
HEARTBEAT_PHASES = {"starting", "idle", "running", "completed", "failed"}
TOKEN_ENV = {"AIREAD_ASR_READ_TOKEN", "AIREAD_ASR_OPERATOR_TOKEN", "AIREAD_ASR_LOG_TOKEN"}


class ControlError(Exception):
    def __init__(self, status: int, code: str):
        super().__init__(code)
        self.status = status
        self.code = code


def _iso_time(timestamp):
    return datetime.fromtimestamp(timestamp, timezone.utc).isoformat(timespec="seconds")


def _read_record(path: Path):
    with path.open("rb") as source:
        content = source.read(STATUS_LIMIT + 1)
        updated = os.fstat(source.fileno()).st_mtime
    if len(content) > STATUS_LIMIT:
        raise ValueError("Oversized state record")
    value = json.loads(content)
    if not isinstance(value, dict):
        raise ValueError("State record must be an object")
    return value, updated


def _take_directory_lock(path: Path):
    lock = path.open("a+b")
    try:
        lock.seek(0)
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as error:
        lock.close()
        raise ControlError(409, "state_dir_in_use") from error
    return lock


class Supervisor:
    """Serialize worker launches and persist a fail-closed recovery record."""

    def __init__(self, command: list[str], cwd: Path, state_dir: Path, recovery_enabled: bool,
                 max_log_bytes: int = 16384, recovery_cooldown: float = 30.0, *, logs_enabled: bool = True):
        if type(max_log_bytes) is not int or max_log_bytes < 1:
            raise ValueError("max_log_bytes must be a positive integer")
        self.command = tuple(command)
        self.cwd = Path(cwd).resolve()
        self.state_dir = Path(state_dir).resolve()
        self.recovery_enabled = recovery_enabled
        self.max_log_bytes = max_log_bytes
        self.recovery_cooldown = recovery_cooldown
        self.logs_enabled = logs_enabled
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self._record_path = self.state_dir / "run.json"
        self._log_path = self.state_dir / "worker.log"
        self._heartbeat_path = self.state_dir / "heartbeat.json"
        self._lock = threading.Lock()
        self._closed = threading.Event()
        self._process = None
        self._persistence_failed = False
        self._directory_lock = _take_directory_lock(self.state_dir / ".supervisor.lock")
        self._record = self._load_record()
        self._watcher = threading.Thread(target=self._watch, name="transcription-worker-watch", daemon=True)
        try:
            self._watcher.start()
        except RuntimeError:
            self._directory_lock.close()
            raise

    def _load_record(self):
        try:
            record, _ = _read_record(self._record_path)
        except FileNotFoundError:
            return {"phase": "never_started"}
        except (OSError, ValueError, RecursionError):
            return {"phase": "unknown"}
        run_id = record.get("runId")
        started = record.get("started")
        if (not isinstance(run_id, str) or not RUN_ID.fullmatch(run_id)
                or type(started) not in (int, float) or not 0 < started < 32_503_680_000):
            return {"phase": "unknown"}
        exit_code = record.get("exitCode")
        phase = record.get("phase")
        if phase == "exited" and type(exit_code) is int:
            return {"phase": "exited", "runId": run_id, "started": started, "exitCode": exit_code}
        if phase == "start_failed" and exit_code is None:
            return {"phase": "start_failed", "runId": run_id, "started": started}
        # A prior instance might have left a live child. A PID alone cannot
        # establish its identity or prove that it has finished its work.
        return {"phase": "unknown", "runId": run_id, "started": started}

    def _write_record(self, record):
        pending = self._record_path.with_name(".run.json.tmp")
        try:
            with pending.open("w", encoding="utf-8") as stream:
                json.dump(record, stream)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(pending, self._record_path)
        except OSError:
            self._persistence_failed = True
            return False
        self._persistence_failed = False
        return True

    def _finish_if_exited(self):
        if self._closed.is_set() or self._process is None:
            return
        code = self._process.poll()
        if code is None:
            return
        self._record = dict(self._record, phase="exited", exitCode=code)
        self._process = None
        self._write_record(self._record)

    def _watch(self):
        while not self._closed.wait(0.5):
            with self._lock:
                if not self._closed.is_set():
                    self._finish_if_exited()

    def close(self):
        """Release control without interrupting the worker."""
        with self._lock:
            if self._closed.is_set():
                return
            self._finish_if_exited()
            self._closed.set()
            self._directory_lock.close()
        self._watcher.join()

    def _block_reason(self, now):
        if self._closed.is_set() or self._persistence_failed:
            return "state_unavailable"
        if self._record["phase"] == "running":
            return "worker_running"
        if self._record["phase"] == "unknown":
            return "worker_state_unknown"
        started = self._record.get("started")
        if started is not None and now - started < self.recovery_cooldown:
            return "recovery_cooldown"
        return None

    def _heartbeat(self, run_id, now):
        try:
            heartbeat, updated = _read_record(self._heartbeat_path)
        except (OSError, ValueError, RecursionError):
            return None
        phase = heartbeat.get("phase")
        completed, total = heartbeat.get("completed"), heartbeat.get("total")
        if (heartbeat.get("runId") != run_id or not isinstance(phase, str) or phase not in HEARTBEAT_PHASES
                or type(completed) is not int or type(total) is not int
                or not 0 <= completed <= total < 2**53 or not 0 <= updated < 32_503_680_000):
            return None
        return {"phase": phase, "completed": completed, "total": total,
                "updatedAt": _iso_time(updated), "ageSeconds": max(0, int(now - updated))}

    def _status_locked(self):
        now = time.time()
        run_id = self._record.get("runId")
        started = self._record.get("started")
        running = self._process is not None
        try:
            free = shutil.disk_usage(self.cwd).free
        except OSError:
            free = None
        phase = self._record["phase"]
        return {"runId": run_id, "phase": phase, "pid": self._process.pid if running else None,
                "exitCode": self._record.get("exitCode"), "startedAt": _iso_time(started) if started else None,
                "uptimeSeconds": max(0, int(now - started)) if running else None, "freeBytes": free,
                "heartbeat": self._heartbeat(run_id, now) if phase in {"running", "exited"} else None,
                "recoveryEnabled": self.recovery_enabled,
                "recoveryBlocked": self._block_reason(now) if self.recovery_enabled else "recovery_disabled"}

    def status(self) -> dict:
        with self._lock:
            self._finish_if_exited()
            return self._status_locked()

    def logs(self, limit: int) -> dict:
        if not self.logs_enabled:
            raise ControlError(403, "logs_disabled")
        if type(limit) is not int or limit < 1:
            raise ControlError(400, "invalid_log_limit")
        limit = min(limit, self.max_log_bytes)
        try:
            with self._log_path.open("rb") as log:
                size = log.seek(0, os.SEEK_END)
                log.seek(max(0, size - limit))
                text = log.read(limit).decode("utf-8", errors="replace")
        except FileNotFoundError:
            return {"text": "", "truncated": False}
        except OSError as error:
            raise ControlError(503, "worker_log_unavailable") from error
        return {"text": text, "truncated": size > limit}

    def _start_locked(self):
        now = time.time()
        reason = self._block_reason(now)
        if reason:
            status = {"recovery_cooldown": 429, "state_unavailable": 503}.get(reason, 409)
            raise ControlError(status, reason)
        run_id = uuid.uuid4().hex
        record = {"phase": "running", "runId": run_id, "started": now}
        environment = {key: value for key, value in os.environ.items() if key.upper() not in TOKEN_ENV}
        environment.update(AIREAD_ASR_RUN_ID=run_id, AIREAD_ASR_STATUS_FILE=str(self._heartbeat_path))
        isolation = ({"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW}
                     if os.name == "nt" else {"start_new_session": True})
        try:
            output = self._log_path.open("ab") if self.logs_enabled else nullcontext(subprocess.DEVNULL)
            with output as log:
                # Persist the intent before starting. After a crash, this
                # record forces an operator to verify that no old worker exists.
                if not self._write_record(record):
                    raise ControlError(503, "state_unavailable")
                self._record = record
                try:
                    self._process = subprocess.Popen(self.command, cwd=self.cwd, env=environment,
                                                     stdin=subprocess.DEVNULL, stdout=log,
                                                     stderr=subprocess.STDOUT, **isolation)
                except (OSError, ValueError) as error:
                    self._record = dict(record, phase="start_failed")
                    self._write_record(self._record)
                    raise ControlError(503, "worker_start_failed") from error
        except OSError as error:
            raise ControlError(503, "worker_log_unavailable") from error
        return self._status_locked()

    def start_local(self) -> dict:
        with self._lock:
            self._finish_if_exited()
            return self._start_locked()

    def recover(self, expected_run_id: str | None) -> dict:
        with self._lock:
            if not self.recovery_enabled:
                raise ControlError(403, "recovery_disabled")
            self._finish_if_exited()
            if expected_run_id != self._record.get("runId"):
                raise ControlError(409, "run_changed")
            return self._start_locked()
