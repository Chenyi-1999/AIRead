"""Delete one registered local work, with a durable cleanup intent.

The index commits the removal before file cleanup. Interrupted cleanup can only
resume the same book and tombstone, never an arbitrary caller-supplied path.
"""
from __future__ import annotations

import copy
import logging
import os
from pathlib import Path
import re
import shutil
import stat
import uuid

from desktop.workspace import write_json
from studio.server import APIError


def _checked_tree(path):
    """Refuse symbolic links and Windows junctions anywhere in the delete tree."""
    path = Path(path).absolute()
    for parent in (path, *path.parents):
        try:
            info = parent.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise APIError(409, "作品目录含链接或联接点，请先整理目录后再删除。")
    if not path.exists():
        return
    if not path.is_dir():
        raise APIError(409, "作品路径不是文件夹，请先检查数据目录。")
    for root, dirs, files in os.walk(path, followlinks=False):
        for name in dirs + files:
            info = (Path(root) / name).lstat()
            if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
                raise APIError(409, "作品目录含链接或联接点，请先整理目录后再删除。")


def _paths(workspace, book_id, record):
    if (not isinstance(book_id, str) or not re.fullmatch(r"[0-9a-f]{32}", book_id)
            or not isinstance(record, dict)
            or not re.fullmatch(r"[0-9a-f]{32}", str(record.get("token", "")))):
        raise APIError(409, "删除记录无效，请检查作品索引。")
    source = workspace.directory(book_id).absolute()
    tombstone = source.with_name(f".deleted-{book_id}-{record['token']}")
    _checked_tree(source)
    _checked_tree(tombstone)
    if source.exists() and tombstone.exists():
        raise APIError(409, "发现两份待删除目录，请先检查作品数据。")
    return source, tombstone


def pending_book_deletes(workspace):
    return [{"id": key, "title": record.get("title", "待删除作品")}
            for key, record in workspace.config.get("pendingBookDeletes", {}).items()]


def _finish(workspace, book_id):
    record = workspace.config["pendingBookDeletes"][book_id]
    if book_id in workspace.config["books"] or workspace.config["active"] == book_id:
        raise APIError(409, "待删除作品仍在使用，请先检查作品索引。")
    source, tombstone = _paths(workspace, book_id, record)
    if source.exists():
        source.rename(tombstone)
    if tombstone.exists():
        shutil.rmtree(tombstone)
    config = copy.deepcopy(workspace.config)
    del config["pendingBookDeletes"][book_id]
    write_json(workspace.index, config)
    workspace.config = config


def resume_book_deletes(workspace):
    """Resume committed requests before opening a Studio on application startup."""
    for key in tuple(workspace.config.get("pendingBookDeletes", {})):
        try:
            _finish(workspace, key)
        except (OSError, ValueError, APIError):
            logging.warning("A local work deletion is pending; retry from the works list.")


def delete_book(workspace, book_id, confirm_title, *, batch=None, comparison=None):
    with workspace.lock:
        if ((batch is not None and batch.active)
                or (comparison is not None and comparison.active)):
            raise APIError(409, "请先停止配音或试听，等待当前任务完成后再删除作品。")
        with workspace.studio.lock:
            workspace.require_idle()
            if not isinstance(book_id, str) or not re.fullmatch(r"[0-9a-f]{32}", book_id):
                raise APIError(400, "请选择有效的作品，自由剧本不能删除。")
            pending = workspace.config.get("pendingBookDeletes", {}).get(book_id)
            title = pending.get("title") if pending else workspace.config["books"].get(book_id)
            if title is None:
                raise APIError(404, "没有找到这部作品，可能已经删除。")
            if confirm_title != title:
                raise APIError(409, "作品名称已变化，请重新确认要删除的作品。")
            if pending is None:
                record = {"title": title, "token": uuid.uuid4().hex}
                _paths(workspace, book_id, record)
                old = workspace.studio
                replacement = None
                config = copy.deepcopy(workspace.config)
                del config["books"][book_id]
                config.get("bookDetails", {}).pop(book_id, None)
                config.setdefault("pendingBookDeletes", {})[book_id] = record
                try:
                    if config["active"] == book_id:
                        config["active"] = "draft"
                        config["books"].setdefault("draft", "自由剧本")
                        replacement = workspace._open("draft")
                    write_json(workspace.index, config)
                except Exception:
                    if replacement is not None:
                        replacement.close_worker()
                    os.environ["AIREAD_DATA"] = str(old.data_dir)
                    raise
                workspace.config = config
                if replacement is not None:
                    workspace.studio = replacement
                    old.close_worker()
            try:
                _finish(workspace, book_id)
            except (OSError, ValueError) as exc:
                raise APIError(409, "作品已从书库移除，部分文件尚未清理，请关闭占用文件后重试删除。") from exc
