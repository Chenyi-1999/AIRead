"""Local, verified ZIP archives; all archive work is confined to a D: vault.

Invariants: sources are read-only, explicitly bounded, and never followed through
links; old archives are never replaced; no archive is published until EVERY
planned archive and its independently reread sources pass verification. A failed
catalog registration retains verified archives and a receipt for safe recovery.
This is content verification, not application/database restore verification.

Plan format (UTF-8 JSON)::

    {"project": "GPT-AIRead", "archives": [
      {"kind": "source", "source_root": "C:/path/to/repository",
       "description": "working-tree"},
      {"type": "历史发布", "description": "all-releases",
       "source_root": "C:/path/to/project",
       "entries": [{"source": "dist", "path": "dist"}],
       "scope": "All explicitly selected release files", "exclusions": []}
    ]}

Each entry maps a file or directory below source_root to a relative ZIP path.
Directories are recursively enumerated, including hidden/ignored files. Source
kind instead uses Git's tracked + nonignored untracked file set, with a verified
repository.bundle --all; it excludes .git/config, ignored files and live keys.
Only the Git object history (not .git/config or hooks) is included in the bundle.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import fnmatch
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from typing import Callable
import uuid
import zipfile


DEFAULT_VAULT = Path("D:/A_GPT/GPT-BackUp")
CHINA = timezone(timedelta(hours=8), "Asia/Shanghai")
CHUNK = 1024 * 1024
TYPES = {"源码快照", "修改前备份", "历史发布", "数据备份", "完整备份"}
META = "__archive__"
STORED = {".zip", ".gz", ".tgz", ".bz2", ".xz", ".7z", ".rar", ".zst",
          ".airead", ".exe", ".dll", ".bin", ".gguf", ".safetensors", ".onnx",
          ".png", ".jpg", ".jpeg", ".webp", ".mp3", ".mp4", ".pdf", ".bundle",
          ".docx", ".xlsx", ".pptx", ".epub", ".flac", ".ogg", ".m4a"}
TEXT = {".txt", ".md", ".json", ".jsonl", ".csv", ".tsv", ".log", ".py", ".js",
        ".ts", ".css", ".html", ".xml", ".yml", ".yaml", ".toml", ".ini", ".cfg",
        ".ps1", ".sh", ".bat", ".cmd", ".sql", ".iss", ".spec", ".sha256"}
SOURCE_EXTRAS = ("studio/books/laoshiren_ch208.json",)


class ArchiveError(RuntimeError):
    """A failed invariant; messages intentionally omit command output/content."""


@dataclass(frozen=True)
class Payload:
    source: Path
    name: str


@dataclass
class Prepared:
    temporary: Path
    destination: Path
    record: dict
    verify_sources: Callable[[], None]


def json_bytes(value: object) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(CHUNK), b""):
            digest.update(block)
    return digest.hexdigest()


def require_d(path: Path) -> Path:
    # No C: fallback, even for tests. Resolve first to catch a redirected vault.
    path = path.absolute()
    if path.drive.casefold() != "d:":
        raise ArchiveError("Archive vault and temporary work must be on D:.")
    reject_links(path, allow_missing=True)
    return path.resolve()


def reject_links(path: Path, *, allow_missing: bool = False) -> None:
    for part in [path, *path.parents]:
        try:
            info = part.lstat()
        except FileNotFoundError:
            if allow_missing:
                continue
            raise ArchiveError("A selected source no longer exists.") from None
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise ArchiveError("Links and Windows reparse points are not archive sources.")


def component(value: object, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ArchiveError(f"Missing {label}.")
    if value != value.strip() or re.search(r'[<>:"/\\|?*\x00-\x1f]', value):
        raise ArchiveError(f"Invalid {label} path component.")
    if value in {".", ".."} or value.endswith((".", " ")):
        raise ArchiveError(f"Invalid {label} path component.")
    if value.split(".")[0].upper() in {"CON", "PRN", "AUX", "NUL", *[f"COM{i}" for i in range(1, 10)], *[f"LPT{i}" for i in range(1, 10)]}:
        raise ArchiveError(f"Reserved Windows {label} path component.")
    return value


def archive_name(value: str) -> str:
    if not isinstance(value, str) or "\\" in value:
        raise ArchiveError("ZIP paths must use relative forward-slash paths.")
    parts = value.split("/")
    if not parts or any(p in {"", ".", ".."} for p in parts):
        raise ArchiveError("ZIP paths must be nonempty and cannot traverse parents.")
    for part in parts:
        component(part, "ZIP")
    if parts[0].casefold() in {META.casefold(), "archive_manifest.json"}:
        raise ArchiveError("The __archive__ directory and root archive_manifest.json are reserved for metadata.")
    return PurePosixPath(*parts).as_posix()


def source_path(root: Path, value: str) -> Path:
    if not isinstance(value, str) or not value:
        raise ArchiveError("Every source mapping needs a source path.")
    path = Path(value)
    if not path.is_absolute():
        path = root / path
    path = Path(os.path.abspath(path))
    if not path.is_relative_to(root):
        raise ArchiveError("A selected source escapes its explicitly declared root.")
    reject_links(path)
    path = path.resolve(strict=True)
    if not path.is_relative_to(root):
        raise ArchiveError("A selected source escapes its explicitly declared root.")
    return path


def sensitive(path: Path) -> bool:
    # Avoid collecting live credentials, without broadly rejecting project assets
    # named 'key', 'manifest', etc. Git history is preserved as requested.
    name = path.name.casefold()
    return (any(p.casefold() == ".ssh" for p in path.parts)
            or name in {".env", "id_rsa", "id_dsa", "id_ecdsa", "id_ed25519"}
            or (name.startswith(".env.") and not name.endswith((".example", ".sample", ".template")))
            or name.endswith((".key", ".p12", ".pfx", ".pem", ".ppk", ".keystore")))


def fingerprint(path: Path) -> tuple[int, int, int, int]:
    reject_links(path)
    info = path.stat()
    if not stat.S_ISREG(info.st_mode):
        raise ArchiveError("Only regular files may enter an archive.")
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def select_entries(spec: dict, root: Path) -> list[Payload]:
    entries = spec.get("entries")
    if not isinstance(entries, list) or not entries:
        raise ArchiveError("An archive must have explicit nonempty entries.")
    payloads = []
    for entry in entries:
        if not isinstance(entry, dict):
            raise ArchiveError("Each mapping must be an object.")
        source = source_path(root, entry.get("source"))
        name = archive_name(entry.get("path"))
        if source.is_dir():
            for folder, dirs, files in os.walk(source, followlinks=False):
                for child in sorted(dirs + files):
                    reject_links(Path(folder) / child)
                for child in sorted(files):
                    path = Path(folder) / child
                    relative = path.relative_to(source).as_posix()
                    payloads.append(Payload(path, archive_name(f"{name}/{relative}")))
        else:
            payloads.append(Payload(source, name))
    return validate_payloads(payloads)


def validate_payloads(payloads: list[Payload]) -> list[Payload]:
    names = set()
    for payload in payloads:
        fingerprint(payload.source)
        if sensitive(payload.source):
            raise ArchiveError("A selected mapping contains a live credential filename; narrow the mapping.")
        name = archive_name(payload.name).casefold()
        if name in names:
            raise ArchiveError("Duplicate or case-colliding ZIP destinations.")
        # Windows cannot restore a file where another ZIP member is its parent.
        names.add(name)
    for name in names:
        if any(parent.as_posix() in names for parent in PurePosixPath(name).parents if str(parent) != "."):
            raise ArchiveError("ZIP file and directory destinations conflict.")
    if not payloads:
        raise ArchiveError("No regular files were selected.")
    return sorted(payloads, key=lambda item: item.name.casefold())


def git(root: Path, *args: str) -> bytes:
    result = subprocess.run(["git", "-C", str(root), *args], capture_output=True, check=False)
    if result.returncode:
        # Git's error output can embed a credential-bearing remote/config value.
        raise ArchiveError("Local Git operation failed; no command output was logged.")
    return result.stdout


def git_state(root: Path) -> dict:
    return {"head": git(root, "rev-parse", "HEAD").decode("ascii").strip(),
            "refs_sha256": hashlib.sha256(git(root, "for-each-ref", "--format=%(refname) %(objectname)")).hexdigest(),
            "status_sha256": hashlib.sha256(git(root, "status", "--porcelain=v1", "-z", "--untracked-files=all")).hexdigest(),
            "selection_sha256": hashlib.sha256(git(root, "ls-files", "--cached", "--others", "--exclude-standard", "-z")).hexdigest(),
            "index_patch_sha256": hashlib.sha256(staged_patch(root)).hexdigest(),
            "explicit_ignored_extras": {name: (root / name).exists() for name in SOURCE_EXTRAS}}


def staged_patch(root: Path) -> bytes:
    changed = git(root, "diff", "--cached", "--name-only", "-z").split(b"\0")
    if any(sensitive(Path(os.fsdecode(name))) for name in changed if name):
        raise ArchiveError("Staged credential filenames cannot be collected in a Git index patch.")
    return git(root, "diff", "--cached", "--binary", "--full-index", "--no-ext-diff", "--no-textconv")


def select_source(root: Path, scratch: Path) -> tuple[list[Payload], dict, list[str]]:
    actual = Path(os.fsdecode(git(root, "rev-parse", "--show-toplevel")).strip()).resolve()
    if actual != root:
        raise ArchiveError("A source snapshot must name the repository root itself.")
    state = git_state(root)
    exclusions = ["Git-ignored untracked files, rebuildable dependencies/caches, and .git configuration/hooks are excluded.",
                  "Git bundle contains all refs and their history; historical objects are not redacted.",
                  "Git index flags/extensions and sparse-checkout configuration are not included; staged content is preserved as index.patch when nonempty.",
                  "Application startup/business restore and database consistency are not tested."]
    payloads = []
    names = git(root, "ls-files", "--cached", "--others", "--exclude-standard", "-z").split(b"\0")
    names = sorted(set(names) | {os.fsencode(name) for name in SOURCE_EXTRAS if (root / name).exists()})
    for raw in names:
        if not raw:
            continue
        relative = os.fsdecode(raw)
        path = root / relative
        if not path.exists() and not path.is_symlink():
            exclusions.append(f"Deleted working-tree file: {relative}")
            continue
        if sensitive(path):
            exclusions.append(f"Live credential filename excluded: {relative}")
            continue
        path = source_path(root, relative)
        payloads.append(Payload(path, archive_name("worktree/" + relative.replace("\\", "/"))))
    bundle = scratch / "repository.bundle"
    git(root, "bundle", "create", str(bundle), "--all")
    git(root, "bundle", "verify", str(bundle))
    index_patch = staged_patch(root)
    if index_patch:
        patch_file = scratch / "index.patch"
        patch_file.write_bytes(index_patch)
        payloads.append(Payload(patch_file, "index.patch"))
    if git_state(root) != state:
        raise ArchiveError("Repository changed while creating its Git bundle.")
    payloads.append(Payload(bundle, "repository.bundle"))
    return validate_payloads(payloads), state, exclusions


def check_container(path: Path) -> None:
    if path.suffix.casefold() in {".zip", ".airead"}:
        try:
            with zipfile.ZipFile(path) as archive:
                if archive.testzip() is not None:
                    raise ArchiveError("A selected source ZIP failed CRC validation.")
        except (zipfile.BadZipFile, RuntimeError, NotImplementedError):
            raise ArchiveError("A selected source ZIP cannot be completely verified.") from None


def write_payload(archive: zipfile.ZipFile, payload: Payload) -> tuple[int, str]:
    info = zipfile.ZipInfo.from_file(payload.source, payload.name, strict_timestamps=False)
    suffix = payload.source.suffix.casefold()
    large_binary = info.file_size >= 16 * CHUNK and suffix not in TEXT
    info.compress_type = zipfile.ZIP_STORED if suffix in STORED or large_binary else zipfile.ZIP_DEFLATED
    digest = hashlib.sha256()
    size = 0
    with payload.source.open("rb") as source, archive.open(info, "w", force_zip64=True) as target:
        for block in iter(lambda: source.read(CHUNK), b""):
            target.write(block)
            digest.update(block)
            size += len(block)
    return size, digest.hexdigest()


def verify_archive(path: Path, manifest: dict, metadata: dict[str, bytes], scratch: Path) -> None:
    expected = {entry["path"]: (entry["size"], entry["sha256"]) for entry in manifest["files"]}
    expected.update({name: (len(data), hashlib.sha256(data).hexdigest()) for name, data in metadata.items()})
    # All entries are independently read/decompressed/hash checked. One largest
    # payload is also materialized and reread on D:, bounding extra disk usage.
    sample = max(manifest["files"], key=lambda item: item["size"])["path"]
    restored = scratch / "restore-sample.bin"
    with zipfile.ZipFile(path) as archive:
        if len(archive.infolist()) != len(expected) or set(archive.namelist()) != set(expected):
            raise ArchiveError("ZIP member list differs from the manifest.")
        for info in archive.infolist():
            digest = hashlib.sha256()
            size = 0
            sink = restored.open("xb") if info.filename == sample else None
            try:
                with archive.open(info) as source:
                    for block in iter(lambda: source.read(CHUNK), b""):
                        digest.update(block)
                        size += len(block)
                        if sink:
                            sink.write(block)
            finally:
                if sink:
                    sink.close()
            if (size, digest.hexdigest()) != expected[info.filename]:
                raise ArchiveError("ZIP payload hash verification failed.")
    if (restored.stat().st_size, sha256_file(restored)) != expected[sample]:
        raise ArchiveError("D: restored sample verification failed.")
    restored.unlink()


def prepare_archive(spec: dict, project: str, vault: Path, scratch: Path,
                    now: datetime, version: str | None = None) -> Prepared:
    if not isinstance(spec, dict):
        raise ArchiveError("Each archive specification must be an object.")
    description = component(spec.get("description"), "description")
    kind = spec.get("kind", "files")
    if kind not in {"source", "files"}:
        raise ArchiveError("Unsupported archive kind.")
    backup_type = "源码快照" if kind == "source" else spec.get("type")
    if backup_type not in TYPES:
        raise ArchiveError("Unsupported archive type.")
    if not isinstance(spec.get("source_root"), str) or not Path(spec["source_root"]).is_absolute():
        raise ArchiveError("Each archive needs an absolute source_root.")
    root = Path(spec["source_root"]).absolute()
    if not re.fullmatch(r"[A-Za-z]:", root.drive):
        raise ArchiveError("Only local Windows drive source roots are supported.")
    reject_links(root)
    root = root.resolve(strict=True)
    if not root.is_dir():
        raise ArchiveError("source_root must be a directory.")
    if vault.is_relative_to(root):
        raise ArchiveError("A source tree cannot contain the archive vault.")
    if root.is_relative_to(vault):
        relative = root.relative_to(vault)
        transaction = scratch.parent.resolve()
        # An explicitly prepared, independent pre-change snapshot may already
        # live on D: staging. Never recurse into the active archive transaction,
        # staging as a whole, or published historical archive directories.
        if (len(relative.parts) < 2 or relative.parts[0].casefold() != ".staging"
                or root.is_relative_to(transaction) or transaction.is_relative_to(root)):
            raise ArchiveError("Only independent explicit staging sources may be below the vault.")
    scratch.mkdir()
    repository = None
    exclusions = spec.get("exclusions", [])
    if not isinstance(exclusions, list) or any(not isinstance(x, str) for x in exclusions):
        raise ArchiveError("exclusions must be a list of strings.")
    exclusions = list(exclusions)
    exclusions.append("Empty directories, filesystem ACLs and alternate data streams are not included.")
    if kind == "source":
        payloads, repository, automatic = select_source(root, scratch)
        exclusions.extend(automatic)
    else:
        payloads = select_entries(spec, root)
    scope = spec.get("scope", "Tracked and nonignored untracked working-tree files plus all-ref Git bundle." if kind == "source" else "")
    if not isinstance(scope, str) or not scope.strip():
        raise ArchiveError("Each files archive needs a nonempty scope description.")
    archive_id = uuid.uuid4().hex
    stamp = now.strftime("%Y-%m-%d_%H%M%S")
    filename = f"{project}__{stamp}__{backup_type}__{description}__{archive_id[:8]}.zip"
    destination = vault / project / now.strftime("%Y-%m") / filename
    temporary = scratch / "archive.partial"
    files = []
    states = {}
    for payload in payloads:
        before = fingerprint(payload.source)
        digest = sha256_file(payload.source)
        check_container(payload.source)
        if fingerprint(payload.source) != before:
            raise ArchiveError("A selected source changed during preflight.")
        states[payload.name] = before
        files.append({"path": payload.name, "source_path": str(payload.source),
                      "size": before[2], "mtime_ns": before[3], "sha256": digest})
    manifest = {"schema_version": 1, "id": archive_id, "project": project,
                "at": now.isoformat(), "timezone": "Asia/Shanghai", "type": backup_type,
                "description": description, "source_root": str(root), "source": str(root), "scope": scope,
                "exclusions": exclusions, "complete_backup": False,
                "source_state": "retained", "version": version, "repository": repository,
                "verification": "Preflight SHA256, streaming SHA256, independent source reread, all ZIP entry SHA256/CRC, D: restored largest payload sample.",
                "application_restore": "not tested", "files": files}
    readme = (f"Archive {archive_id}\nCreated {now.isoformat()} Asia/Shanghai\n"
              f"Project: {project}\nType: {backup_type}\nOriginal root: {root}\nScope: {scope}\n\n"
              "See manifest.json for original paths, actual file times, exclusions and SHA256.\n"
              "Verify all hashes before recovery; restore into a NEW D: directory first.\n"
              "Ordinary mappings retain the declared ZIP paths. Sources are never removed.\n"
              "For source snapshots, use a NEW EMPTY destination and these commands:\n"
              "  git clone --no-checkout repository.bundle restored-repository\n"
              "  git -C restored-repository reset --mixed <repository.head from manifest.json>\n"
              "Then overlay the full contents of worktree/ into restored-repository. Do not\n"
              "checkout files first: committed files deleted in the source must remain absent.\n"
              "The mixed reset selects the exact original HEAD/index without writing old files.\n"
              "If index.patch exists, restore staged content before overlaying worktree/:\n"
              "  git -C restored-repository apply --cached <absolute path to index.patch>\n"
              "This preserves partially staged content independently of current worktree files.\n"
              "Index flags/extensions and sparse-checkout settings require separate setup.\n"
              "Ignored dependencies/runtime/data/config must be restored separately. Git remote\n"
              "configuration is excluded. Bundle history may contain historical private material.\n"
              "Application startup/business restore and database consistency are NOT verified.\n"
              "This archive is not asserted to be a complete backup.\n").encode("utf-8")
    metadata = {f"{META}/manifest.json": json_bytes(manifest), f"{META}/RESTORE.txt": readme,
                "archive_manifest.json": json_bytes({
                    "source": str(root), "scope": scope, "type": backup_type,
                    "complete_backup": False, "manifest_path": f"{META}/manifest.json"})}
    with zipfile.ZipFile(temporary, "x", compression=zipfile.ZIP_DEFLATED, compresslevel=6, allowZip64=True) as archive:
        for payload, entry in zip(payloads, files):
            if fingerprint(payload.source) != states[payload.name]:
                raise ArchiveError("A source changed before its ZIP write.")
            if write_payload(archive, payload) != (entry["size"], entry["sha256"]):
                raise ArchiveError("A source changed while being streamed into ZIP.")
        for name, data in metadata.items():
            archive.writestr(name, data)
    verify_archive(temporary, manifest, metadata, scratch)
    # Reopen each original independently after ZIP verification. Comparing mtime
    # alone would miss same-size writes with deliberately preserved timestamps.
    def verify_sources() -> None:
        for payload, entry in zip(payloads, files):
            if (fingerprint(payload.source) != states[payload.name]
                    or sha256_file(payload.source) != entry["sha256"]
                    or fingerprint(payload.source) != states[payload.name]):
                raise ArchiveError("Independent source stability verification failed.")
        if repository is not None and git_state(root) != repository:
            raise ArchiveError("Repository selection, status, HEAD or refs changed during backup.")
        if kind == "files" and select_entries(spec, root) != payloads:
            raise ArchiveError("The selected directory file set changed during backup.")

    verify_sources()
    record = {"id": archive_id, "at": now.isoformat(), "project": project,
              "type": backup_type, "path": str(destination), "source_path": str(root),
              "files": len(files), "bytes": sum(entry["size"] for entry in files),
              "archive_bytes": temporary.stat().st_size, "sha256": sha256_file(temporary),
              "scope": scope, "exclusions": exclusions, "complete_backup": False,
              "source_state": "retained", "version": version,
              "checks": ["Selected input ZIP CRC validation passed (where applicable)",
                         "Source stat + preflight/streaming/independent-reread SHA256 agree",
                         "All ZIP members SHA256/size/CRC passed", "Largest payload restored/reread on D:",
                         "Git all-ref bundle verify passed" if repository else "Explicit mapped file set stable",
                         "Application restore not tested"]}
    # Windows FlushFileBuffers requires a writable handle.
    with temporary.open("r+b") as stream:
        os.fsync(stream.fileno())
    return Prepared(temporary, destination, record, verify_sources)


def durable_json(path: Path, value: object) -> None:
    with path.open("xb") as stream:
        stream.write(json_bytes(value))
        stream.flush()
        os.fsync(stream.fileno())


def write_sidecar(destination: Path, digest: str, transaction: Path) -> None:
    sidecar = destination.with_suffix(destination.suffix + ".sha256")
    data = f"{digest}  {destination.name}\n".encode("utf-8")
    if sidecar.exists():
        reject_links(sidecar)
        if sidecar.read_bytes() != data:
            raise ArchiveError("An existing SHA256 sidecar has different content.")
        return
    temporary = transaction / f"sidecar-{uuid.uuid4().hex}.tmp"
    with temporary.open("xb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    try:
        try:
            os.link(temporary, sidecar)
        except FileExistsError:
            reject_links(sidecar)
            if sidecar.read_bytes() != data:
                raise ArchiveError("An existing SHA256 sidecar has different content.") from None
    finally:
        temporary.unlink()


def publish(prepared: list[Prepared], transaction: Path) -> list[dict]:
    # A later archive may have taken a long time: recheck earlier sources too,
    # before the first member of this transaction can become public.
    for item in prepared:
        item.verify_sources()
    records = [item.record for item in prepared]
    # This receipt remains on D: if publishing/catalog registration is interrupted.
    vault = prepared[0].destination.parent.parent.parent
    durable_json(transaction / "transaction.json", {
        "schema_version": 1, "vault": str(vault), "transaction": str(transaction),
        "items": [{"id": item.record["id"], "temporary": item.temporary.relative_to(transaction).as_posix(),
                   "destination": str(item.destination)} for item in prepared]})
    durable_json(transaction / "receipt.json", records)
    for item in prepared:
        require_d(item.destination.parent)
        item.destination.parent.mkdir(parents=True, exist_ok=True)
        # Hard-link creation is atomic and fails if any existing archive has the
        # same name; same-volume D: staging avoids copying a visible partial ZIP.
        os.link(item.temporary, item.destination)
        write_sidecar(item.destination, item.record["sha256"], transaction)
    return records


def cleanup_transaction(transaction: Path, vault: Path) -> None:
    if transaction.resolve().parent != vault / ".staging":
        raise ArchiveError("Refusing cleanup outside this vault's immediate staging transaction.")
    require_d(transaction)
    for folder, dirs, files in os.walk(transaction, followlinks=False):
        for name in dirs + files:
            reject_links(Path(folder) / name)
    shutil.rmtree(transaction)


def register_records(records: list[dict], vault: Path) -> None:
    # Primary-owned, append-only/idempotent catalog integration.
    if __package__:
        from .archive_catalog import register
    else:
        from archive_catalog import register
    register(records, vault)


def resume_receipt(receipt: Path, vault: Path = DEFAULT_VAULT) -> list[dict]:
    """Recover only the original vault transaction, rehashing every ZIP first."""
    vault = require_d(vault)
    receipt = receipt.absolute()
    reject_links(receipt)
    receipt = receipt.resolve(strict=True)
    transaction = receipt.parent
    if receipt.name != "receipt.json" or transaction.parent != vault / ".staging":
        raise ArchiveError("Receipt must belong to an immediate transaction in its original D: vault.")
    transaction_file = transaction / "transaction.json"
    reject_links(transaction_file)
    metadata = json.loads(transaction_file.read_text(encoding="utf-8"))
    records = json.loads(receipt.read_text(encoding="utf-8"))
    if (not isinstance(metadata, dict) or metadata.get("schema_version") != 1
            or os.path.normcase(metadata.get("vault", "")) != os.path.normcase(str(vault))
            or os.path.normcase(metadata.get("transaction", "")) != os.path.normcase(str(transaction))
            or not isinstance(records, list) or not records
            or not isinstance(metadata.get("items"), list) or len(metadata["items"]) != len(records)):
        raise ArchiveError("Transaction metadata does not match this receipt and vault.")
    pending = []
    for record, item in zip(records, metadata["items"]):
        if not isinstance(record, dict) or not isinstance(item, dict):
            raise ArchiveError("Receipt records and transaction items must be objects.")
        project = component(record.get("project"), "project")
        digest = record.get("sha256", "")
        if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise ArchiveError("Invalid receipt SHA256.")
        destination = Path(record["path"]).absolute()
        if destination.parent.parent != vault / project:
            raise ArchiveError("Receipt destination is outside its original project/month.")
        reject_links(destination, allow_missing=True)
        destination = destination.resolve()
        if (destination.parent.parent != vault / project or destination.suffix.casefold() != ".zip"
                or not re.fullmatch(r"\d{4}-\d{2}", destination.parent.name)
                or record["id"] != item.get("id") or str(destination) != item.get("destination")):
            raise ArchiveError("Receipt destination is outside its original project/month.")
        temporary = transaction / archive_name(item.get("temporary"))
        reject_links(temporary, allow_missing=True)
        temporary = temporary.resolve()
        if not temporary.is_relative_to(transaction) or temporary.name != "archive.partial":
            raise ArchiveError("Receipt temporary ZIP is outside this transaction.")
        # Keep all pending sources until the full replay is registered. Existing
        # hard-linked destinations and pending ZIPs must both match the receipt.
        available = [path for path in (temporary, destination) if path.exists()]
        if not available:
            raise ArchiveError("Neither the published nor temporary receipt ZIP exists.")
        for path in available:
            if fingerprint(path)[2] != record.get("archive_bytes") or sha256_file(path) != digest:
                raise ArchiveError("Receipt ZIP hash or size no longer matches.")
        sidecar = destination.with_suffix(destination.suffix + ".sha256")
        if sidecar.exists():
            reject_links(sidecar)
            if sidecar.read_bytes() != f"{digest}  {destination.name}\n".encode("utf-8"):
                raise ArchiveError("An existing SHA256 sidecar has different content.")
        pending.append((record, temporary, destination))
    # Every member passed before replay can publish any missing destination.
    for record, temporary, destination in pending:
        destination.parent.mkdir(parents=True, exist_ok=True)
        if not destination.exists():
            try:
                os.link(temporary, destination)
            except FileExistsError:
                reject_links(destination)
                if fingerprint(destination)[2] != record["archive_bytes"] or sha256_file(destination) != record["sha256"]:
                    raise ArchiveError("A competing destination differs from the receipt.") from None
        write_sidecar(destination, record["sha256"], transaction)
    register_records(records, vault)
    cleanup_transaction(transaction, vault)
    return records


def create_archives(plan: dict, vault: Path = DEFAULT_VAULT, *, version: str | None = None) -> list[dict]:
    vault = require_d(vault)
    if not isinstance(plan, dict):
        raise ArchiveError("Plan must be a JSON object.")
    project = component(plan.get("project"), "project")
    specs = plan.get("archives")
    if not isinstance(specs, list) or not specs:
        raise ArchiveError("Plan needs a nonempty archives list.")
    staging = vault / ".staging"
    staging.mkdir(parents=True, exist_ok=True)
    now = datetime.now(CHINA)
    transaction = Path(tempfile.mkdtemp(prefix=f"{project}-", dir=staging))
    published = False
    try:
        prepared = [prepare_archive(spec, project, vault, transaction / f"item-{i}", now, version)
                    for i, spec in enumerate(specs)]
        records = publish(prepared, transaction)
        published = True
        register_records(records, vault)
    except BaseException:
        # Preserve a receipt whenever publication might have started. The receipt
        # permits retrying register without ever rebuilding or overwriting ZIPs.
        if not published and not (transaction / "receipt.json").exists():
            cleanup_transaction(transaction, vault)
        raise
    cleanup_transaction(transaction, vault)
    return records


def release_plan(release: Path, version: str, root: Path) -> dict:
    component(version, "version")
    release = release.absolute()
    if not re.fullmatch(r"[A-Za-z]:", release.drive):
        raise ArchiveError("Release must be on a local Windows drive.")
    reject_links(release)
    release = release.resolve(strict=True)
    if not release.is_file() or release.suffix.casefold() != ".exe":
        raise ArchiveError("Release must be an existing Windows EXE.")
    return {"project": "GPT-AIRead", "archives": [
        {"kind": "source", "source_root": str(root), "description": f"Windows-{version}-源码"},
        {"type": "历史发布", "source_root": str(release.parent),
         "description": f"Windows-{version}", "scope": f"Windows installer {release.name}",
         "entries": [{"source": release.name, "path": release.name}],
         "exclusions": ["Runtime installation, user workspace/database and models are not included."]}]}


def main(argv: list[str] | None = None) -> int:
    # Machine-readable records use UTF-8 even when Windows redirected stdout
    # would otherwise choose the locale code page.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--plan", type=Path)
    mode.add_argument("--release", type=Path)
    mode.add_argument("--resume-receipt", type=Path)
    parser.add_argument("--version")
    parser.add_argument("--vault", type=Path, default=DEFAULT_VAULT)
    args = parser.parse_args(argv)
    try:
        if args.resume_receipt:
            if args.version:
                raise ArchiveError("--version is only valid with --release.")
            records = resume_receipt(args.resume_receipt, args.vault)
            print(json.dumps(records, ensure_ascii=False, indent=2))
            return 0
        if args.release:
            if not args.version:
                raise ArchiveError("--release requires --version.")
            plan = release_plan(args.release, args.version, Path(__file__).resolve().parent.parent)
        else:
            if args.version:
                raise ArchiveError("--version is only valid with --release.")
            plan = json.loads(args.plan.read_text(encoding="utf-8-sig"))
        records = create_archives(plan, args.vault, version=args.version)
    except (ArchiveError, OSError, ValueError, TypeError, KeyError, zipfile.BadZipFile, RuntimeError, ImportError) as exc:
        # Do not dump arbitrary OS/Git exceptions that could disclose credentials.
        message = str(exc) if isinstance(exc, ArchiveError) else type(exc).__name__
        print(f"Archive failed: {message}. Sources were retained; inspect D: staging receipts if publication started.", file=sys.stderr)
        return 1
    print(json.dumps(records, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
