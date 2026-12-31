"""Explicit, pinned optional native-model installs, independent of Qwen.

Invariants: construction/polling never downloads; one OS-locked writer owns the
optional tree; hashes, not receipts or filenames, establish readiness. Runtime
members are allowlisted and verified before a directory is atomically published.
Every process rechecks existing assets in the background; polling only stats.
"""
from __future__ import annotations

import copy
from http.client import HTTPException
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import tempfile
import threading
import time
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
import weakref
import zipfile

from desktop.model_manager import _Cancelled, _DirectoryLock, _file_digest, _regular

MODEL_IDS = ("indextts2", "indextts25", "cosyvoice3", "voxcpm1")
RUNTIME_VERSION = "v0.9.5"
_registry = weakref.WeakValueDictionary()
_registry_lock = threading.RLock()
_CHUNK = 8 * 1024 * 1024


def _url(url):
    p = urlsplit(url)
    host = (p.hostname or "").lower()
    allowed = {"github.com", "release-assets.githubusercontent.com",
               "huggingface.co", "cdn-lfs.huggingface.co", "cdn-lfs-us-1.hf.co",
               "cdn-lfs-eu-1.hf.co", "cas-bridge.xethub.hf.co", "us.aws.cdn.hf.co",
               "eu.aws.cdn.hf.co", "modelscope.cn",
               "www.modelscope.cn", "cdn-lfs-cn-1.modelscope.cn"}
    if host == "api.github.com" and re.fullmatch(r"/repos/ggml-org/llama\.cpp/releases/assets/\d+", p.path):
        allowed.add(host)
    if (p.scheme != "https" or p.username or p.password or p.port not in (None, 443)
            or p.fragment or host not in allowed):
        raise ValueError("可选模型地址不是允许的 HTTPS 发布源：" + host)
    return url


class _Redirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _relative(name):
    if (not isinstance(name, str) or not name or "\\" in name or ":" in name
            or name.startswith("/") or any(p in {"", ".", ".."} for p in name.split("/"))
            or any(p.endswith((" ", ".")) for p in name.split("/"))
            or any(re.fullmatch(r"(?i)(con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?", p)
                   for p in name.split("/"))):
        raise ValueError("可选模型路径无效")
    return PurePosixPath(name)


def _safe(root, name):
    """Reject junctions/symlinks in every existing component, including dirs."""
    path = root
    if root.exists() and (root.is_symlink() or getattr(root.lstat(), "st_file_attributes", 0) & 0x400):
        raise ValueError("可选模型目录包含链接")
    for part in _relative(name).parts:
        path = path / part
        try:
            info = path.lstat()
        except FileNotFoundError:
            continue
        if path.is_symlink() or getattr(info, "st_file_attributes", 0) & 0x400:
            raise ValueError("可选模型路径包含链接：" + name)
    return path


def _identity(info):
    return (info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_ino)


def _manifest(path=None, model_ids=MODEL_IDS):
    data = json.loads(Path(path or Path(__file__).with_name("optional_manifest.json")).read_text("utf-8"))
    if data.get("version") != 1 or set(data.get("models", {})) != set(model_ids):
        raise ValueError("可选模型清单版本或模型无效")
    runtime = data["runtime"]
    _relative(runtime["directory"])
    _relative(runtime["executable"])
    seen = set()
    for asset in runtime["archives"] + [m["file"] for m in data["models"].values()]:
        _relative(asset["name"])
        if (type(asset.get("size")) is not int or asset["size"] <= 0
                or not re.fullmatch(r"[0-9a-f]{64}", asset.get("sha256", ""))
                or not asset.get("urls")):
            raise ValueError("可选模型清单大小、散列或地址无效")
        for url in asset["urls"]:
            _url(url)
        for member in asset.get("members", []):
            _relative(member["name"])
            if (member["name"].lower() in seen or type(member["size"]) is not int
                    or member["size"] < 0 or not re.fullmatch(r"[0-9a-f]{64}", member["sha256"])):
                raise ValueError("运行库成员无效或重复")
            seen.add(member["name"].lower())
    if not runtime["archives"] or any(not a.get("members") for a in runtime["archives"]):
        raise ValueError("运行库成员列表为空")
    if runtime["executable"].lower() not in seen:
        raise ValueError("运行库缺少执行程序")
    return data


def runtime_paths(model_root, model_id):
    """Return verified paths, or None while missing/checking. No network or hash."""
    if model_id not in MODEL_IDS:
        return None
    key = str(Path(model_root).expanduser().resolve())
    with _registry_lock:
        manager = _registry.get(key)
    if manager is None or not getattr(manager, "_initialized", False) or not manager.status()[model_id]["ready"]:
        return None
    return (manager.directory / manager.manifest["runtime"]["directory"] /
            manager.manifest["runtime"]["executable"], manager._model_path(model_id))


class OptionalModels:
    # Reading and synthesis share the pinned installation protocol, but not
    # manifests, registry entries, locks, cancellation or runtime directories.
    _instances = _registry
    _model_ids = MODEL_IDS
    _folder = "optional"
    _manifest_name = "optional_manifest.json"
    _description = "ModelScope 魔搭优先，Hugging Face 备用，GitHub 原生运行库"
    _install_message = "正在安装原生 CUDA 运行库"

    def __new__(cls, model_root, manifest_path=None):
        # Multiple book workspaces in one server share verification and writer.
        key = str(Path(model_root).expanduser().resolve())
        with _registry_lock:
            existing = cls._instances.get(key)
            if existing is not None:
                return existing
            instance = super().__new__(cls)
            instance._init_lock = threading.RLock()
            cls._instances[key] = instance
            return instance

    def __init__(self, model_root, manifest_path=None):
        with self._init_lock:
            if getattr(self, "_initialized", False):
                return
            self._initialize(model_root, manifest_path)
            self._initialized = True

    def _initialize(self, model_root, manifest_path):
        self.model_root = Path(model_root).expanduser().resolve()
        self.directory = self.model_root / self._folder
        self.manifest = _manifest(manifest_path or Path(__file__).with_name(self._manifest_name), self._model_ids)
        self._mutex = threading.RLock()
        self._cancel = threading.Event()
        self._thread = None
        self._active = None
        self._pending_checks = []
        self._checking = None
        self._skip_check = set()
        self._runtime_check = None
        self._verified = {}
        self._progress_at = 0.0
        self._state = {key: {"ready": False, "phase": "missing", "message": "尚未下载",
                             "total": self._total(key), "done": 0, "error": ""}
                       for key in self._model_ids}
        with _registry_lock:
            self._instances[str(self.model_root)] = self
        if self.directory.exists():
            self._launch(None)

    def _total(self, model):
        return sum(a["size"] for a in self.manifest["runtime"]["archives"]) + self.manifest["models"][model]["file"]["size"]

    def _model_path(self, model):
        return _safe(self.directory, model + "/" + self.manifest["models"][model]["file"]["name"])

    def _runtime_files(self, *, validate=True):
        runtime = self.manifest["runtime"]
        return [((_safe(self.directory, runtime["directory"] + "/" + m["name"]) if validate else
                  self.directory / runtime["directory"] / m["name"]), m)
                for a in runtime["archives"] for m in a["members"]]

    def _valid_identity(self, path):
        expected = self._verified.get(str(path))
        if expected is None:
            return False
        try:
            _safe(self.directory, path.relative_to(self.directory).as_posix())
            info = _regular(path)
            return info is not None and expected == _identity(info)
        except (OSError, ValueError):
            return False

    def status(self):
        with self._mutex:
            result = copy.deepcopy(self._state)
            try:
                runtime_ready = bool(self._verified) and all(
                    self._valid_identity(p) for p, _ in self._runtime_files(validate=False))
            except (OSError, ValueError):
                runtime_ready = False
            runtime_bytes = sum(a["size"] for a in self.manifest["runtime"]["archives"]) if runtime_ready else 0
            for model, row in result.items():
                size = self.manifest["models"][model]["file"]["size"]
                try:
                    path = self._model_path(model)
                    model_ready = self._valid_identity(path)
                    part = _regular(path.with_name(path.name + ".part"), writable=True)
                    model_bytes = size if model_ready else min(part.st_size, size) if part else 0
                except (OSError, ValueError):
                    model_ready, model_bytes = False, 0
                row["ready"] = runtime_ready and model_ready
                # Report reusable runtime and per-model bytes separately. A
                # different installed model must not look like a paused download.
                row.update(runtime_ready=runtime_ready, weight_bytes=model_bytes, weight_total_bytes=size)
                if row["ready"]:
                    row.update(phase="ready", message="已校验，可以使用", error="")
                elif row["phase"] == "ready":
                    row.update(phase="missing", message="文件已变化，请重新校验或下载")
                row["done"] = min(row["total"], max(row["done"], runtime_bytes + model_bytes))
                row["progress"] = row["done"] / row["total"]
                row["downloaded_bytes"], row["total_bytes"] = row["done"], row["total"]
                row["runtime_version"] = self.manifest["runtime"]["version"]
                row["source"] = self._description
                row["current_file"] = row.get("current_file", "")
                if row["phase"] != "verifying":
                    row.pop("checked_bytes", None)
                    row.pop("check_total_bytes", None)
                    row.pop("disk_wait", None)
                if row["phase"] in ("checking", "verifying") and self._active is None:
                    row["local_check"] = True
                    if self._runtime_check:
                        row["runtime_check"] = self._runtime_check.copy()
                    if model in self._pending_checks:
                        row["check_position"] = self._pending_checks.index(model) + 1
                if not runtime_ready and model_ready and row["phase"] == "missing":
                    row["message"] = "权重已校验，还需安装运行库"
                    row["needs_runtime"] = True
                if (not row["ready"] and row["phase"] not in ("checking", "verifying", "downloading", "extracting")
                        and (self._checking is not None or self._pending_checks or self._active is not None)):
                    row["install_busy"] = True
            return result

    def _set(self, model, **values):
        with self._mutex:
            self._state[model].update(values)

    def start(self, model):
        if model not in self._model_ids:
            raise ValueError("不支持的可选模型")
        return self._launch(model)

    def _launch(self, model):
        with self._mutex:
            if self._thread and self._thread.is_alive():
                return False
            self._cancel.clear()
            self._active = model
            self._pending_checks = list(self._model_ids) if model is None else []
            self._skip_check.clear()
            self._thread = threading.Thread(target=self._run, args=(model,), daemon=True, name="AIRead-optional-models")
            for key in self._model_ids if model is None else (model,):
                self._state[key].update(phase="checking", message="正在检查本地文件", error="", current_file="")
            self._thread.start()
            return True

    def prioritize(self, model):
        """Change only the order of existing local checks, without starting an install."""
        if model not in self._model_ids:
            raise ValueError("不支持的可选模型")
        with self._mutex:
            if model not in self._pending_checks:
                return False
            self._pending_checks.remove(model)
            self._pending_checks.insert(0, model)
            return True

    def cancel(self, model=None):
        if model is not None and model not in self._model_ids:
            raise ValueError("不支持的可选模型")
        with self._mutex:
            if model is None or model == self._active:
                self._cancel.set()
            elif self._active is None and (model == self._checking or model in self._pending_checks):
                # A per-model cancellation must not stop a shared runtime check
                # or interrupt another model on the same disk.
                self._skip_check.add(model)
                if model in self._pending_checks:
                    self._pending_checks.remove(model)
                    self._set(model, phase="cancelled", message="本地校验已暂停", current_file="")

    def close(self):
        self.cancel()
        if self._thread:
            self._thread.join(timeout=16)

    def _check_cancel(self):
        if self._cancel.is_set() or self._checking in self._skip_check:
            raise _Cancelled()

    def _hash(self, path, item):
        self._check_cancel()
        info = _regular(path)
        if info is None or info.st_size != item["size"]:
            return False
        key = self._checking or self._active
        if key is not None:
            self._set(key, phase="verifying", message="正在校验文件", current_file=item["name"],
                      checked_bytes=0, check_total_bytes=item["size"])
        start = self._runtime_check["checked_bytes"] if self._runtime_check else 0
        def report(amount):
            if key is not None:
                self._set(key, checked_bytes=amount)
            elif self._runtime_check:
                with self._mutex:
                    self._runtime_check["checked_bytes"] = start + amount
        def waiting(blocked):
            if key is not None:
                self._set(key, disk_wait=blocked)
            elif self._runtime_check:
                with self._mutex:
                    self._runtime_check["disk_wait"] = blocked
        digest = _file_digest(path, self._check_cancel, report, waiting=waiting if self._active is None else None)
        after = _regular(path)
        if after is None or _identity(info) != _identity(after):
            raise RuntimeError("校验期间文件发生变化：" + path.name)
        good = digest == item["sha256"]
        with self._mutex:
            if good:
                self._verified[str(path)] = _identity(after)
            else:
                self._verified.pop(str(path), None)
        return good

    def _check_runtime(self, local):
        files = self._runtime_files()
        total = sum(item["size"] for _, item in files)
        valid = True
        try:
            if local:
                with self._mutex:
                    self._runtime_check = dict(file_count=len(files), checked_bytes=0,
                                               check_total_bytes=total, current_file="", file_index=0)
            for index, (path, item) in enumerate(files, 1):
                if local:
                    with self._mutex:
                        self._runtime_check.update(current_file=item["name"], file_index=index)
                if not self._hash(path, item):
                    valid = False
            return valid
        finally:
            with self._mutex:
                self._runtime_check = None

    def _check_weight(self, key, *, download):
        self._check_cancel()
        item = self.manifest["models"][key]["file"]
        path = self._model_path(key)
        self._set(key, phase="verifying", message="正在校验模型", current_file=item["name"],
                  checked_bytes=0, check_total_bytes=item["size"])
        if not self._hash(path, item):
            if download:
                path.parent.mkdir(parents=True, exist_ok=True)
                self._install(key, item, path)
            elif _regular(path) is not None:
                self._set(key, phase="error", message="未通过校验", error="本地文件不完整或版本不符，请重新下载",
                          current_file="")
                return
        self._set(key, phase="missing", message="尚未下载", current_file="")

    def _check_queue(self):
        while True:
            with self._mutex:
                if not self._pending_checks:
                    return
                self._checking = key = self._pending_checks.pop(0)
            try:
                self._check_weight(key, download=False)
            except _Cancelled:
                if self._cancel.is_set():
                    raise
                self._set(key, phase="cancelled", message="本地校验已暂停", current_file="")
            except Exception as exc:
                # Broken files for one optional model do not prevent checking
                # another engine with a distinct weight file.
                self._set(key, phase="error", message=str(exc), error=str(exc))
            finally:
                with self._mutex:
                    self._checking = None

    def _run(self, model):
        affected = self._model_ids if model is None else (model,)
        try:
            _safe(self.model_root, self._folder)
            self.directory.mkdir(parents=True, exist_ok=True)
            with _DirectoryLock(self.directory):
                runtime_good = self._check_runtime(model is None)
                if model is not None and not runtime_good:
                    self._install_runtime(model)
                if model is None:
                    self._check_queue()
                else:
                    self._check_weight(model, download=True)
        except _Cancelled:
            for key in affected:
                self._set(key, phase="cancelled", message="已暂停；再次下载会续传", current_file="")
        except Exception as exc:
            for key in affected:
                self._set(key, phase="error", message=str(exc), error=str(exc))
        finally:
            with self._mutex:
                self._active = None
                self._pending_checks.clear()
                self._checking = None
                self._skip_check.clear()

    def _install(self, model, item, path):
        part = path.with_name(path.name + ".part")
        info = _regular(part, writable=True)
        if info and info.st_size > item["size"]:
            part.unlink()
        if not self._hash(part, item):
            if part.exists() and part.stat().st_size == item["size"]:
                part.unlink()
            while not part.exists() or part.stat().st_size < item["size"]:
                for attempt in range(max(3, len(item["urls"]))):
                    self._check_cancel()
                    self._set(model, phase="downloading", message="正在下载，可暂停后续传", current_file=item["name"])
                    try:
                        self._transfer(model, item, part, item["urls"][attempt % len(item["urls"])])
                        break
                    except (OSError, HTTPError, HTTPException, ValueError) as exc:
                        if attempt == max(3, len(item["urls"])) - 1:
                            raise RuntimeError("下载失败，可重试续传：" + str(exc)) from exc
                        if self._cancel.wait(0.5 * (attempt + 1)):
                            raise _Cancelled()
            self._set(model, phase="verifying", message="正在校验下载", current_file=item["name"])
            if not self._hash(part, item):
                part.unlink()
                raise RuntimeError("SHA-256 不匹配，已移除损坏下载：" + item["name"])
        self._check_cancel()
        _regular(path)
        os.replace(part, path)
        with self._mutex:
            self._verified.pop(str(part), None)
            self._verified[str(path)] = _identity(_regular(path))

    def _transfer(self, model, item, part, url):
        info = _regular(part, writable=True)
        offset = info.st_size if info else 0
        end = min(offset + _CHUNK, item["size"]) - 1
        headers = {"User-Agent": "AIRead-Desktop/1", "Accept-Encoding": "identity",
                   "Range": "bytes=%d-%d" % (offset, end)}
        if urlsplit(url).hostname == "api.github.com":
            headers["Accept"] = "application/octet-stream"
        # Some intermediary caches reuse a previous Range response for the bare
        # release URL. Separate range cache keys; the signed redirect is intact.
        request_url = _url(url) + ("&" if "?" in url else "?") + "airead_range=%d-%d" % (offset, end)
        with build_opener(_Redirect()).open(Request(request_url, headers=headers), timeout=15) as response:
            _url(response.geturl())
            if response.status == 206:
                match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", response.headers.get("Content-Range", ""))
                if (not match or int(match[1]) != offset or int(match[3]) != item["size"]
                        or int(match[2]) < offset or int(match[2]) > end):
                    raise ValueError("服务器返回不正确的续传范围")
                expected = int(match[2]) - offset + 1
            elif response.status == 200:
                offset, expected = 0, item["size"]
            else:
                raise ValueError("不支持的 HTTP 状态")
            length = response.headers.get("Content-Length")
            if length is not None and int(length) != expected:
                raise ValueError("服务器文件长度与清单不符")
            if response.headers.get("Content-Encoding", "identity") != "identity":
                raise ValueError("不支持的内容编码")
            received = 0
            _regular(part, writable=True)
            with part.open("ab" if offset else "wb") as stream:
                while True:
                    self._check_cancel()
                    read = getattr(response, "read1", response.read)
                    chunk = read(min(256 * 1024, expected - received + 1))
                    if not chunk:
                        break
                    if received + len(chunk) > expected:
                        raise ValueError("服务器响应超出文件长度")
                    stream.write(chunk)
                    received += len(chunk)
                    # Progress is a stat-only snapshot; no multi-GB rehash here.
                    now = time.monotonic()
                    if now - self._progress_at >= 0.25:
                        self._progress_at = now
                        self._update_progress(model)
                stream.flush()
                os.fsync(stream.fileno())
            if received != expected:
                raise OSError("连接提前结束，已保留部分文件")

    def _update_progress(self, model):
        done = 0
        runtime = self.manifest["runtime"]
        for asset in runtime["archives"]:
            path = _safe(self.directory, ".downloads/" + asset["name"])
            info = _regular(path)
            part = _regular(path.with_name(path.name + ".part"), writable=True)
            done += asset["size"] if self._valid_identity(path) else min(part.st_size, asset["size"]) if part else 0
        path = self._model_path(model)
        item = self.manifest["models"][model]["file"]
        info = _regular(path)
        part = _regular(path.with_name(path.name + ".part"), writable=True)
        done += item["size"] if self._valid_identity(path) else min(part.st_size, item["size"]) if part else 0
        self._set(model, done=done)

    def _install_runtime(self, model):
        runtime = self.manifest["runtime"]
        cache = _safe(self.directory, ".downloads")
        cache.mkdir(parents=True, exist_ok=True)
        for asset in runtime["archives"]:
            path = _safe(self.directory, ".downloads/" + asset["name"])
            if not self._hash(path, asset):
                self._install(model, asset, path)
        self._set(model, phase="extracting", message=self._install_message)
        target = _safe(self.directory, runtime["directory"])
        target.parent.mkdir(parents=True, exist_ok=True)
        stage = Path(tempfile.mkdtemp(prefix=".install-", dir=target.parent))
        try:
            for asset in runtime["archives"]:
                with zipfile.ZipFile(cache / asset["name"]) as archive:
                    names = set()
                    for entry in archive.infolist():
                        _relative(entry.filename.rstrip("/"))
                        if entry.filename.lower() in names:
                            raise ValueError("运行库压缩包有重复路径")
                        names.add(entry.filename.lower())
                        mode = entry.external_attr >> 16
                        if stat.S_ISLNK(mode):
                            raise ValueError("运行库压缩包含链接")
                    for member in asset["members"]:
                        self._check_cancel()
                        entry = archive.getinfo(member["name"])
                        if entry.is_dir() or entry.file_size != member["size"]:
                            raise ValueError("运行库成员大小不符")
                        path = _safe(stage, member["name"])
                        path.parent.mkdir(parents=True, exist_ok=True)
                        with archive.open(entry) as source, path.open("xb") as dest:
                            while chunk := source.read(1024 * 1024):
                                self._check_cancel()
                                dest.write(chunk)
                        if not self._hash(path, member):
                            raise ValueError("运行库成员 SHA-256 不匹配")
            self._check_cancel()
            # An interrupted or corrupt old install never qualifies as ready.
            # Preserve it under a unique name; only fully verified staging wins.
            if target.exists():
                old = target.with_name(target.name + ".invalid-" + stage.name[9:])
                os.replace(target, old)
            os.replace(stage, target)
            for path, member in self._runtime_files():
                with self._mutex:
                    self._verified[str(path)] = _identity(_regular(path))
        finally:
            if stage.exists():
                shutil.rmtree(stage)
