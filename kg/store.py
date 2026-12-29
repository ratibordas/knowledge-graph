"""SQLite project storage. DDL runs only on a fresh database."""
from contextlib import closing, contextmanager
from functools import cache, wraps
import hashlib
import json
import secrets
import os
import sqlite3


class GraphError(ValueError):
    pass


SCHEMA = """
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


def identity(kind, value):
    value = " ".join(value.casefold().split())
    return hashlib.sha256(f"{kind}:{value}".encode()).hexdigest()


def identities(key, body):
    # A repeated document section or a renamed copy of the same decision is
    # the same topic. Shared methods/tests alone never imply this.
    yield identity("key", key)
    yield identity("decision", body["title"] + "\n" + body["rule"])
    if body["source"] != "owner":
        yield identity("source", body["source"])


def _checksum(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def _manifest(db):
    return [tuple(row) for row in db.execute(
        "SELECT name,sql FROM sqlite_schema WHERE sql IS NOT NULL ORDER BY name")]


@cache
def _reference():
    with closing(sqlite3.connect(":memory:")) as db:
        db.executescript(SCHEMA)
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
    def __init__(self, home, root):
        from .projects import private_dir
        self.home = home.resolve()
        self.root = root.resolve(strict=True)
        if self.home.is_relative_to(self.root) or home.is_symlink():
            raise GraphError("storage must be outside the project")
        private_dir(self.home)
        path = self.home / "graph.sqlite"
        ledger = self.home / "exclusions.sqlite"
        os.close(os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600))
        self.db = sqlite3.connect(path.as_uri(), timeout=.02, isolation_level=None, uri=True)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.execute("PRAGMA trusted_schema=OFF")
        try:
            if not self.db.execute("PRAGMA user_version").fetchone()[0]:
                self._initialize(ledger)
            else:
                if ledger.is_symlink() or not ledger.is_file():
                    raise GraphError("independent exclusion registry missing")
                self.db.execute("ATTACH ? AS ledger", (ledger.as_uri() + "?mode=rw",))
            if self.db.execute("PRAGMA user_version").fetchone()[0] != 1 or _manifest(self.db) != _reference():
                raise GraphError("incompatible or damaged schema")
            if self._behind():
                with self.write():
                    pass
        except BaseException:
            self.close()
            raise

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
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if self._behind():
                self._purge()
            yield

    def close(self):
        self.db.close()

    def guard(self, *digests):
        marks = ",".join("?" * len(digests))
        if self.db.execute(f"SELECT 1 FROM ledger.blocked WHERE digest IN ({marks})", digests).fetchone():
            raise GraphError("forgotten topic")

    def forget(self, key):
        # Commit the text-free prohibition separately. On a crash, every reader
        # and writer notices the watermark and completes the purge before use.
        with self.write():
            self.db.execute("INSERT OR IGNORE INTO ledger.blocked VALUES (?)", (identity("key", key),))
            self.db.execute("""
                INSERT OR IGNORE INTO ledger.blocked
                SELECT digest FROM identities JOIN cards ON card=cards.id WHERE key=?
            """, (key,))
        with self.write():
            pass
        return {"key": key, "forgotten": True,
                "warning": "External sources and previously created copies may still contain this topic."}

    def _purge(self):
        keys = {row[0] for row in self.db.execute("""
            SELECT DISTINCT key FROM cards WHERE id IN (
                SELECT card FROM identities WHERE digest IN (SELECT digest FROM ledger.blocked))
        """)}
        # Runs can precede their first proposal, so also check unbound keys.
        for row in self.db.execute("SELECT DISTINCT key FROM runs WHERE revision IS NULL"):
            if self.db.execute("SELECT 1 FROM ledger.blocked WHERE digest=?", (identity("key", row[0]),)).fetchone():
                keys.add(row[0])
        for key in keys:
            self.db.execute("DELETE FROM runs WHERE key=?", (key,))
            self.db.execute("DELETE FROM lookup WHERE rowid IN (SELECT id FROM cards WHERE key=?)", (key,))
            self.db.execute("DELETE FROM cards WHERE key=?", (key,))
        if keys:
            for row in self.db.execute("SELECT id,body FROM cards WHERE json_array_length(body,'$.links')>0"):
                body = json.loads(row["body"])
                if keys.intersection(body["links"]):
                    body["links"] = [k for k in body["links"] if k not in keys]
                    for key in keys:
                        body["linked_revisions"].pop(key, None)
                    self.db.execute("UPDATE cards SET body=?,token=NULL WHERE id=?", (json.dumps(body), row["id"]))
        self.db.execute("UPDATE metadata SET applied=(SELECT count(*) FROM ledger.blocked)")

    def backup(self, path):
        if path.resolve().is_relative_to(self.root):
            raise GraphError("backup must be outside the project")
        os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        try:
            with closing(sqlite3.connect(path, timeout=.05)) as copy:
                self.db.backup(copy)
                copy.execute("PRAGMA journal_mode=DELETE")
                copy.execute("UPDATE cards SET token=NULL WHERE token IS NOT NULL")
                copy.commit()
                if (copy.execute("PRAGMA integrity_check").fetchone()[0] != "ok"
                        or copy.execute("PRAGMA foreign_key_check").fetchone() or _manifest(copy) != _reference()):
                    raise GraphError("invalid backup")
            digest = _checksum(path)
            with self.write():
                self.db.execute("INSERT OR IGNORE INTO ledger.backups VALUES (?)", (digest,))
        except BaseException:
            path.unlink(missing_ok=True)
            raise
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
                for table in ("cards", "identities", "entities", "links", "runs"):
                    self.db.execute(f"INSERT INTO main.{table} SELECT * FROM archive.{table}")
                self.db.execute("INSERT INTO lookup(rowid,words) SELECT rowid,words FROM archive.lookup")
                self._purge()
                if self.db.execute("PRAGMA foreign_key_check").fetchone():
                    raise GraphError("invalid restored references")
        finally:
            self.db.execute("DETACH archive")
        return {"restored": True}
