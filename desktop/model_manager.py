"""Verified, resumable model installation; weights never belong in the executable.

Invariants: one OS-locked writer per directory; only pinned HTTPS domestic
endpoints; a final filename is published only after full size and SHA-256 checks.
Status polling never performs network access or hashes a multi-GB file.
"""
from __future__ import annotations

import copy
from contextlib import contextmanager, ExitStack
import hashlib
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
import stat
import threading
import time
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


_read_lock = threading.Lock()
_read_queues = {}


@contextmanager
def _disk_turn(volume, check_cancel, waiting):
    """One slow sequential background read at a time, in arrival order."""
    ticket = threading.Event()
    with _read_lock:
        queue = _read_queues.setdefault(volume, [])
        queued = bool(queue)
        if not queued:
            ticket.set()
        queue.append(ticket)
    try:
        if queued:
            waiting(True)
        while not ticket.wait(.1):
            check_cancel()
        check_cancel()
        if queued:
            waiting(False)
            queued = False
        yield
    finally:
        with _read_lock:
            queue.remove(ticket)
            if queue:
                queue[0].set()
            else:
                del _read_queues[volume]
        if queued:
            waiting(False)


def _file_digest(path, check_cancel, report, *, waiting=None):
    """Report bytes read, independent of bytes downloaded or approved."""
    result = hashlib.sha256()
    checked = 0
    start = time.monotonic()
    next_at = start + .20
    with path.open("rb") as stream, ExitStack() as resources:
        while True:
            check_cancel()
            chunk = stream.read(1024 * 1024)
            if not chunk:
                break
            result.update(chunk)
            checked += len(chunk)
            if time.monotonic() >= next_at:
                report(checked)
                # Only slow, long startup checks share a turn. Fast volumes,
                # small files, interactive installs and polling stay independent.
                if waiting is not None:
                    if checked < (100 << 20) * (time.monotonic() - start):
                        info = os.fstat(stream.fileno())
                        if info.st_size - checked > (32 << 20):
                            resources.enter_context(_disk_turn(info.st_dev, check_cancel, waiting))
                    waiting = None
                next_at = time.monotonic() + .20
    report(checked)
    check_cancel()
    return result.hexdigest()


class _Cancelled(Exception):
    pass


def _domestic_url(url):
    parsed = urlsplit(url)
    host = (parsed.hostname or "").lower()
    # The release manifest currently uses only ModelScope's verified CN CDN.
    if (parsed.scheme != "https" or parsed.username or parsed.password
            or parsed.port not in (None, 443) or parsed.fragment
            or host not in {"modelscope.cn", "www.modelscope.cn", "cdn-lfs-cn-1.modelscope.cn"}):
        raise ValueError("模型下载地址不是已核实的魔搭 HTTPS 服务：" + host)
    return url


class _DomesticRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _domestic_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _manifest(path):
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    files = data.get("files", [])
    if data.get("version") != 1 or not files:
        raise ValueError("模型清单版本或文件列表无效")
    names = set()
    for item in files:
        name = item.get("name", "")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*\.gguf", name) or name.lower() in names:
            raise ValueError("模型清单文件名无效或重复")
        names.add(name.lower())
        if (type(item.get("size")) is not int or item["size"] <= 0
                or not re.fullmatch(r"[a-f0-9]{64}", item.get("sha256", ""))
                or not isinstance(item.get("urls"), list) or not item["urls"]):
            raise ValueError("模型清单大小、SHA-256 或地址无效")
        for url in item["urls"]:
            _domestic_url(url)
    return files


def _regular(path, *, writable=False):
    """Final weights may share read-only hardlinks; writable files must not."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if (not stat.S_ISREG(info.st_mode) or path.is_symlink()
            or getattr(info, "st_file_attributes", 0) & 0x400
            or (writable and info.st_nlink != 1)):
        raise ValueError("模型路径必须是独立普通文件：" + path.name)
    return info


class _DirectoryLock:
    def __init__(self, directory):
        self.path = directory / ".models.lock"
        self.file = None

    def __enter__(self):
        _regular(self.path, writable=True)
        self.file = self.path.open("a+b")
        try:
            if os.name == "nt":
                import msvcrt
                self.file.seek(0)
                if not self.file.read(1):
                    self.file.write(b"0")
                    self.file.flush()
                self.file.seek(0)
                msvcrt.locking(self.file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            self.file.close()
            raise RuntimeError("另一个窗口正在检查或下载此目录的模型，请稍后重试") from exc
        return self

    def __exit__(self, *args):
        # Closing releases the OS lock, including after crashes; never unlink it.
        self.file.close()


class Models:
    def __init__(self, directory, manifest_path=None):
        self.directory = Path(directory).expanduser().resolve()
        self.files = _manifest(manifest_path or Path(__file__).with_name("model_manifest.json"))
        self._mutex = threading.RLock()
        self._cancel = threading.Event()
        self._thread = None
        self._verified = {}
        self._state = {"phase": "missing", "progress": 0.0, "ready": False,
                       "downloaded_bytes": 0, "total_bytes": sum(f["size"] for f in self.files),
                       "current_file": "", "error": "", "source": "ModelScope 魔搭（中国国内CDN）"}
        # Existing files are checked locally in the background, never auto-download.
        if self.directory.exists():
            self._launch(False)

    def _set(self, **values):
        with self._mutex:
            self._state.update(values)

    @staticmethod
    def _identity(info):
        return (info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_ino)

    def status(self):
        with self._mutex:
            result = copy.deepcopy(self._state)
            if result["phase"] != "verifying":
                result.pop("checked_bytes", None)
                result.pop("check_total_bytes", None)
                result.pop("disk_wait", None)
            if result["phase"] not in ("checking", "verifying"):
                result.pop("local_check", None)
            rows = []
            for item in self.files:
                path = self.directory / item["name"]
                try:
                    info = _regular(path)
                    verified = info is not None and self._verified.get(item["name"]) == self._identity(info)
                    part = _regular(path.with_name(path.name + ".part"), writable=True)
                    downloaded = item["size"] if verified else min(part.st_size, item["size"]) if part else 0
                except (OSError, ValueError):
                    verified, downloaded = False, 0
                rows.append({"name": item["name"], "size": item["size"],
                             "downloaded_bytes": downloaded, "verified": verified})
            result["files"] = rows
            result["downloaded_bytes"] = sum(r["downloaded_bytes"] for r in rows)
            result["progress"] = result["downloaded_bytes"] / result["total_bytes"]
            result["ready"] = all(r["verified"] for r in rows)
            if result["phase"] == "ready" and not result["ready"]:
                result["phase"] = "missing"
            return result

    def _launch(self, download):
        with self._mutex:
            if self._thread and self._thread.is_alive():
                return False
            self._cancel.clear()
            self._state.update(phase="checking", error="", current_file="", ready=False, local_check=not download)
            self._thread = threading.Thread(target=self._run, args=(download,), daemon=True,
                                            name="AIRead-models")
            self._thread.start()
            return True

    def start(self):
        """Start/retry installation. Idempotent while a worker is active."""
        return self._launch(True)

    def cancel(self):
        """Request cancellation. Partial bytes remain resumable after restart."""
        self._cancel.set()

    def _check_cancel(self):
        if self._cancel.is_set():
            raise _Cancelled()

    def _hash(self, path, item):
        info = _regular(path)
        if info is None or info.st_size != item["size"]:
            return False
        self._set(phase="verifying", current_file=item["name"], checked_bytes=0, check_total_bytes=item["size"])
        wait = (lambda blocked: self._set(disk_wait=blocked)) if self._state.get("local_check") else None
        digest = _file_digest(path, self._check_cancel, lambda n: self._set(checked_bytes=n), waiting=wait)
        after = _regular(path)
        if not after or self._identity(info) != self._identity(after):
            raise RuntimeError("校验期间模型文件发生变化：" + item["name"])
        return digest == item["sha256"]

    def _run(self, download):
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            with _DirectoryLock(self.directory):
                for item in self.files:
                    self._check_cancel()
                    path = self.directory / item["name"]
                    if self._hash(path, item):
                        with self._mutex:
                            self._verified[item["name"]] = self._identity(_regular(path))
                        continue
                    with self._mutex:
                        self._verified.pop(item["name"], None)
                    if download:
                        self._install(item, path)
                self._check_cancel()
                self._set(phase="ready" if self.status()["ready"] else "missing", current_file="")
        except _Cancelled:
            self._set(phase="cancelled", current_file="")
        except Exception as exc:
            self._set(phase="error", error=str(exc), current_file=self._state["current_file"])

    def _install(self, item, path):
        part = path.with_name(path.name + ".part")
        info = _regular(part, writable=True)
        if info and info.st_size > item["size"]:
            part.unlink()
        if not self._hash(part, item):
            if part.exists() and part.stat().st_size == item["size"]:
                part.unlink()  # A full-size corrupt partial must not loop on HTTP 416.
            # Bounded ranges avoid large-object CDN stalls and commit useful
            # resume progress frequently. Each successfully received range gets
            # its own retry budget; the final full-file hash remains authoritative.
            while not part.exists() or part.stat().st_size < item["size"]:
                for attempt in range(3):
                    self._check_cancel()
                    self._set(phase="downloading", current_file=item["name"], attempt=attempt + 1)
                    try:
                        self._transfer(item, part, item["urls"][attempt % len(item["urls"])])
                        break
                    except (OSError, HTTPError, HTTPException) as exc:
                        if attempt == 2:
                            raise RuntimeError("模型下载失败，可重试续传：" + str(exc)) from exc
                        if self._cancel.wait(0.5 * (attempt + 1)):
                            raise _Cancelled()
            if not self._hash(part, item):
                part.unlink()
                raise RuntimeError("模型 SHA-256 不匹配，已移除损坏下载：" + item["name"])
        self._check_cancel()
        _regular(path)
        os.replace(part, path)
        with self._mutex:
            self._verified[item["name"]] = self._identity(_regular(path))

    def _transfer(self, item, part, url):
        info = _regular(part, writable=True)
        offset = info.st_size if info else 0
        headers = {"User-Agent": "AIRead-Desktop/1", "Accept-Encoding": "identity"}
        end = min(offset + 8 * 1024 * 1024, item["size"]) - 1
        if item["size"] > 8 * 1024 * 1024:
            headers["Range"] = "bytes=%d-%d" % (offset, end)
        elif offset:
            headers["Range"] = "bytes=%d-" % offset
        opener = build_opener(_DomesticRedirect())
        with opener.open(Request(_domestic_url(url), headers=headers), timeout=15) as response:
            _domestic_url(response.geturl())
            code = response.status
            if code == 206:
                match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", response.headers.get("Content-Range", ""))
                if (not match or int(match[1]) != offset or int(match[3]) != item["size"]
                        or int(match[2]) < offset or int(match[2]) > end):
                    raise ValueError("模型服务器返回了不正确的续传范围")
                expected = int(match[2]) - offset + 1
            elif code == 200:
                offset = 0  # Server ignored Range: safely restart instead of appending.
                expected = item["size"]
            else:
                raise ValueError("模型服务器返回了不支持的 HTTP 状态：" + str(code))
            length = response.headers.get("Content-Length")
            if length is not None and int(length) != expected:
                raise ValueError("模型服务器返回的文件长度与清单不符")
            if response.headers.get("Content-Encoding", "identity") != "identity":
                raise ValueError("模型服务器返回了不支持的内容编码")
            received = 0
            _regular(part, writable=True)
            with part.open("ab" if offset else "wb") as stream:
                while True:
                    self._check_cancel()
                    chunk = response.read(min(1024 * 256, expected - received + 1))
                    if not chunk:
                        break
                    if received + len(chunk) > expected:
                        raise ValueError("模型响应超出预期文件长度")
                    stream.write(chunk)
                    received += len(chunk)
                stream.flush()
                os.fsync(stream.fileno())
            if received != expected:
                raise OSError("模型连接提前结束，保留已下载部分")
