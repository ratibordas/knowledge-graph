"""SQLite project storage. DDL runs only on initialization or an explicit offline upgrade."""
from contextlib import closing, contextmanager
from functools import cache, wraps
import hashlib
import json
import secrets
import os
import sqlite3
import shutil


class GraphError(ValueError):
    pass


SCHEMA_V1 = """
CREATE TABLE metadata (project TEXT PRIMARY KEY NOT NULL, applied INTEGER NOT NULL);
CREATE TABLE cards (
    id INTEGER PRIMARY KEY, key TEXT NOT NULL, revision INTEGER NOT NULL,
    body TEXT NOT NULL, status TEXT NOT NULL, created TEXT NOT NULL,
    start TEXT NOT NULL, end TEXT NOT NULL,
    token TEXT, decided TEXT, reason TEXT,
    UNIQUE(key, revision)
);
CREATE INDEX statuses ON cards(status,key);
CREATE TABLE identities (
    card INTEGER NOT NULL REFERENCES cards ON DELETE CASCADE,
    digest TEXT NOT NULL, PRIMARY KEY(card,digest)
);
CREATE INDEX by_identity ON identities(digest,card);
CREATE TABLE entities (
    card INTEGER NOT NULL REFERENCES cards ON DELETE CASCADE, kind TEXT NOT NULL,
    value TEXT NOT NULL, PRIMARY KEY(card,kind)
);
CREATE INDEX by_value ON entities(value,kind,card);
CREATE TABLE links (
    src INTEGER NOT NULL REFERENCES cards ON DELETE CASCADE,
    dst INTEGER NOT NULL REFERENCES cards ON DELETE CASCADE,
    PRIMARY KEY (src,dst)
);
CREATE INDEX reverse_links ON links(dst,src);
CREATE TABLE runs (
    run_id TEXT PRIMARY KEY NOT NULL, key TEXT NOT NULL, revision INTEGER,
    timestamp TEXT NOT NULL, body TEXT NOT NULL,
    FOREIGN KEY (key, revision) REFERENCES cards(key, revision) ON DELETE CASCADE
);
CREATE INDEX evidence ON runs(key,revision,timestamp DESC,run_id);
CREATE VIRTUAL TABLE lookup USING fts5(words);
PRAGMA user_version = 1;
"""


V2 = """
ALTER TABLE runs ADD COLUMN historical INTEGER NOT NULL DEFAULT 1 CHECK(historical IN (0,1));
CREATE INDEX by_worktree ON runs(key,revision,json_extract(body,'$.worktree'),timestamp DESC,run_id)
    WHERE historical=0;
PRAGMA user_version=2;
"""
SCHEMA = SCHEMA_V1 + V2


def identity(kind, value):
    value = " ".join(value.casefold().split())
    return hashlib.sha256(f"{kind}:{value}".encode()).hexdigest()


def decision_identity(body):
    parts = [" ".join(body.get(field, "").casefold().split()) for field in ("scope", "title", "rule")]
    return identity("scoped-decision", json.dumps(parts))


def identities(key, body):
    # A repeated document section or a renamed copy of the same decision is
    # the same topic. Shared methods/tests alone never imply this.
    yield identity("key", key)
    yield decision_identity(body)
    if body["source"] != "owner":
        yield identity("source", body["source"])


def _checksum(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def _manifest(db):
    return [tuple(row) for row in db.execute(
        "SELECT name,sql FROM sqlite_schema WHERE sql IS NOT NULL ORDER BY name")]


@cache
def _reference(version=2):
    with closing(sqlite3.connect(":memory:")) as db:
        db.executescript(SCHEMA if version == 2 else SCHEMA_V1)
        return _manifest(db)


def snapshot(method):
    """One consistent SQLite view, including any independently durable exclusions."""
    @wraps(method)
    def read(self, *args, **kwargs):
        with self.db:
            self.db.execute("BEGIN")
            if self._behind():
                self.db.rollback()
                with self.write():
                    pass
                return read(self, *args, **kwargs)
            return method(self, *args, **kwargs)
    return read


class Store:
    def __init__(self, home, root, *, project=None, upgrade=False, read_only=False):
        self.project = project
        self.read_only = read_only
        from .projects import private_dir
        self.home = home.resolve()
        self.root = root.resolve(strict=True)
        if self.home.is_relative_to(self.root) or home.is_symlink():
            raise GraphError("storage must be outside the project")
        private_dir(self.home)
        path = self.home / "graph.sqlite"
        ledger = self.home / "exclusions.sqlite"
        if read_only:
            if path.is_symlink() or not path.is_file() or upgrade:
                raise GraphError("unavailable repository graph")
        else:
            os.close(os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600))
        mode = "?mode=ro" if read_only else "?mode=rw"
        self.db = sqlite3.connect(path.as_uri() + mode, timeout=.02, isolation_level=None, uri=True)
        self.db.row_factory = sqlite3.Row
        self.db.create_function("key_digest", 1, lambda key: identity("key", key), deterministic=True)
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.execute("PRAGMA trusted_schema=OFF")
        try:
            if not self.db.execute("PRAGMA user_version").fetchone()[0]:
                if read_only:
                    raise GraphError("uninitialized repository graph")
                self._initialize(ledger)
            else:
                if ledger.is_symlink() or not ledger.is_file():
                    raise GraphError("independent exclusion registry missing")
                self.db.execute("ATTACH ? AS ledger", (ledger.as_uri() + mode,))
            if self.db.execute("PRAGMA user_version").fetchone()[0] == 1:
                if not upgrade:
                    raise GraphError("run kg upgrade before using this project")
                self._upgrade(path)
            if self.db.execute("PRAGMA user_version").fetchone()[0] != 2 or _manifest(self.db) != _reference():
                raise GraphError("incompatible or damaged schema")
            if self._behind():
                if read_only:
                    raise GraphError("repository requires local recovery")
                with self.write():
                    pass
        except BaseException:
            self.close()
            raise

    def _upgrade(self, path):
        # Explicit local maintenance only. Freeze writers before taking a copy
        # through a separate reader. Both DDL and repairs roll back on failure.
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if self.db.execute("PRAGMA user_version").fetchone()[0] == 2:
                return
            self._behind()
            if _manifest(self.db) != _reference(1):
                raise GraphError("damaged v1 schema")
            size = self.db.execute("PRAGMA page_count").fetchone()[0] * self.db.execute(
                "PRAGMA page_size").fetchone()[0]
            if shutil.disk_usage(self.home).free < 3 * size:
                raise GraphError("insufficient space for offline upgrade")
            archive = self.home / f"pre-v2-{secrets.token_hex(8)}.sqlite"
            with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=.02)) as reader:
                self._copy(reader, archive, 1)
            self.db.execute("INSERT OR IGNORE INTO ledger.backups VALUES (?)", (_checksum(archive),))
            for stmt in V2.split(";"):
                self.db.execute(stmt)
            self._repair_legacy()
            if (_manifest(self.db) != _reference() or self.db.execute("PRAGMA foreign_key_check").fetchone()
                    or self.db.execute("PRAGMA integrity_check").fetchone()[0] != "ok"):
                raise GraphError("invalid upgraded schema")

    def _repair_legacy(self):
        self._purge()
        # Raw Markdown could be stored as the rule in v1. Keep such cards
        # local until the owner supplies and approves a new summary.
        self.db.execute("UPDATE cards SET token=NULL")
        self.db.execute("""UPDATE cards SET body=json_set(body,'$.legacy_excerpt',1)
                           WHERE key GLOB 'note-*' AND json_extract(body,'$.source')!='owner'""")
        self.db.execute("DELETE FROM identities")
        self.db.executemany("INSERT INTO identities VALUES(?,?)", (
            (row["id"], digest) for row in self.db.execute("SELECT id,key,body FROM cards")
            for digest in identities(row["key"], json.loads(row["body"]))))
        self._purge()

    def _initialize(self, ledger):
        os.close(os.open(ledger, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600))
        if sqlite3.sqlite_version_info >= (3, 51, 3):
            self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("ATTACH ? AS ledger", (ledger.as_uri() + "?mode=rw",))
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if self.db.execute("PRAGMA user_version").fetchone()[0]:
                return
            if _manifest(self.db) or self.db.execute("SELECT 1 FROM ledger.sqlite_schema").fetchone():
                raise GraphError("refusing to overwrite existing storage")
            for stmt in SCHEMA.split(";"):
                self.db.execute(stmt)
            project = secrets.token_hex(16)
            self.db.execute("INSERT INTO metadata VALUES (?,0)", (project,))
            self.db.execute("CREATE TABLE ledger.project (id TEXT PRIMARY KEY NOT NULL)")
            self.db.execute("INSERT INTO ledger.project VALUES (?)", (project,))
            self.db.execute("CREATE TABLE ledger.blocked (digest TEXT PRIMARY KEY NOT NULL)")
            self.db.execute("CREATE TABLE ledger.backups (digest TEXT PRIMARY KEY NOT NULL)")

    def _behind(self):
        row = self.db.execute("""
            SELECT applied,(SELECT count(*) FROM ledger.blocked)
            FROM metadata JOIN ledger.project ON metadata.project=ledger.project.id
        """).fetchone()
        if not row or row[0] > row[1]:
            raise GraphError("exclusion registry mismatch")
        return row[0] != row[1]

    @contextmanager
    def write(self):
        if self.read_only:
            raise GraphError("repository is read-only, run the command in its own directory")
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if self._behind():
                self._purge()
            yield

    def close(self):
        self.db.close()

    def guard(self, *digests):
        digests = (*digests, *("derived:" + d for d in digests))
        marks = ",".join("?" * len(digests))
        if self.db.execute(f"SELECT 1 FROM ledger.blocked WHERE digest IN ({marks})", digests).fetchone():
            raise GraphError("forgotten topic")

    def forget(self, key):
        # Commit the text-free prohibition separately. On a crash, every reader
        # and writer notices the watermark and completes the purge before use.
        with self.write():
            self.db.execute("INSERT OR IGNORE INTO ledger.blocked VALUES (?)", (identity("key", key),))
            self._extend_exclusions()
        with self.write():
            pass
        return {"key": key, "forgotten": True,
                "warning": "External sources and previously created copies may still contain this topic."}

    def _extend_exclusions(self):
        # Aliases share the whole topic. Dependents only lose the revisions
        # that actually used an excluded premise, including unpublished drafts.
        self.db.execute("""
            WITH RECURSIVE aliases(id,digest) AS (
                SELECT NULL,digest FROM ledger.blocked WHERE length(digest)=64
                UNION SELECT i.card,NULL FROM aliases a JOIN identities i ON i.digest=a.digest
                UNION SELECT NULL,i.digest FROM aliases a JOIN identities i ON i.card=a.id
            )
            INSERT OR IGNORE INTO ledger.blocked
            SELECT digest FROM aliases WHERE digest IS NOT NULL
        """)
        self.db.execute("""
            WITH RECURSIVE drafts(src,dst) AS MATERIALIZED (
                SELECT c.id,t.id FROM cards c JOIN json_each(c.body,'$.linked_revisions') ref
                JOIN cards t ON t.key=ref.key AND t.revision=ref.value
                WHERE c.status!='verified'
            ), affected(id,digest) AS (
                SELECT NULL,digest FROM ledger.blocked WHERE length(digest)=64
                UNION SELECT NULL,substr(digest,9) FROM ledger.blocked WHERE digest GLOB 'derived:*'
                UNION SELECT id,NULL FROM cards WHERE 'revision:'||key_digest(key)||':'||revision
                    IN (SELECT digest FROM ledger.blocked)
                UNION SELECT i.card,NULL FROM affected a JOIN identities i ON i.digest=a.digest
                UNION SELECT NULL,i.digest FROM affected a JOIN identities i ON i.card=a.id
                    JOIN cards c ON c.id=a.id WHERE i.digest!=key_digest(c.key)
                    -- A link-only edit does not make the independent original a derivative.
                    AND NOT EXISTS (
                        SELECT 1 FROM cards original JOIN identities prior ON prior.card=original.id
                        WHERE original.key=c.key AND original.id!=c.id AND prior.digest=i.digest
                        AND json_extract(original.body,'$.linked_revisions')='{}')
                UNION SELECT src,NULL FROM affected a JOIN links ON links.dst=a.id
                UNION SELECT src,NULL FROM affected a JOIN drafts ON drafts.dst=a.id
            )
            INSERT OR IGNORE INTO ledger.blocked
            SELECT 'revision:'||key_digest(c.key)||':'||c.revision FROM affected a JOIN cards c ON c.id=a.id
            UNION ALL
            SELECT 'derived:'||digest FROM affected WHERE digest IS NOT NULL
                AND digest NOT IN (SELECT digest FROM ledger.blocked)
        """)

    def next_revision(self, key, last):
        # A removed revision must never acquire a different meaning after restore.
        prefix = "revision:" + identity("key", key) + ":"
        highest = self.db.execute("""
            SELECT max(CAST(substr(digest,?) AS INTEGER)) FROM ledger.blocked WHERE digest GLOB ?
        """, (len(prefix) + 1, prefix + "*")).fetchone()[0]
        return max(last, highest or 0) + 1

    def _purge(self):
        self._extend_exclusions()
        self.db.execute("""
            DELETE FROM runs WHERE revision IS NULL AND
            key_digest(key) IN (SELECT digest FROM ledger.blocked)
        """)
        # Bound runs and incoming/outgoing edges cascade at revision granularity.
        self.db.execute("""DELETE FROM lookup WHERE rowid IN (
            SELECT id FROM cards WHERE 'revision:'||key_digest(key)||':'||revision
            IN (SELECT digest FROM ledger.blocked))""")
        self.db.execute("""DELETE FROM cards WHERE 'revision:'||key_digest(key)||':'||revision
                          IN (SELECT digest FROM ledger.blocked)""")

        self.db.execute("UPDATE metadata SET applied=(SELECT count(*) FROM ledger.blocked)")

    def _copy(self, source, path, version):
        if path.resolve().is_relative_to(self.root):
            raise GraphError("backup must be outside the project")
        os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        try:
            with closing(sqlite3.connect(path, timeout=.05)) as copy:
                source.backup(copy)
                copy.execute("PRAGMA journal_mode=DELETE")
                copy.execute("UPDATE cards SET token=NULL WHERE token IS NOT NULL")
                copy.commit()
                if (copy.execute("PRAGMA integrity_check").fetchone()[0] != "ok"
                        or copy.execute("PRAGMA foreign_key_check").fetchone() or _manifest(copy) != _reference(version)):
                    raise GraphError("invalid backup")
        except BaseException:
            path.unlink(missing_ok=True)
            raise

    def backup(self, path):
        self._copy(self.db, path, 2)
        digest = _checksum(path)
        with self.write():
            self.db.execute("INSERT OR IGNORE INTO ledger.backups VALUES (?)", (digest,))
        return {"backup": str(path)}

    def restore(self, path):
        if path.is_symlink() or not path.is_file() or path.resolve().is_relative_to(self.root):
            raise GraphError("invalid backup path")
        digest = _checksum(path)
        if not self.db.execute("SELECT 1 FROM ledger.backups WHERE digest=?", (digest,)).fetchone():
            raise GraphError("unknown, foreign or modified backup")
        self.db.execute("ATTACH ? AS archive", (path.resolve().as_uri() + "?mode=ro&immutable=1",))
        try:
            with self.write():
                self.db.execute("DELETE FROM runs")
                self.db.execute("DELETE FROM cards")
                self.db.execute("DELETE FROM lookup")
                for table in ("cards", "identities", "entities", "links"):
                    self.db.execute(f"INSERT INTO main.{table} SELECT * FROM archive.{table}")
                self.db.execute("INSERT INTO lookup(rowid,words) SELECT rowid,words FROM archive.lookup")
                if self.db.execute("PRAGMA archive.user_version").fetchone()[0] == 1:
                    self.db.execute("""INSERT INTO runs(run_id,key,revision,timestamp,body)
                                       SELECT * FROM archive.runs""")
                    self._repair_legacy()
                else:
                    self.db.execute("INSERT INTO runs SELECT * FROM archive.runs")
                    self._purge()
                if self.db.execute("PRAGMA foreign_key_check").fetchone():
                    raise GraphError("invalid restored references")
        finally:
            self.db.execute("DETACH archive")
        return {"restored": True}
