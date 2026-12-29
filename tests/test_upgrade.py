"""Maintenance-window checks against the shipped v1 SQLite contract."""
from contextlib import closing
import json
import sqlite3

import pytest

from kg import store
from kg.core import Graph, GraphError
from test_core import RULE


def legacy(home):
    home.mkdir(mode=0o700)
    with closing(sqlite3.connect(home / "graph.sqlite")) as db, db:
        db.executescript(store.SCHEMA_V1)
        db.execute("INSERT INTO metadata VALUES('legacy',0)")
        db.execute("ATTACH ? AS ledger", (str(home / "exclusions.sqlite"),))
        db.executescript("""
            CREATE TABLE ledger.project(id TEXT PRIMARY KEY NOT NULL);
            INSERT INTO ledger.project VALUES('legacy');
            CREATE TABLE ledger.blocked(digest TEXT PRIMARY KEY NOT NULL);
            CREATE TABLE ledger.backups(digest TEXT PRIMARY KEY NOT NULL);
        """)
        for n, key in enumerate(["base", "child"], 1):
            body = RULE | {"source": "owner", "source_version": None, "links": ["base"] if n == 2 else [],
                           "linked_revisions": {"base": 1} if n == 2 else {}}
            del body["key"]
            db.execute("INSERT INTO cards VALUES(?,?,1,?,'verified','2026','2026','9999',NULL,'2026',NULL)",
                       (n, key, json.dumps(body)))
            db.execute("INSERT INTO lookup(rowid,words) VALUES (?,?)", (n, key + " refund"))
            db.execute("INSERT INTO identities VALUES(?,?)", (n, store.identity("key", key)))
        db.execute("INSERT INTO links VALUES(2,1)")


def test_populated_upgrade_is_explicit_repeatable_and_validated(tmp_path):
    home = tmp_path / "home"
    root = tmp_path / "project"
    root.mkdir()
    legacy(home)
    with pytest.raises(GraphError, match="upgrade"):
        Graph(home, root)
    for upgrade in (True, True, False):
        with closing(Graph(home, root, upgrade=upgrade)) as graph:
            assert graph.status()["schema"] == 2
            assert [r["key"] for r in graph.search("base")] == ["base", "child"]
            assert len(graph.search("refund")) == 2
    with closing(sqlite3.connect(home / "graph.sqlite")) as db:
        db.execute("DROP INDEX by_identity")
    with pytest.raises(GraphError, match="schema"):
        Graph(home, root, upgrade=True)


def test_restore_verified_v1_backup_respects_later_forgetting_and_preserves_v1_proof_as_history(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    home = tmp_path / "home"
    legacy(home)
    with closing(sqlite3.connect(home / "graph.sqlite")) as old, old:
        old.execute("INSERT INTO runs VALUES('v1','base',1,'2026',?)",
                    (json.dumps({"outcome": "passed", "run_id": "v1"}),))
    with closing(Graph(home, root, upgrade=True)) as graph:
        archive, = home.glob("pre-v2-*.sqlite")
        assert graph.search("base")[0]["latest_run"] is None
        assert not graph.history("base")[0]["runs"][0]["current"]
        graph.restore(archive)
        assert [c["key"] for c in graph.search("base")] == ["base", "child"]
        graph.forget("base")
        graph.restore(archive)
        assert graph.history("base") == []
        assert graph.status()["runs"] == 0


def test_failed_migration_rolls_back_ddl_and_can_be_resumed(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    home = tmp_path / "home"
    legacy(home)
    with closing(sqlite3.connect(home / "graph.sqlite")) as old, old:
        original = old.execute("SELECT body FROM cards WHERE key='base'").fetchone()[0]
        old.execute("UPDATE cards SET body='broken' WHERE key='base'")
    with pytest.raises((ValueError, sqlite3.DatabaseError)):
        Graph(home, root, upgrade=True)
    with closing(sqlite3.connect(home / "graph.sqlite")) as old, old:
        assert old.execute("PRAGMA user_version").fetchone()[0] == 1
        old.execute("UPDATE cards SET body=? WHERE key='base'", (original,))
    with closing(Graph(home, root, upgrade=True)) as graph:
        assert graph.status()["approved"] == 2


def test_upgrade_and_fresh_schema_reject_duplicate_revision_and_dangling_link(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    upgraded, fresh = tmp_path / "old", tmp_path / "fresh"
    legacy(upgraded)
    schemas = []
    for home in (upgraded, fresh):
        with closing(Graph(home, root, upgrade=True)) as graph:
            schemas.append([tuple(row) for row in graph.db.execute(
                "SELECT name,sql FROM sqlite_schema ORDER BY name")])
            graph.propose(RULE)
            with pytest.raises(sqlite3.IntegrityError):
                graph.db.execute("""INSERT INTO cards(key,revision,body,status,created,start,end)
                    SELECT key,revision,body,status,created,start,end FROM cards LIMIT 1""")
            with pytest.raises(sqlite3.IntegrityError):
                graph.db.execute("INSERT INTO links VALUES(1,999999)")
    assert schemas[0] == schemas[1]
