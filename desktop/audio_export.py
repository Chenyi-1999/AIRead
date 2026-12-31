"""Publish standalone MP3s. Originals and previous versions remain immutable."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import shutil
import tempfile

from studio.audio_names import audio_names


def project_root(home):
    # A portable install and its source preview can share one visible output
    # folder alongside Data, Models and Source. Other profiles stay isolated.
    home = Path(home)
    if (home.name in ("AIReadStudio", "AIReadStudio-Preview") and home.parent.name == "Data"
            and (home.parent.parent / "Models").is_dir()):
        return home.parent.parent
    return None


def default_directory(home):
    return (project_root(home) or Path(home)) / "成品"


def _linked(path):
    return path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction())


def output_directory(value, protected=()):
    if not isinstance(value, (str, Path)) or not str(value).strip():
        raise ValueError("请选择成品输出目录。")
    raw = Path(str(value).strip())
    if (not raw.is_absolute() or raw == Path(raw.anchor) or ".." in raw.parts
            or str(raw).startswith(("\\\\", "//"))):
        raise ValueError("成品输出目录须为本机的完整文件夹路径。")
    if any(_linked(p) for p in (raw, *raw.parents)):
        raise ValueError("成品输出目录不能包含目录链接。")
    target = raw.resolve()
    for folder in protected:
        folder = Path(folder).resolve()
        if target == folder or folder in target.parents or target in folder.parents:
            raise ValueError("成品请单独存放，不能和工作室的内部数据目录重叠。")
    if target.exists() and not target.is_dir():
        raise ValueError("成品输出位置不是文件夹。")
    return target


def _digest(path):
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.digest()


def publish_chapter(root, job, source):
    """A verified copy, never a link to the master. Retry is idempotent."""
    if job.get("kind") != "chapter" or not source.is_file() or source.stat().st_size == 0:
        raise ValueError("没有可导出的整章音频。")
    book, name = audio_names(job)
    directory = root / book
    if _linked(directory) or directory.resolve().parent != root:
        raise ValueError("作品的成品目录不能使用目录链接。")
    directory.mkdir(exist_ok=True, parents=True)
    size = source.stat().st_size
    digest = None
    staged = None
    try:
        for version in range(1, 10001):
            candidate = directory / (name if version == 1 else f"{name[:-4]}（第{version}版）.mp3")
            if _linked(candidate) or candidate.exists():
                if not _linked(candidate) and candidate.is_file() and candidate.stat().st_size == size:
                    digest = digest or _digest(source)
                    if _digest(candidate) == digest:
                        return candidate, False
                continue
            if staged is None:
                with tempfile.NamedTemporaryFile(dir=directory, prefix=".audio-", suffix=".tmp", delete=False) as tmp:
                    staged = Path(tmp.name)
                    with source.open("rb") as original:
                        shutil.copyfileobj(original, tmp, 1024 * 1024)
                    tmp.flush()
                    os.fsync(tmp.fileno())
                digest = digest or _digest(source)
                if staged.stat().st_size != size or _digest(staged) != digest:
                    raise OSError("成品复制校验失败，请检查磁盘后重试。")
            try:
                if os.name == "nt":
                    # On Windows rename fails if another publisher won the race.
                    staged.rename(candidate)
                    staged = None
                else:
                    os.link(staged, candidate)
            except FileExistsError:
                if candidate.is_file() and not _linked(candidate) and _digest(candidate) == digest:
                    return candidate, False
                continue
            return candidate, True
        raise OSError("同名成品版本过多，请选择其他目录。")
    finally:
        if staged is not None:
            staged.unlink(missing_ok=True)
