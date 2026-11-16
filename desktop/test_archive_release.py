"""Regression checks use synthetic sources and a private temporary D: vault."""

from datetime import datetime
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import patch
import zipfile

from desktop import archive_release as engine


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        parent = Path("D:/A_GPT/AIRead-Desktop-QA/archive-engine-tests")
        parent.mkdir(parents=True, exist_ok=True)
        self.root = Path(tempfile.mkdtemp(prefix="case-", dir=parent))
        self.source = self.root / "source"
        self.source.mkdir()
        self.vault = self.root / "vault"
        self.saved = []
        self.catalog = types.ModuleType("desktop.archive_catalog")
        self.catalog.register = lambda records, vault: self.saved.extend(records)
        self.catalog_patch = patch.dict(sys.modules, {"desktop.archive_catalog": self.catalog})
        self.catalog_patch.start()
        self.addCleanup(self.catalog_patch.stop)
        self.addCleanup(self.clean_root)
        (self.source / "hello.txt").write_text("original text\n", encoding="utf-8")

    def clean_root(self):
        expected = Path("D:/A_GPT/AIRead-Desktop-QA/archive-engine-tests").resolve()
        if self.root.resolve().parent != expected:
            raise AssertionError("Refusing cleanup outside the private D: test root")

        def writable(function, path, _):
            os.chmod(path, stat.S_IWRITE)
            function(path)

        shutil.rmtree(self.root, onerror=writable)

    def spec(self, **values):
        spec = {"type": "历史发布", "description": "synthetic-QA",
                "source_root": str(self.source), "scope": "Synthetic QA only",
                "entries": [{"source": "hello.txt", "path": "files/hello.txt"}]}
        spec.update(values)
        return spec

    def plan(self, *specs):
        return {"project": "QA-Archive", "archives": list(specs or [self.spec()])}

    def prepare(self, spec=None):
        transaction = self.root / "transaction"
        transaction.mkdir()
        item = engine.prepare_archive(spec or self.spec(), "QA-Archive", self.vault,
                                      transaction / "item", datetime.now(engine.CHINA))
        return item, transaction

    def test_success_manifest_and_nonoverwriting_second_run(self):
        with zipfile.ZipFile(self.source / "data.zip", "w") as archive:
            archive.writestr("text.txt", "inner archive")
        plan = self.plan(self.spec(entries=[{"source": ".", "path": "files"}]))
        first = engine.create_archives(plan, self.vault)[0]
        second = engine.create_archives(plan, self.vault)[0]
        self.assertNotEqual(first["path"], second["path"])
        self.assertEqual(len(self.saved), 2)
        output = Path(first["path"])
        self.assertEqual(engine.sha256_file(output), first["sha256"])
        self.assertTrue(output.with_suffix(".zip.sha256").is_file())
        with zipfile.ZipFile(output) as archive:
            manifest = json.loads(archive.read("__archive__/manifest.json"))
            compatibility = json.loads(archive.read("archive_manifest.json"))
            self.assertEqual(compatibility["manifest_path"], "__archive__/manifest.json")
            self.assertEqual(compatibility["source"], str(self.source))
            self.assertEqual(manifest["source"], str(self.source))
            self.assertEqual(archive.getinfo("files/data.zip").compress_type, zipfile.ZIP_STORED)
            self.assertEqual(archive.getinfo("files/hello.txt").compress_type, zipfile.ZIP_DEFLATED)
            self.assertFalse(manifest["complete_backup"])
        self.assertFalse(any((self.vault / ".staging").iterdir()))

    def test_cli_real_catalog_integration(self):
        plan_path = self.root / "plan.json"
        plan_path.write_text(json.dumps(self.plan(), ensure_ascii=False), encoding="utf-8")
        result = subprocess.run([sys.executable, str(Path(engine.__file__)), "--plan", str(plan_path),
                                 "--vault", str(self.vault)], capture_output=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr.decode("utf-8", errors="replace"))
        records = json.loads(result.stdout.decode("utf-8"))
        for filename in ("00-备份索引.csv", "archive-index.jsonl", "INDEX.md", "CHANGELOG.md"):
            self.assertTrue((self.vault / filename).is_file(), filename)
        self.assertEqual(json.loads((self.vault / "archive-index.jsonl").read_text(encoding="utf-8"))["id"],
                         records[0]["id"])

    def test_independent_read_catches_same_size_preserved_mtime_mutation(self):
        original_verify = engine.verify_archive

        def mutate(*args):
            original_verify(*args)
            source = self.source / "hello.txt"
            info = source.stat()
            source.write_text("modified text\n", encoding="utf-8")
            os.utime(source, ns=(info.st_atime_ns, info.st_mtime_ns))

        with patch.object(engine, "verify_archive", side_effect=mutate):
            with self.assertRaisesRegex(engine.ArchiveError, "stability"):
                engine.create_archives(self.plan(), self.vault)
        self.assertFalse(list(self.vault.glob("*/*/*.zip")))
        self.assertEqual(self.saved, [])

    def test_later_failure_does_not_publish_earlier_archive(self):
        bad = self.spec(entries=[{"source": "missing.txt", "path": "missing.txt"}])
        with self.assertRaises(engine.ArchiveError):
            engine.create_archives(self.plan(self.spec(), bad), self.vault)
        self.assertFalse(list(self.vault.glob("*/*/*.zip")))
        self.assertTrue((self.source / "hello.txt").is_file())

    def test_case_collision_and_parent_traversal_are_rejected(self):
        for entries in ([{"source": "hello.txt", "path": "A.txt"},
                         {"source": "hello.txt", "path": "a.txt"}],
                        [{"source": "hello.txt", "path": "../escape.txt"}],
                        [{"source": "../other.txt", "path": "other.txt"}]):
            with self.subTest(entries=entries), self.assertRaises(engine.ArchiveError):
                engine.create_archives(self.plan(self.spec(entries=entries)), self.vault)

    def test_existing_archive_is_not_overwritten(self):
        item, transaction = self.prepare()
        item.destination.parent.mkdir(parents=True)
        item.destination.write_bytes(b"existing archive sentinel")
        with self.assertRaises(FileExistsError):
            engine.publish([item], transaction)
        self.assertEqual(item.destination.read_bytes(), b"existing archive sentinel")
        self.assertTrue((transaction / "receipt.json").is_file())

    def test_catalog_failure_retains_verified_archive_and_receipt(self):
        self.catalog.register = lambda *_: (_ for _ in ()).throw(RuntimeError("catalog unavailable"))
        with self.assertRaises(RuntimeError):
            engine.create_archives(self.plan(), self.vault)
        receipts = list((self.vault / ".staging").glob("*/receipt.json"))
        self.assertEqual(len(receipts), 1)
        record = json.loads(receipts[0].read_text(encoding="utf-8"))[0]
        self.assertEqual(engine.sha256_file(Path(record["path"])), record["sha256"])
        self.assertTrue(Path(record["path"]).with_suffix(".zip.sha256").is_file())

    def test_resume_replays_interrupted_multi_archive_publish_and_sidecars(self):
        original_link = engine.os.link
        calls = 0

        def interrupted(source, destination):
            nonlocal calls
            if str(destination).endswith(".zip"):
                calls += 1
                if calls == 2:
                    raise OSError("synthetic publication interruption")
            return original_link(source, destination)

        with patch.object(engine.os, "link", side_effect=interrupted):
            with self.assertRaises(OSError):
                engine.create_archives(self.plan(self.spec(), self.spec(description="second")), self.vault)
        receipt = next((self.vault / ".staging").glob("*/receipt.json"))
        pending = json.loads(receipt.read_text(encoding="utf-8"))
        self.assertTrue(Path(pending[0]["path"]).is_file())
        self.assertFalse(Path(pending[1]["path"]).exists())
        Path(pending[0]["path"]).with_suffix(".zip.sha256").unlink()
        records = engine.resume_receipt(receipt, self.vault)
        self.assertEqual(len(records), 2)
        self.assertEqual(len(self.saved), 2)
        self.assertFalse(receipt.parent.exists())
        for record in records:
            path = Path(record["path"])
            self.assertEqual(engine.sha256_file(path), record["sha256"])
            self.assertTrue(path.with_suffix(".zip.sha256").is_file())

    def test_resume_refuses_modified_archive_and_other_vault(self):
        self.catalog.register = lambda *_: (_ for _ in ()).throw(RuntimeError("catalog unavailable"))
        with self.assertRaises(RuntimeError):
            engine.create_archives(self.plan(), self.vault)
        receipt = next((self.vault / ".staging").glob("*/receipt.json"))
        record = json.loads(receipt.read_text(encoding="utf-8"))[0]
        with self.assertRaises(engine.ArchiveError):
            engine.resume_receipt(receipt, self.root / "other-vault")
        path = Path(record["path"])
        with path.open("r+b") as stream:
            stream.write(b"bad")
        with self.assertRaisesRegex(engine.ArchiveError, "hash or size"):
            engine.resume_receipt(receipt, self.vault)
        self.assertTrue(receipt.exists())
        self.assertTrue(path.exists())

    def test_resume_uses_existing_archive_if_staged_zip_already_removed(self):
        self.catalog.register = lambda *_: (_ for _ in ()).throw(RuntimeError("catalog unavailable"))
        with self.assertRaises(RuntimeError):
            engine.create_archives(self.plan(), self.vault)
        receipt = next((self.vault / ".staging").glob("*/receipt.json"))
        staged_zip = next(receipt.parent.glob("item-*/archive.partial"))
        staged_zip.unlink()
        self.catalog.register = lambda records, vault: self.saved.extend(records)
        engine.resume_receipt(receipt, self.vault)
        self.assertEqual(len(self.saved), 1)
        self.assertFalse(receipt.parent.exists())

    def test_crc_valid_but_wrong_payload_hash_is_rejected(self):
        item, _ = self.prepare()
        with zipfile.ZipFile(item.temporary) as archive:
            members = {name: archive.read(name) for name in archive.namelist()}
        manifest = json.loads(members["__archive__/manifest.json"])
        metadata = {key: value for key, value in members.items()
                    if key.startswith("__archive__/") or key == "archive_manifest.json"}
        members["files/hello.txt"] = b"CRC-valid wrong content"
        with zipfile.ZipFile(item.temporary, "w") as archive:
            for name, data in members.items():
                archive.writestr(name, data)
        with self.assertRaisesRegex(engine.ArchiveError, "hash verification"):
            engine.verify_archive(item.temporary, manifest, metadata, item.temporary.parent)

    def test_c_vault_is_rejected_without_writing(self):
        with self.assertRaisesRegex(engine.ArchiveError, "D:"):
            engine.create_archives(self.plan(), Path("C:/never-created-archive-vault"))

    def init_repository(self):
        def run(*args):
            subprocess.run(["git", "-C", str(self.source), *args], check=True, capture_output=True)
        run("init")
        (self.source / ".gitignore").write_text("ignored.txt\nstudio/books/laoshiren_ch208.json\n", encoding="utf-8")
        run("add", ".")
        run("-c", "user.name=Archive QA", "-c", "user.email=archive-qa@localhost", "commit", "-m", "QA initial")
        (self.source / "hello.txt").write_text("uncommitted working tree\n", encoding="utf-8")
        (self.source / "untracked.txt").write_text("untracked\n", encoding="utf-8")
        (self.source / "ignored.txt").write_text("ignored\n", encoding="utf-8")
        extra = self.source / "studio/books/laoshiren_ch208.json"
        extra.parent.mkdir(parents=True)
        extra.write_text('{"chapter":208}', encoding="utf-8")

    def test_source_snapshot_bundle_dirty_untracked_and_explicit_ignored_extra(self):
        self.init_repository()
        spec = {"kind": "source", "description": "source-QA", "source_root": str(self.source)}
        record = engine.create_archives(self.plan(spec), self.vault)[0]
        with zipfile.ZipFile(record["path"]) as archive:
            names = archive.namelist()
            self.assertIn("worktree/untracked.txt", names)
            self.assertIn("worktree/studio/books/laoshiren_ch208.json", names)
            self.assertNotIn("worktree/ignored.txt", names)
            self.assertEqual(archive.read("worktree/hello.txt"), (self.source / "hello.txt").read_bytes())
            bundle = self.root / "restored.bundle"
            bundle.write_bytes(archive.read("repository.bundle"))
        restored = self.root / "restored"
        subprocess.run(["git", "clone", str(bundle), str(restored)], check=True, capture_output=True)
        self.assertEqual((restored / "hello.txt").read_text(), "original text\n")

    def test_source_restores_partially_staged_content_without_reintroducing_deletions(self):
        self.init_repository()

        def run(root, *args):
            return subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True).stdout

        (self.source / "hello.txt").write_text("staged version\n", encoding="utf-8")
        run(self.source, "add", "hello.txt")
        staged = run(self.source, "show", ":hello.txt")
        (self.source / "hello.txt").write_text("later working version\n", encoding="utf-8")
        (self.source / ".gitignore").unlink()
        spec = {"kind": "source", "description": "partial-stage-QA", "source_root": str(self.source)}
        record = engine.create_archives(self.plan(spec), self.vault)[0]
        extracted = self.root / "extracted"
        extracted.mkdir()
        with zipfile.ZipFile(record["path"]) as archive:
            archive.extractall(extracted)
        manifest = json.loads((extracted / "__archive__/manifest.json").read_text(encoding="utf-8"))
        restored = self.root / "restored"
        subprocess.run(["git", "clone", "--no-checkout", str(extracted / "repository.bundle"), str(restored)],
                       check=True, capture_output=True)
        run(restored, "reset", "--mixed", manifest["repository"]["head"])
        run(restored, "apply", "--cached", str(extracted / "index.patch"))
        shutil.copytree(extracted / "worktree", restored, dirs_exist_ok=True)
        self.assertEqual(run(restored, "show", ":hello.txt"), staged)
        self.assertEqual((restored / "hello.txt").read_bytes(), (self.source / "hello.txt").read_bytes())
        self.assertFalse((restored / ".gitignore").exists())

    def test_generic_exe_filename_release_flow(self):
        self.init_repository()
        release = self.source / "声间有声书工作室-Setup-x64.exe"
        release.write_bytes(b"MZ synthetic release QA")
        plan = engine.release_plan(release, "1.4.0", self.source)
        records = engine.create_archives(plan, self.vault, version="1.4.0")
        self.assertEqual([record["type"] for record in records], ["源码快照", "历史发布"])
        self.assertTrue(all(record["version"] == "1.4.0" for record in records))
        self.assertTrue(all("1.4.0" in record["path"] for record in records))

    def test_independent_staging_snapshot_is_allowed_but_published_history_is_not(self):
        staged = self.vault / ".staging" / "pre-change" / "snapshot"
        staged.mkdir(parents=True)
        (staged / "hello.txt").write_text("pre-change\n", encoding="utf-8")
        records = engine.create_archives(self.plan(self.spec(source_root=str(staged))), self.vault)
        self.assertTrue(Path(records[0]["path"]).is_file())
        for forbidden in (self.vault, self.vault / ".staging", Path(records[0]["path"]).parent):
            with self.subTest(forbidden=forbidden), self.assertRaises(engine.ArchiveError):
                engine.create_archives(self.plan(self.spec(source_root=str(forbidden))), self.vault)


if __name__ == "__main__":
    unittest.main()
