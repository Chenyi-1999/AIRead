"""Register verified AIRead archives without rebuilding other projects' indexes."""
from __future__ import annotations

import csv
import io
import json
import os
from contextlib import contextmanager
from pathlib import Path
import time


COLUMNS = ["项目", "年月", "备份时间", "类型", "文件名", "大小MiB", "归档路径",
           "原始路径或来源", "校验状态", "源副本状态", "SHA256", "说明"]


@contextmanager
def catalog_lock(vault):
    staging = vault / ".staging"
    staging.mkdir(exist_ok=True)
    with (staging / "AIRead-catalog.lock").open("a+b") as lock:
        if lock.seek(0, os.SEEK_END) == 0:
            lock.write(b"1")
            lock.flush()
        lock.seek(0)
        if os.name == "nt":
            import msvcrt
            deadline = time.monotonic() + 60
            while True:
                try:
                    msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise
                    time.sleep(0.2)
        else:
            import fcntl
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        # Closing the file also releases the operating-system lock after a failure.
        yield


def append_text(path, text, *, bom=False):
    with path.open("a+b") as stream:
        if stream.seek(0, os.SEEK_END):
            stream.seek(-1, os.SEEK_END)
            if stream.read(1) != b"\n":
                stream.write(b"\n")
        elif bom:
            stream.write(b"\xef\xbb\xbf")
        stream.write(text.encode("utf-8"))
        stream.flush()
        os.fsync(stream.fileno())


def register(records, vault):
    """Idempotently add each verified archive to the human and machine catalogs."""
    vault = Path(vault).resolve()
    records = list(records)
    for record in records:
        path = Path(record["path"]).resolve(strict=True)
        if path.parent.parent != vault / record["project"] or path.stat().st_size != record["archive_bytes"]:
            raise ValueError(f"归档路径或大小不符：{path}")
    with catalog_lock(vault):
        csv_path = vault / "00-备份索引.csv"
        json_path = vault / "archive-index.jsonl"
        index_path = vault / "INDEX.md"
        log_path = vault / "CHANGELOG.md"
        existing = {}
        has_header = csv_path.exists() and csv_path.stat().st_size > 0
        if has_header:
            with csv_path.open(encoding="utf-8-sig", newline="") as stream:
                reader = csv.DictReader(stream)
                if reader.fieldnames != COLUMNS:
                    raise ValueError("归档 CSV 表头与既有约定不一致")
                existing = {os.path.normcase(row["归档路径"]): row["SHA256"].lower() for row in reader}
        known_ids = set()
        if json_path.exists():
            with json_path.open(encoding="utf-8-sig") as stream:
                for line in stream:
                    if line.strip():
                        known_ids.add(json.loads(line).get("id"))
        index = index_path.read_text(encoding="utf-8-sig") if index_path.exists() else ""
        log = log_path.read_text(encoding="utf-8-sig") if log_path.exists() else ""
        for record in records:
            path = Path(record["path"]).resolve()
            key = os.path.normcase(str(path))
            digest = record["sha256"].lower()
            if key in existing and existing[key] != digest:
                raise ValueError(f"已有索引的散列与新记录不符：{path}")
            if key not in existing:
                buffer = io.StringIO(newline="")
                writer = csv.writer(buffer)
                if not has_header:
                    writer.writerow(COLUMNS)
                writer.writerow([record["project"], path.parent.name, record["at"], record["type"],
                                 path.name, round(record["archive_bytes"] / 1024**2, 2), str(path),
                                 record["source_path"], "逐文件 SHA-256 已验证", "原件保留",
                                 digest, record["scope"]])
                append_text(csv_path, buffer.getvalue(), bom=True)
                has_header = True
                existing[key] = digest
            identifier = record["id"]
            if identifier not in known_ids:
                append_text(json_path, json.dumps(record, ensure_ascii=False) + "\n")
                known_ids.add(identifier)
            if identifier not in index:
                line = f"- {record['at']} | {record['project']} | {record['type']} | {path} | SHA256={digest} | {identifier}\n"
                append_text(index_path, line)
                index += line
            if identifier not in log:
                entry = (f"\n## {record['at']} · {identifier}\n\n"
                         f"- Agent：AIRead 本地归档工具。目的：{record['scope']}\n"
                         f"- 来源：{record['source_path']}。归档：{path}。原件保留。\n"
                         f"- 核验：{record['files']} 个文件；{'、'.join(record['checks'])}。ZIP SHA-256 {digest}。\n"
                         f"- 排除项：{'、'.join(record['exclusions']) or '见包内范围说明'}。应用业务恢复未验证。\n"
                         "- 已登记 CSV、JSONL 和 Markdown 索引。未执行 Git 提交、推送或远程部署。\n")
                append_text(log_path, entry)
                log += entry
