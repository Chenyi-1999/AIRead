"""Restart-time relocation keeps open workers and book-relative paths consistent."""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from pathlib import Path
import shutil
import stat
import time
import uuid
from contextlib import ExitStack, contextmanager

from studio.server import APIError
from desktop.audio_export import default_directory, output_directory, project_root


class Storage:
    _BROWSER_RETRY_SECONDS = 20.0
    _BROWSER_RETRY_INTERVAL = 0.1
    def __init__(self, home):
        self.home = Path(home).resolve()
        self.file = self.home / "storage.json"
        self.output = default_directory(self.home)
        defaults = {"workspace": self.home / "books", "models": Path(os.environ.get("AIREAD_MODELS") or self.home / "models"),
                    "browser": self.home / "browser", "logs": self.home / "logs"}
        self.paths = {key: Path(value).resolve() for key, value in defaults.items()}
        self.pending = None
        self.pending_adoptions = {}
        self.error = ""
        if self.file.is_file():
            saved = json.loads(self.file.read_text(encoding="utf-8"))
            self.paths.update({k: Path(v).resolve() for k, v in saved["paths"].items() if k in defaults})
            self.pending = saved.get("pendingPaths")
            if isinstance(saved.get("outputDir"), str):
                self.output = Path(saved["outputDir"])
            adoptions = saved.get("pendingAdoptions")
            if isinstance(adoptions, dict):
                self.pending_adoptions = {k: v for k, v in adoptions.items()
                                          if k in ("workspace", "models") and isinstance(v, str)}

    def status(self):
        return {"paths": {k: str(v) for k, v in self.paths.items()},
                "outputDir": str(self.output), "pendingPaths": self.pending, "pendingRestart": self.pending is not None, "error": self.error}

    def output_directory(self):
        return output_directory(self.output, [*self.paths.values(), *(self.pending or {}).values()])

    def _save(self, paths, pending, adoptions=None, output=None):
        from desktop.workspace import write_json
        write_json(self.file, {"paths": {k: str(v) for k, v in paths.items()}, "pendingPaths": pending,
                               "pendingAdoptions": adoptions or {}, "outputDir": str(output or self.output)})
        locator = self.home / "model-path.txt"
        temporary = locator.with_suffix(".tmp")
        try:
            temporary.write_text(str(paths["models"]), encoding="utf-8")
            temporary.replace(locator)
        except OSError:
            logging.warning("Installer model-directory hint could not be updated.")

    def validate(self, values):
        if not isinstance(values, dict) or set(values) != set(self.paths):
            raise APIError(400, "请填写作品、模型、浏览器和日志目录。")
        result = {}
        for key, value in values.items():
            if not isinstance(value, str) or not value.strip() or not Path(value).is_absolute():
                raise APIError(400, "数据目录必须是完整的绝对路径。")
            raw = Path(value)
            for node in (raw, *raw.parents):
                if node.is_symlink() or (hasattr(node, "is_junction") and node.is_junction()):
                    raise APIError(400, "数据目录不能包含目录链接。")
            dest = raw.resolve()
            if dest == Path(dest.anchor) or dest == self.home or dest in self.home.parents:
                raise APIError(400, "请选择专用子文件夹。")
            if dest.exists() and not dest.is_dir():
                raise APIError(400, "选择的位置不是文件夹。")
            if key == "models" and dest != self.paths[key] and dest.is_dir() and any(dest.iterdir()):
                if not any(dest.glob("*.gguf")) and not any((dest / folder).is_dir() for folder in ("optional", "reading")):
                    raise APIError(409, "请选择空文件夹，或包含 GGUF 模型的专用文件夹。")
            if (dest != self.paths[key] and dest.is_dir() and any(dest.iterdir()) and key != "models"
                    and not (key == "workspace" and self._library(dest))):
                raise APIError(409, "新的数据目录须为空文件夹，以保护已有文件。")
            result[key] = dest
        # Reject overlapping roots, including old locations still in use during copying.
        for key, dest in result.items():
            for other_key, other in {**self.paths, **result}.items():
                if key != other_key and (dest == other or dest in other.parents or other in dest.parents):
                    raise APIError(400, "各类数据目录不能互相包含。")
            old = self.paths[key]
            if dest != old and (dest in old.parents or old in dest.parents):
                raise APIError(400, "新旧数据目录不能互相包含。")
            for other in self.paths.values():
                if dest != old and (dest == other or dest in other.parents or other in dest.parents):
                    raise APIError(400, "目标与正在使用的数据目录重叠。")
        return result

    @staticmethod
    def _library(root):
        index = root / "desktop.json"
        try:
            config = json.loads(index.read_text(encoding="utf-8"))
            books = config["books"]
            return (isinstance(books, dict) and config["active"] in books
                    and config["device"] in ("auto", "cpu", "cuda")
                    and all((key == "draft" or re.fullmatch(r"[0-9a-f]{32}", key))
                            and isinstance(title, str) for key, title in books.items()))
        except (OSError, ValueError, KeyError, TypeError):
            return False

    def schedule(self, values, *, output=None):
        if values is None:
            self._save(self.paths, None)
            self.pending, self.pending_adoptions, self.error = None, {}, ""
            return
        validated = self.validate(values)
        pending = {k: str(v) for k, v in validated.items()} if validated != self.paths else None
        adoptions = {k: str(v) for k, v in validated.items()
                     if k in ("workspace", "models") and v != self.paths[k]
                     and v.is_dir() and any(v.iterdir())}
        directory = output_directory(self.output if output is None else output,
                                     [*self.paths.values(), *validated.values()])
        if output is not None:
            directory.mkdir(parents=True, exist_ok=True)
            # Check write access before switching the destination.
            import tempfile
            with tempfile.TemporaryFile(dir=directory):
                pass
        self._save(self.paths, pending, adoptions, output=directory)
        self.output = directory
        self.pending = pending
        self.pending_adoptions = adoptions
        self.error = ""

    @contextmanager
    def locked(self):
        """The same library has one owner even when configuration homes differ."""
        from studio.server import single_instance
        # Direct EXE launch and the portable project shortcut must use
        # the same lock directory, including after updating an installation.
        root = project_root(self.home)
        profile = root / "Data" if root else Path(os.environ.get("LOCALAPPDATA") or Path.home())
        base = profile / "AIReadStudio" / "storage-locks"
        current = str(self.paths["workspace"])
        destination = str(Path(self.pending["workspace"]).resolve()) if self.pending else current
        with ExitStack() as stack:
            for root in dict.fromkeys((current, destination)):
                token = hashlib.sha256(os.path.normcase(root).encode()).hexdigest()
                try:
                    stack.enter_context(single_instance(base / token))
                except (OSError, RuntimeError) as exc:
                    if root == current:
                        raise
                    self.error = "目标书库正在使用或无法访问，请重新选择目录：" + str(exc)
            yield

    def try_apply_pending(self):
        if self.error:
            return
        try:
            from desktop.model_manager import _DirectoryLock
            with ExitStack() as locks:
                if self.pending:
                    self.validate(self.pending)
                    roots = {self.paths["models"], Path(self.pending["models"])}
                    for root in sorted(roots):
                        for folder in (root, root / "optional", root / "reading"):
                            if folder.is_dir():
                                locks.enter_context(_DirectoryLock(folder))
                self.apply_pending()
        except (OSError, ValueError, RuntimeError, APIError) as exc:
            self.error = "目录迁移未完成，继续使用原目录：" + str(exc)

    def preserve_legacy_log(self):
        source = self.home / "desktop.log"
        target = self.paths["logs"] / "desktop.log"
        if source.is_file() and not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)

    @staticmethod
    def _copy(source, target, *, browser=False):
        if browser:
            Storage._copy_browser(source, target)
            return
        before = Storage._manifest(source)
        if before is not None:
            shutil.copytree(source, target, ignore=shutil.ignore_patterns(".models.lock", ".studio.lock"))
            for original in source.rglob("*"):
                if original.is_file():
                    if original.name in (".models.lock", ".studio.lock"):
                        continue
                    copy = target / original.relative_to(source)
                    with original.open("rb") as a, copy.open("rb") as b:
                        if hashlib.file_digest(a, "sha256").digest() != hashlib.file_digest(b, "sha256").digest():
                            raise OSError("目录复制校验失败")
        else:
            target.mkdir()
        if before != Storage._manifest(source):
            raise OSError("原目录在复制期间发生变化，请关闭相关程序后重试。")

    @staticmethod
    def _browser_runtime(relative):
        """Only Chromium's known runtime paths, never site-owned CacheStorage/WALs."""
        parts = tuple(part.casefold() for part in relative.parts)
        if not parts or parts[0] != "ebwebview":
            return False
        tail = parts[1:]
        if not tail:
            return False
        # These names are reserved browser ownership markers, including LevelDB LOCK.
        if tail[-1] in {"lock", "singletonlock", "singletoncookie", "singletonsocket"}:
            return True
        if len(tail) == 1 and tail[0] in {"devtoolsactiveport", "crashpadmetrics-active.pma"}:
            return True
        caches = {"cache", "code cache", "gpucache", "gpupersistentcache", "shadercache",
                  "grshadercache", "dawngraphitecache", "dawnwebgpucache", "media cache", "temp"}
        if tail[0] in caches or tail[0] == "browsermetrics":
            return True
        return (len(tail) >= 2 and (tail[0] == "default" or re.fullmatch(r"profile \d+", tail[0]))
                and tail[1] in caches)

    @staticmethod
    def _manifest(source, *, browser=False):
        """Observe the whole retained tree, including database journals and WALs."""
        entries = {}

        def visit(folder):
            for node in sorted(folder.iterdir()):
                if (Storage._browser_runtime(node.relative_to(source)) if browser
                        else node.name in (".models.lock", ".studio.lock")):
                    continue
                if node.is_symlink() or (hasattr(node, "is_junction") and node.is_junction()):
                    raise APIError(400, "原数据包含链接，无法安全复制。")
                info = node.stat(follow_symlinks=False)
                identity = (info.st_mode, info.st_dev, info.st_ino)
                relative = node.relative_to(source)
                if stat.S_ISDIR(info.st_mode):
                    # Cache activity changes parent directory times; retained child
                    # membership is checked separately instead of including those times.
                    entries[relative] = ("directory", *identity)
                    visit(node)
                elif stat.S_ISREG(info.st_mode):
                    entries[relative] = ("file", *identity, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
                else:
                    raise APIError(400, "原数据包含特殊文件，无法安全复制。")

        try:
            info = source.stat()
        except FileNotFoundError:
            return None
        entries[Path(".")] = ("directory", info.st_mode, info.st_dev, info.st_ino)
        visit(source)
        return entries

    @staticmethod
    def _copy_browser(source, target):
        # Retrying one file can mix a pre-checkpoint database with a post-checkpoint
        # WAL. Discard only our new staging tree and start the entire snapshot again.
        source, target = source.resolve(), target.resolve()
        if source == target or source in target.parents or target in source.parents:
            raise ValueError("浏览器迁移目录不能互相包含。")
        if target.exists():
            raise FileExistsError(str(target))
        expected_source = source.exists()
        deadline = time.monotonic() + Storage._BROWSER_RETRY_SECONDS

        class ProfileChanged(OSError):
            pass

        while True:
            owned = False
            try:
                before = Storage._manifest(source, browser=True)
                if expected_source and before is None:
                    raise FileNotFoundError(str(source))
                target.mkdir()
                owned = True
                for relative, signature in (before or {}).items():
                    if relative == Path("."):
                        continue
                    original, copied = source / relative, target / relative
                    if signature[0] == "directory":
                        copied.mkdir()
                    else:
                        shutil.copy2(original, copied)
                        with original.open("rb") as a, copied.open("rb") as b:
                            if hashlib.file_digest(a, "sha256").digest() != hashlib.file_digest(b, "sha256").digest():
                                raise ProfileChanged("浏览器数据复制期间发生变化：" + str(relative))
                if before != Storage._manifest(source, browser=True):
                    raise ProfileChanged("浏览器数据清单在复制期间发生变化。")
                # A second observation catches delayed shutdown/checkpoint activity.
                time.sleep(Storage._BROWSER_RETRY_INTERVAL)
                if before != Storage._manifest(source, browser=True):
                    raise ProfileChanged("浏览器数据尚未停止写入。")
                return
            except OSError as exc:
                if owned:
                    shutil.rmtree(target)
                retryable = (isinstance(exc, (FileNotFoundError, PermissionError, ProfileChanged))
                             or getattr(exc, "winerror", None) in (2, 3, 32, 33))
                remaining = deadline - time.monotonic()
                if not retryable or remaining <= 0:
                    raise
                time.sleep(min(Storage._BROWSER_RETRY_INTERVAL, remaining))

    def apply_pending(self):
        if self.pending is None:
            return
        destinations = self.validate(self.pending)
        stages, published = [], []
        try:
            for key, dest in destinations.items():
                if dest == self.paths[key]:
                    continue
                # Existing model folders are adopted and verified by model managers.
                if (dest.is_dir() and any(dest.iterdir())
                        and (key == "models" or (key == "workspace" and self._library(dest)))):
                    if self.pending_adoptions.get(key) != str(dest):
                        raise APIError(409, "目标目录在预约迁移后出现已有数据，请重新选择目录，以免采用陈旧副本。")
                    continue
                dest.parent.mkdir(parents=True, exist_ok=True)
                stage = dest.with_name(".airead-relocate-" + uuid.uuid4().hex)
                stages.append((stage, dest))
                if key == "browser":
                    self._copy(self.paths[key], stage, browser=True)
                else:
                    self._copy(self.paths[key], stage)
            for stage, dest in stages:
                if dest.exists():
                    dest.rmdir()  # Fails safely if another process added anything.
                stage.rename(dest)
                published.append(dest)
            self._save(destinations, None)
        except BaseException:
            # Only freshly created, transaction-owned copies are disposable.
            for stage, _ in stages:
                if stage.exists():
                    shutil.rmtree(stage)
            for dest in published:
                shutil.rmtree(dest)
            raise
        self.paths, self.pending, self.pending_adoptions = destinations, None, {}
