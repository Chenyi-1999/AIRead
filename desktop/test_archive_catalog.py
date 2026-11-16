import csv
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from desktop import archive_catalog


class ArchiveCatalogTests(unittest.TestCase):
    def test_retry_after_interruption_preserves_existing_entries(self):
        scratch = Path("D:/A_GPT/AIRead-Desktop-QA/archive-catalog-tests")
        if not Path("D:/").is_dir():
            self.skipTest("D: is required for the Windows archive workflow")
        scratch.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=scratch) as temporary:
            vault = Path(temporary)
            archive = vault / "GPT-AIRead" / "2026-11" / "sample.zip"
            archive.parent.mkdir(parents=True)
            archive.write_bytes(b"catalog fixture")
            record = {"id": "test-airead", "at": "2026-11-15T00:00:00+08:00",
                      "project": "GPT-AIRead", "type": "历史发布", "path": str(archive),
                      "archive_bytes": archive.stat().st_size, "scope": "测试", "files": 1,
                      "source_path": "fixture", "exclusions": [], "checks": ["test"],
                      "sha256": hashlib.sha256(archive.read_bytes()).hexdigest()}
            old = '{"id":"other","note":"保留原记录"}'.encode()
            journal = vault / "archive-index.jsonl"
            journal.write_bytes(old)
            csv_path = vault / "00-备份索引.csv"
            with csv_path.open("w", encoding="utf-8-sig", newline="") as stream:
                writer = csv.DictWriter(stream, fieldnames=archive_catalog.COLUMNS)
                writer.writeheader()
                writer.writerow({"项目": "先前项目", "归档路径": "other.zip", "说明": "保留原备注"})
            previous_csv = csv_path.read_bytes()
            append = archive_catalog.append_text

            def interrupted(path, text, **kwargs):
                if path.name == "CHANGELOG.md":
                    raise OSError("simulated log interruption")
                append(path, text, **kwargs)

            with patch.object(archive_catalog, "append_text", side_effect=interrupted):
                with self.assertRaises(OSError):
                    archive_catalog.register([record], vault)
            archive_catalog.register([record], vault)
            archive_catalog.register([record], vault)
            self.assertTrue(csv_path.read_bytes().startswith(previous_csv))
            with csv_path.open(encoding="utf-8-sig", newline="") as stream:
                self.assertEqual([row["项目"] for row in csv.DictReader(stream)], ["先前项目", "GPT-AIRead"])
            self.assertTrue(journal.read_bytes().startswith(old))
            self.assertEqual([json.loads(row)["id"] for row in journal.read_text(encoding="utf-8").splitlines()],
                             ["other", "test-airead"])
            for filename in ["INDEX.md", "CHANGELOG.md"]:
                self.assertEqual((vault / filename).read_text(encoding="utf-8").count(record["id"]), 1)
