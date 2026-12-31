"""Book-local, restartable analysis records separate from the active script.

studio.json remains the sole editing authority. Immutable proposals and undo
records are written *before* publishing a pointer in that file. A failed handoff
can leave an unreferenced record, never a partially changed chapter or cast.
"""
from __future__ import annotations

from contextlib import contextmanager
import json
from pathlib import Path
import sqlite3
import uuid

try:
    from .story_outline import project
    from .story_provider import StoryError, serialize
except ImportError:
    from story_outline import project
    from story_provider import StoryError, serialize


_SCHEMA = """
BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY, scope TEXT NOT NULL, plan TEXT NOT NULL, progress TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS runs_by_scope ON runs(scope);
CREATE TABLE IF NOT EXISTS parts (
    run TEXT NOT NULL, chapter TEXT NOT NULL, part INTEGER NOT NULL, data TEXT NOT NULL,
    PRIMARY KEY(run, chapter, part)
);
CREATE TABLE IF NOT EXISTS proposals (
    id TEXT PRIMARY KEY, scope TEXT NOT NULL, chapter TEXT NOT NULL,
    run TEXT NOT NULL, summary TEXT NOT NULL, data TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS proposals_by_book ON proposals(scope, chapter);
CREATE TABLE IF NOT EXISTS editions (
    id TEXT PRIMARY KEY, scope TEXT NOT NULL, data TEXT NOT NULL
);
PRAGMA user_version=1;
COMMIT;
"""

# A v1 book without drafts stays byte-for-byte untouched when reviewed. Add
# the optional table only on the first explicit edit, including on old books.
_DRAFTS = """CREATE TABLE IF NOT EXISTS review_drafts (
    proposal TEXT PRIMARY KEY, scope TEXT NOT NULL, chapter TEXT NOT NULL,
    token TEXT NOT NULL, data TEXT NOT NULL
)"""
_OUTLINE = """CREATE TABLE IF NOT EXISTS chapter_outline (
    scope TEXT NOT NULL, chapter TEXT NOT NULL, proposal TEXT NOT NULL, data TEXT NOT NULL,
    PRIMARY KEY(scope, chapter)
)"""
_BRIEFS = """CREATE TABLE IF NOT EXISTS director_briefs (
    scope TEXT PRIMARY KEY, token TEXT NOT NULL, data TEXT NOT NULL
)"""
_ARCS = """CREATE TABLE IF NOT EXISTS character_arcs (
    scope TEXT PRIMARY KEY, token TEXT NOT NULL, data TEXT NOT NULL, previous TEXT
)"""


def uid():
    return uuid.uuid4().hex


def _read(value):
    try:
        data = json.loads(value)
        if isinstance(data, dict):
            return data
    except (ValueError, RecursionError):
        pass
    raise StoryError("本书的制本记录无法读取，请保留原文件并检查备份。", 409)


class StoryStore:
    def __init__(self, folder):
        self.path = Path(folder) / "story.sqlite3"

    @contextmanager
    def open(self, *, create=False):
        if self.path.is_symlink() or self.path.resolve().parent != self.path.parent.resolve():
            raise StoryError("制本记录的路径无效。", 409)
        if not self.path.exists() and not create:
            raise StoryError("本书还没有情节分析记录。", 404)
        db = None
        try:
            db = sqlite3.connect(self.path, timeout=4)
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version == 0 and create:
                db.executescript(_SCHEMA)
            elif version != 1:
                raise StoryError("请使用兼容的工作室版本读取本书的制本记录。", 409)
            with db:
                yield db
        except sqlite3.Error:
            raise StoryError("无法读写本书制本记录，请检查作品目录、磁盘空间和文件占用。", 503) from None
        finally:
            if db is not None:
                db.close()

    def brief(self, scope):
        if not self.path.exists():
            return "", {}
        with self.open() as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='director_briefs'").fetchone():
                return "", {}
            row = db.execute("SELECT token, data FROM director_briefs WHERE scope=?", (scope,)).fetchone()
            return (row[0], _read(row[1])) if row else ("", {})

    def save_brief(self, scope, expected, value):
        with self.open(create=True) as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(_BRIEFS)
            row = db.execute("SELECT token FROM director_briefs WHERE scope=?", (scope,)).fetchone()
            if (row[0] if row else "") != expected:
                raise StoryError("另一窗口已保存本书说明。请先复制你的修改，再重新打开。", 409)
            # Empty notes keep a version tombstone, so an old window cannot
            # unknowingly resurrect notes that were explicitly cleared.
            db.execute("INSERT OR REPLACE INTO director_briefs VALUES(?,?,?)", (scope, uid(), serialize(value)))

    def arcs(self, scope):
        """Read old v1 books without creating tables or opening a new database."""
        if not self.path.exists():
            return "", {}, False
        with self.open() as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='character_arcs'").fetchone():
                return "", {}, False
            row = db.execute("SELECT token, data, previous IS NOT NULL FROM character_arcs WHERE scope=?",
                             (scope,)).fetchone()
            return (row[0], _read(row[1]), bool(row[2])) if row else ("", {}, False)

    def save_arcs(self, scope, expected, profiles, *, undo=False):
        """One compare-and-swap per book. Never change the cast, script or approvals."""
        with self.open(create=True) as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(_ARCS)
            row = db.execute("SELECT token, data, previous FROM character_arcs WHERE scope=?", (scope,)).fetchone()
            if (row[0] if row else "") != expected:
                raise StoryError("另一窗口已修改人物设定，请重新打开后核对。", 409)
            if undo:
                if not row or row[2] is None:
                    raise StoryError("没有可撤销的人物设定。", 409)
                value, previous = serialize(_read(row[2])), None
            else:
                value, previous = serialize(profiles), row[1] if row else "{}"
            db.execute("INSERT OR REPLACE INTO character_arcs (scope, token, data, previous) VALUES(?,?,?,?)",
                       (scope, uid(), value, previous))

    def start(self, scope, plan, progress):
        with self.open(create=True) as db:
            db.execute("INSERT INTO runs VALUES(?,?,?,?)",
                       (progress["id"], scope, serialize(plan), serialize(progress)))

    def latest(self, scope, *, with_plan=False):
        if not self.path.exists():
            return None
        with self.open() as db:
            row = db.execute("SELECT progress, " + ("plan" if with_plan else "NULL") +
                             " FROM runs WHERE scope=? ORDER BY rowid DESC LIMIT 1", (scope,)).fetchone()
        if not row:
            return None
        return (_read(row[0]), _read(row[1])) if with_plan else _read(row[0])

    def checkpoint(self, progress, *, piece=None, proposals=()):
        """The resume cursor moves in the same transaction as the accepted data."""
        with self.open() as db:
            run = progress["id"]
            if piece:
                chapter, index, part = piece
                db.execute("INSERT INTO parts VALUES(?,?,?,?)", (run, chapter, index, serialize(part)))
            if proposals:
                db.execute(_OUTLINE)
            for scope, chapter, meta, data in proposals:
                db.execute("INSERT INTO proposals VALUES(?,?,?,?,?,?)",
                           (meta["id"], scope, chapter, run, serialize(meta), serialize(data)))
                # Replace only the derived search projection. All historical
                # analyses, decisions and undo records remain immutable.
                db.execute("INSERT OR REPLACE INTO chapter_outline VALUES(?,?,?,?)",
                           (scope, chapter, meta["id"], serialize(project(data))))
                db.execute("DELETE FROM parts WHERE run=? AND chapter=?", (run, chapter))
            if db.execute("UPDATE runs SET progress=? WHERE id=?",
                          (serialize(progress), run)).rowcount != 1:
                raise StoryError("制本记录已变化，请刷新后重试。", 409)

    def parts(self, run, chapter):
        with self.open() as db:
            records = db.execute("SELECT part,data FROM parts WHERE run=? AND chapter=? ORDER BY part",
                                 (run, chapter)).fetchall()
        if any(i != row[0] for i, row in enumerate(records)):
            raise StoryError("分段记录不连续，请重新分析这一章。", 409)
        return [_read(row[1]) for row in records]

    def part(self, run, chapter, index):
        """Read a single committed checkpoint from the unfinished chapter."""
        with self.open() as db:
            record = db.execute("SELECT data FROM parts WHERE run=? AND chapter=? AND part=?",
                                (run, chapter, index)).fetchone()
        if not record:
            raise StoryError("已保存的分段发生变化，请刷新后重试。", 409)
        return _read(record[0])

    def latest_chapters(self, scope):
        if not self.path.exists():
            return {}
        with self.open() as db:
            rows = db.execute("""SELECT chapter,summary FROM proposals WHERE rowid IN
                (SELECT MAX(rowid) FROM proposals WHERE scope=? GROUP BY chapter)""", (scope,)).fetchall()
        return {chapter: _read(summary) for chapter, summary in rows}

    @contextmanager
    def outline_reader(self, scope):
        """One consistent read, including v1 books created before the index."""
        if not self.path.exists():
            yield {}, None
            return
        with self.open() as db:
            db.execute("BEGIN")
            indexed = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='chapter_outline'").fetchone()
            rows = db.execute("""SELECT chapter,summary FROM proposals WHERE rowid IN
                (SELECT MAX(rowid) FROM proposals WHERE scope=? GROUP BY chapter)""", (scope,))
            meta = {key: _read(summary) for key, summary in rows}

            def read(chapter, *, full=False):
                where = (scope, chapter, meta[chapter]["id"])
                if indexed and not full:
                    row = db.execute("""SELECT data FROM chapter_outline
                        WHERE scope=? AND chapter=? AND proposal=?""", where).fetchone()
                    if row:
                        return _read(row[0])
                row = db.execute("""SELECT data FROM proposals
                    WHERE scope=? AND chapter=? AND id=?""", where).fetchone()
                if not row:
                    raise StoryError("章节分析已变化，请重新检索。", 409)
                data = _read(row[0])
                return data if full else project(data)

            yield meta, read

    def versions(self, scope, chapter, limit=30):
        """Summaries only. The provider response never enters a chapter picker."""
        if not self.path.exists():
            return []
        with self.open() as db:
            rows = db.execute("""SELECT summary FROM proposals
                WHERE scope=? AND chapter=? ORDER BY rowid DESC LIMIT ?""",
                              (scope, chapter, limit)).fetchall()
        return [_read(row[0]) for row in rows]

    def proposal(self, scope, chapter, proposal_id=None):
        if not self.path.exists():
            return None
        with self.open() as db:
            row = db.execute("""SELECT summary, data FROM proposals
                WHERE scope=? AND chapter=? AND (? IS NULL OR id=?) ORDER BY rowid DESC LIMIT 1""",
                             (scope, chapter, proposal_id, proposal_id)).fetchone()
        return (_read(row[0]), _read(row[1])) if row else None

    def edition(self, scope, key):
        with self.open() as db:
            row = db.execute("SELECT data FROM editions WHERE scope=? AND id=?", (scope, key)).fetchone()
        if not row:
            raise StoryError("没有找到本次采用前的校对记录，未修改剧本。", 409)
        return _read(row[0])

    @contextmanager
    def review_reader(self, scope):
        """Read a group of proposals and drafts in a consistent SQLite snapshot."""
        with self.open() as db:
            db.execute("BEGIN")
            drafts = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='review_drafts'").fetchone()

            def lookup(chapter, proposal, *, draft_only=False):
                where = (scope, chapter, proposal)
                token, edits = None, []
                if drafts:
                    saved = db.execute("""SELECT token, data FROM review_drafts
                        WHERE scope=? AND chapter=? AND proposal=?""", where).fetchone()
                    token, edits = self._draft_record(saved)
                if draft_only:
                    return token, edits
                row = db.execute("""SELECT summary, data FROM proposals
                    WHERE scope=? AND chapter=? AND id=?""", where).fetchone()
                if not row:
                    raise StoryError("未找到对应的候选台本。", 409)
                return _read(row[0]), _read(row[1]), token, edits

            yield lookup

    def draft(self, scope, chapter, proposal):
        with self.review_reader(scope) as lookup:
            return lookup(chapter, proposal, draft_only=True)

    @staticmethod
    def _draft_record(row):
        if not row:
            return None, []
        data = _read(row[1])
        if (not isinstance(data.get("rows"), list) or any(not isinstance(r, dict)
                or type(r.get("n")) is not int or type(r.get("pick")) is not bool
                or not isinstance(r.get("edit", {}), dict) or not isinstance(r.get("stamp"), str)
                or not isinstance(r.get("edit", {}).get("role", ""), str) for r in data["rows"])):
            raise StoryError("核对草稿无法读取，未修改台本。", 409)
        return row[0], data["rows"]

    def save_draft(self, scope, chapter, proposal, expected, rows):
        """Compare and swap under a SQLite write transaction, even across windows."""
        token = uid()
        body = serialize({"rows": rows})
        with self.open() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(_DRAFTS)
            if expected is None:
                written = db.execute("""INSERT OR IGNORE INTO review_drafts
                    (scope, chapter, proposal, token, data) VALUES(?,?,?,?,?)""",
                    (scope, chapter, proposal, token, body))
            else:
                written = db.execute("""UPDATE review_drafts SET token=?, data=?
                    WHERE scope=? AND chapter=? AND proposal=? AND token=?""",
                    (token, body, scope, chapter, proposal, expected))
            if not written.rowcount:
                raise StoryError("另一窗口已修改核对草稿。请先导出核对记录，再载入最新草稿。", 409)
        # Keep a new token for an empty draft. An older editor cannot resurrect
        # discarded changes by posting a delayed save with an obsolete token.
        return token

    def save_edition(self, scope, data):
        key = uid()
        with self.open() as db:
            db.execute("INSERT INTO editions VALUES(?,?,?)", (key, scope, serialize(data)))
        return key
