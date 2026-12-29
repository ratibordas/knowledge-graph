"""Local versioned decisions shared by the CLI, hooks and test runner."""
from datetime import UTC, datetime
import hashlib
import json
import re
import secrets

from . import retrieval, symbols
from .cards import check_key, fields, missing, safe_text
from .projects import checked_file
from .runner import fingerprint
from .store import GraphError, Store, identities, identity, snapshot


def _now():
    return datetime.now(UTC).isoformat()


def _instant(value):
    try:
        instant = datetime.fromisoformat(value)
        if not instant.tzinfo:
            instant = instant.replace(tzinfo=UTC)
        return instant.astimezone(UTC).isoformat()
    except (TypeError, ValueError, OverflowError):
        raise GraphError("invalid ISO date") from None


def _digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def _consent(home, row, token):
    contents = [str(home), row["key"], row["revision"], row["body"],
                row["start"], row["end"], row["created"], token]
    return _digest(json.dumps(contents))


def _source_version(root, source):
    if source == "owner":
        return None
    path = checked_file(root, source.partition("#")[0])
    if path.stat().st_size > 1_048_576:
        raise GraphError("source too large")
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _card(row):
    return json.loads(row["body"]) | {
        "key": row["key"], "revision": row["revision"], "status": row["status"],
        "created": row["created"], "decided": row["decided"], "reason": row["reason"],
        "valid_from": row["start"], "valid_until": row["end"] if row["end"] != _FOREVER else None,
    }


_FOREVER = datetime.max.replace(tzinfo=UTC).isoformat()


class Graph(Store):
    def _head(self, key):
        return self.db.execute(
            "SELECT * FROM cards WHERE key=? ORDER BY revision DESC LIMIT 1", (key,)
        ).fetchone()

    def propose(self, data):
        if not isinstance(data, dict):
            raise GraphError("expected a proposal object")
        data = data.copy()
        key = data.pop("key", secrets.token_hex(8))
        check_key(key)
        expected = data.pop("expected_revision", None)
        if expected is not None and type(expected) is not int:
            raise GraphError("expected_revision must be an integer")
        body = {"source": "owner", "method": None, "test": None, "solution": None,
                "rejected": None, **fields(data)}
        start = _instant(body.get("valid_from", "0001-01-01"))
        end = _instant(body["valid_until"]) if body.get("valid_until") else _FOREVER
        if start >= end:
            raise GraphError("empty validity interval")
        version = _source_version(self.root, body["source"])
        if body.get("source_version", version) != version:
            raise GraphError("source changed, review again")
        body["source_version"] = version
        aliases = tuple(identities(key, body))
        with self.write():
            self.guard(*aliases)
            body["linked_revisions"] = retrieval.targets(
                self.db, key, body.get("links", []), max(start, _now()))
            row = self._head(key)
            if row and json.loads(row["body"]) == body:
                return _card(row)
            if (row and expected != row["revision"]) or (not row and expected not in (0, None)):
                raise GraphError("revision conflict, review the latest revision")
            if row and row["status"] == "proposed":
                self.db.execute("UPDATE cards SET token=NULL,status='superseded' WHERE id=?", (row["id"],))
            revision = row["revision"] + 1 if row else 1
            inserted = self.db.execute(
                """INSERT INTO cards(key,revision,status,body,created,start,end)
                    VALUES (?,?,'proposed',?,?,?,?)""",
                (key, revision, json.dumps(body, ensure_ascii=False), _now(), start, end),
            )
            self.db.executemany("INSERT INTO identities VALUES (?,?)",
                                ((inserted.lastrowid, digest) for digest in aliases))
            return _card(self._head(key))

    def review(self, key):
        token = secrets.token_urlsafe()
        with self.write():
            row = self._head(key)
            if not row or row["status"] != "proposed":
                raise GraphError("no pending proposal")
            self.db.execute("UPDATE cards SET token=? WHERE id=?", (_consent(self.home, row, token), row["id"]))
            previous = self.db.execute(
                "SELECT * FROM cards WHERE key=? AND status='verified' ORDER BY revision DESC LIMIT 1",
                (key,),
            ).fetchone()
            return {"token": token, "proposal": _card(row), "missing": missing(json.loads(row["body"])),
                    "previous": _card(previous) if previous else None}

    def _decide(self, key, token, status, reason=None):
        row = self._head(key)
        if not row or row["status"] != "proposed" or row["token"] != _consent(self.home, row, token):
            raise GraphError("review required")
        self.db.execute(
            "UPDATE cards SET token=NULL,status=?,decided=?,reason=? WHERE id=?",
            (status, _now(), reason, row["id"]),
        )
        return self._head(key)

    def reject(self, key, token, reason):
        if not safe_text(reason):
            raise GraphError("invalid reason")
        with self.write():
            return _card(self._decide(key, token, "rejected", reason))

    def approve(self, key, token):
        head = self._head(key)
        if not head or head["token"] != _consent(self.home, head, token):
            raise GraphError("review required")
        body = json.loads(head["body"])
        gaps = missing(body)
        if gaps:
            raise GraphError("incomplete proposal, check " + ", ".join(gaps))
        if not self._fresh(body):
            with self.write():
                self.db.execute("UPDATE cards SET token=NULL WHERE id=? AND token=?", (head["id"], head["token"]))
            raise GraphError("source changed, submit a new proposal")
        with self.write():
            row = self._decide(key, token, "verified")
            self.db.execute(
                """UPDATE cards SET end=? WHERE key=? AND status='verified'
                    AND revision<? AND end>?""",
                (row["start"], key, row["revision"], row["start"]),
            )
            body = json.loads(row["body"])
            targets = retrieval.targets(self.db, key, body.get("links", []), max(row["start"], _now()))
            if targets != body["linked_revisions"]:
                raise GraphError("linked revision changed")
            retrieval.index(self.db, row["id"], key, body)
            return _card(row)

    def _fresh(self, body):
        try:
            return _source_version(self.root, body["source"]) == body["source_version"]
        except (ValueError, OSError):
            return False

    @snapshot
    def history(self, key):
        cards = [_card(row) for row in self.db.execute(
            "SELECT * FROM cards WHERE key=? ORDER BY revision DESC", (key,)
        )]
        grouped = {}
        for row in self.db.execute("SELECT * FROM runs WHERE key=? ORDER BY timestamp DESC,run_id", (key,)):
            grouped.setdefault(row["revision"], []).append(json.loads(row["body"]))
        if grouped.get(None):
            cards.append({"key": key, "revision": None, "status": "observed"})
        current = fingerprint(self.root) if grouped else None
        instant = _now()
        for card in cards:
            card["runs"] = grouped.get(card["revision"], [])
            active = (card["status"] == "verified" and card["valid_from"] <= instant
                      and (card["valid_until"] or _FOREVER) > instant and self._fresh(card))
            for i, run in enumerate(card["runs"]):
                run["current"] = active and i == 0 and self._matches(run, current)
        return cards

    @snapshot
    def run_revision(self, key, test):
        check_key(key)
        self.guard(identity("key", key))
        instant = _now()
        rows = self.db.execute(
            """SELECT * FROM cards WHERE key=? AND
               (status='proposed' OR (status='verified' AND start<=? AND end>?))
               ORDER BY revision DESC""", (key, instant, instant))
        for row in rows:
            body = json.loads(row["body"])
            if body.get("test") == test and self._fresh(body):
                return row["revision"]
        return None

    def record_run(self, data):
        if set(data) != {"key", "revision", "test", "run_id", "outcome", "timestamp", "fingerprint",
                         "exit_code", "environment", "worktree"}:
            raise GraphError("invalid run fields")
        key, rev = data["key"], data["revision"]
        check_key(key)
        check_key(data["run_id"])
        if (data["worktree"] != str(self.root)
                or not all(safe_text(data[k]) for k in ("test", "environment"))
                or data["outcome"] not in ("passed", "failed", "unknown", "blocked", "skipped")
                or data["fingerprint"] is not None and not re.fullmatch("[a-f0-9]{64}", data["fingerprint"])
                or data["exit_code"] is not None and type(data["exit_code"]) is not int
                or data["outcome"] == "passed" and data["exit_code"] != 0):
            raise GraphError("invalid run evidence")
        run = data | {"timestamp": _instant(data["timestamp"]), "worktree": _digest(str(self.root))}
        body = json.dumps(run, sort_keys=True)
        with self.write():
            self.guard(identity("key", key))
            if rev is not None:
                row = self.db.execute(
                    "SELECT body FROM cards WHERE key=? AND revision=?", (key, rev)).fetchone()
                if not row or json.loads(row[0])["test"] != run["test"]:
                    raise GraphError("scenario mismatch")
            existing = self.db.execute("SELECT body FROM runs WHERE run_id=?", (run["run_id"],)).fetchone()
            if existing:
                if existing[0] != body:
                    raise GraphError("run ID conflict")
                return run
            self.db.execute("INSERT INTO runs VALUES (?,?,?,?,?)",
                            (run["run_id"], key, rev, run["timestamp"], body))
        return run

    def _matches(self, run, current):
        return bool(current and run["fingerprint"] == current and run["worktree"] == _digest(str(self.root)))

    def _attach_runs(self, cards):
        selected = {(card["key"], card["revision"]): card
                    for card in cards if card["status"] == "verified"}
        if not selected:
            return
        placeholders = ",".join("(?,?)" for _ in selected)
        rows = self.db.execute(f"""
            WITH selected(key,revision) AS (VALUES {placeholders})
            SELECT (SELECT body FROM runs WHERE runs.key=selected.key AND runs.revision=selected.revision
                    ORDER BY timestamp DESC,run_id LIMIT 1) FROM selected
        """, tuple(x for pair in selected for x in pair))
        runs = [json.loads(row[0]) for row in rows if row[0]]
        current = fingerprint(self.root) if runs else None
        for card in selected.values():
            card["latest_run"] = None
        for run in runs:
            if self._matches(run, current):
                selected[run["key"], run["revision"]]["latest_run"] = run | {"current": True}

    @snapshot
    def status(self):
        pending = [r[0] for r in self.db.execute(
            "SELECT key FROM cards WHERE status='proposed' ORDER BY key LIMIT 100")]
        counts = dict(self.db.execute("SELECT status,count(*) FROM cards GROUP BY status"))
        return {"schema": 1, "pending_keys": pending, "pending": counts.get("proposed", 0),
                "approved": counts.get("verified", 0),
                "runs": self.db.execute("SELECT count(*) FROM runs").fetchone()[0]}

    @snapshot
    def search(self, query, *, at=None, limit=5, expand=True):
        if type(limit) is not int or not 1 <= limit <= 5:
            raise GraphError("limit must be 1–5")
        instant = _instant(at) if at is not None else _now()
        candidates = retrieval.seeds(self.db, query, instant)
        result, warnings, visited = [], [], set()
        remaining = 36
        for depth in range(3):
            front = []
            conflicted = retrieval.conflicts(self.db, candidates, instant)
            for row, matched in candidates:
                visited.add(row["id"])
                card = _card(row)
                if row["id"] in conflicted or not self._fresh(card):
                    status = "conflicted" if row["id"] in conflicted else "stale"
                    warnings.append({"status": status, "key": row["key"], "revision": row["revision"],
                                     "matched_by": matched})
                    continue
                front.append(row["id"])
                result.append(card | {"matched_by": matched})
                if len(result) == limit:
                    break
            if not expand or not front or depth == 2 or len(result) == limit or not remaining:
                break
            neighbors = retrieval.neighbors(self.db, front, visited, instant, remaining)
            remaining -= len(neighbors)
            candidates = [(row, "linked") for row in neighbors]
        result.extend(warnings[:limit - len(result)])
        self._attach_runs(result)
        methods = {card["method"] for card in result if card.get("method")}
        observations = {method: symbols.observe(self.root, method) for method in methods}
        for card in result:
            if card.get("method"):
                card["symbol_observation"] = observations[card["method"]]
        return result
