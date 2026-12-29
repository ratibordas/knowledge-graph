"""Local versioned decisions shared by the CLI, hooks and test runner."""
from datetime import UTC, datetime
import hashlib
import json
import secrets

from . import owner, projects, retrieval, runner, symbols
from .cards import check_key, fields, missing, safe_text
from .projects import checked_file
from .runner import fingerprint
from .store import GraphError, Store, decision_identity, identities, identity, snapshot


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
        keyless = "key" not in data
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
            # Legacy ledgers contain unscoped prohibitions that cannot be narrowed.
            self.guard(*aliases, identity("decision", body["title"] + "\n" + body["rule"]))
            body["linked_revisions"] = retrieval.targets(
                self.db, key, body.get("links", []), max(start, _now()))
            row = self._head(key)
            if keyless:
                matches = self.db.execute("""
                    SELECT c.* FROM identities i JOIN cards c ON c.id=i.card
                    WHERE i.digest=? ORDER BY c.created DESC,c.id DESC""", (decision_identity(body),))
                row = next((r for r in matches if json.loads(r["body"]) == body), None)
            if row and json.loads(row["body"]) == body:
                if row["status"] in ("rejected", "superseded"):
                    raise GraphError("proposal already rejected or superseded")
                return _card(row) | {"reason": None, "missing": missing(body)}
            if (row and expected != row["revision"]) or (not row and expected not in (0, None)):
                raise GraphError("revision conflict, review the latest revision")
            if row and row["status"] == "proposed":
                self.db.execute("UPDATE cards SET token=NULL,status='superseded' WHERE id=?", (row["id"],))
            revision = self.next_revision(key, row["revision"] if row else 0)
            # Show the owner the actual interval before approving a correction.
            next_start = self.db.execute("""SELECT min(start) FROM cards WHERE key=?
                AND status='verified' AND start>? AND end>start""", (key, start)).fetchone()[0]
            if next_start:
                end = min(end, next_start)
            inserted = self.db.execute(
                """INSERT INTO cards(key,revision,status,body,created,start,end)
                    VALUES (?,?,'proposed',?,?,?,?)""",
                (key, revision, json.dumps(body, ensure_ascii=False), _now(), start, end),
            )
            if "run_id" in body:
                bound = self.db.execute("""
                    UPDATE runs SET revision=?, historical=1
                    WHERE run_id=? AND key=? AND revision IS NULL AND historical=0
                    AND json_extract(body,'$.test')=? AND json_extract(body,'$.worktree')=?
                    AND json_extract(body,'$.fingerprint') IS NOT NULL
                """, (revision, body["run_id"], key, body["test"], _digest(str(self.root))))
                if not bound.rowcount:
                    raise GraphError("no compatible unbound observation")
            self.db.executemany("INSERT INTO identities VALUES (?,?)",
                                ((inserted.lastrowid, digest) for digest in aliases))
            return _card(self._head(key)) | {"missing": missing(body)}

    def review(self, key):
        token = secrets.token_urlsafe()
        with self.write():
            row = self._head(key)
            if not row or row["status"] != "proposed":
                raise GraphError("no pending proposal")
            self.db.execute("UPDATE cards SET token=? WHERE id=?", (_consent(self.home, row, token), row["id"]))
            return {"token": token, **self._preview(row)}

    def _preview(self, row):
        previous = self.db.execute(
            """SELECT * FROM cards WHERE key=? AND status='verified' AND start<=? AND end>?
               ORDER BY revision DESC LIMIT 1""",
            (row["key"], row["start"], row["start"]),
        ).fetchone()
        return {"proposal": _card(row), "missing": missing(json.loads(row["body"])),
                "previous": _card(previous) if previous else None}

    def _check_project(self):
        if self.project is not None and projects.resolve() != self.project:
            raise GraphError("project changed")

    def _confirm(self, key, token, action, **changes):
        head = self._head(key)
        if not head or head["token"] != _consent(self.home, head, token):
            raise GraphError("review required")
        owner.confirm(f"KG {action} {key} in {self.root}", self._preview(head) | changes)
        self._check_project()
        return head

    def _decide(self, key, token, status, reason=None):
        row = self._head(key)
        if not row or row["status"] != "proposed" or row["token"] != _consent(self.home, row, token):
            raise GraphError("review required")
        self.db.execute(
            "UPDATE cards SET token=NULL,status=?,decided=?,reason=? WHERE id=?",
            (status, _now(), reason, row["id"]),
        )
        return self._head(key)

    def revoke(self, key, reason):
        check_key(key)
        if not safe_text(reason):
            raise GraphError("invalid reason")
        instant = _now()
        row = self.db.execute("""SELECT * FROM cards WHERE key=? AND status='verified'
                                 AND start<=? AND end>?""", (key, instant, instant)).fetchone()
        if not row:
            raise GraphError("no active rule")
        owner.confirm(f"KG revoke {key} in {self.root}", {"current": _card(row), "reason": reason})
        self._check_project()
        with self.write():
            now = _now()
            current = self.db.execute("SELECT * FROM cards WHERE id=?", (row["id"],)).fetchone()
            if current != row or not row["start"] <= now < row["end"]:
                raise GraphError("active rule changed")
            self.db.execute("UPDATE cards SET end=?,reason=? WHERE id=?", (now, reason, row["id"]))
            self.db.execute("UPDATE cards SET token=NULL WHERE key=? AND status='proposed'", (key,))
            return {"key": key, "revision": row["revision"], "valid_until": now}

    def reject(self, key, token, reason):
        if not safe_text(reason):
            raise GraphError("invalid reason")
        self._confirm(key, token, "reject", reason=reason)
        with self.write():
            return _card(self._decide(key, token, "rejected", reason))

    def approve(self, key, token):
        head = self._confirm(key, token, "approve")
        body = json.loads(head["body"])
        gaps = missing(body)
        if gaps:
            raise GraphError("incomplete proposal, check " + ", ".join(gaps))
        if not self._fresh(body) or not self._sources_fresh(body["linked_revisions"]):
            with self.write():
                self.db.execute("UPDATE cards SET token=NULL WHERE id=? AND token=?", (head["id"], head["token"]))
            raise GraphError("source changed, submit a new proposal")
        with self.write():
            row = self._decide(key, token, "verified")
            self.db.execute(
                """UPDATE cards SET end=? WHERE key=? AND status='verified'
                    AND revision<? AND start<=? AND end>?""",
                (row["start"], key, row["revision"], row["start"], row["start"]),
            )
            body = json.loads(row["body"])
            targets = retrieval.targets(self.db, key, body.get("links", []), max(row["start"], _now()))
            if targets != body["linked_revisions"]:
                raise GraphError("linked revision changed")
            retrieval.index(self.db, row["id"], key, body)
            return _card(row)

    def _sources_fresh(self, revisions):
        if not revisions:
            return True
        rows = self.db.execute("""
            SELECT c.body FROM json_each(?) r JOIN cards c ON c.key=r.key AND c.revision=r.value
        """, (json.dumps(revisions),)).fetchall()
        return len(rows) == len(revisions) and all(self._fresh(json.loads(row[0])) for row in rows)

    def _fresh(self, body):
        if body.get("legacy_excerpt"):
            return False
        try:
            return _source_version(self.root, body["source"]) == body["source_version"]
        except (ValueError, OSError):
            return False

    @snapshot
    def history(self, key, *, latest_only=False):
        if latest_only:
            row = self._head(key)
            return [{"revision": row["revision"]}] if row else []
        rows = self.db.execute(
            "SELECT * FROM cards WHERE key=? ORDER BY revision DESC", (key,)
        ).fetchall()
        cards = [_card(row) for row in rows]
        grouped = {}
        for row in self.db.execute("SELECT * FROM runs WHERE key=? ORDER BY timestamp DESC,run_id", (key,)):
            run = json.loads(row["body"]) | {"historical": bool(row["historical"])}
            grouped.setdefault(row["revision"], []).append(run)
        if grouped.get(None):
            cards.append({"key": key, "revision": None, "status": "observed"})
        instant = _now()
        candidates = [(r, "") for r in rows if r["status"] == "verified"
                      and r["start"] <= instant < r["end"] and r["revision"] in grouped]
        stale = retrieval.stale_dependencies(self.db, candidates, instant, self._fresh)
        active = {r["revision"] for r, _ in candidates if r["id"] not in stale}
        self._attach_runs([c for c in cards if c["revision"] in active and self._fresh(c)])
        for card in cards:
            card["runs"] = grouped.get(card["revision"], [])
            latest = card.pop("latest_run", None)
            for run in card["runs"]:
                run["current"] = bool(latest and run["run_id"] == latest["run_id"])
        return cards

    def _scenario(self, key, test):
        self.guard(identity("key", key))
        instant = _now()
        return self.db.execute(
            """SELECT revision,body,created FROM cards WHERE key=? AND
               (status='proposed' OR (status='verified' AND start<=? AND end>?))
               AND json_extract(body,'$.test')=? ORDER BY revision DESC LIMIT 1""",
            (key, instant, instant, test)).fetchone()

    @snapshot
    def _binding(self, key, test):
        row = self._scenario(key, test)
        if row and not self._fresh(json.loads(row["body"])):
            raise GraphError("source changed")
        return tuple(row) if row else None

    def run(self, key, test):
        check_key(key)
        if not safe_text(test):
            raise GraphError("invalid test")
        binding = self._binding(key, test)
        rev = binding[0] if binding else None
        run = runner.run(self.root, key, rev, test)
        self._check_project()
        if binding and not self._fresh(json.loads(binding[1])):
            raise GraphError("source changed during run")
        run["worktree"] = _digest(str(self.root))
        body = json.dumps(run, sort_keys=True)
        with self.write():
            row = self._scenario(key, test)
            if (tuple(row) if row else None) != binding:
                raise GraphError("scenario changed during run")
            existing = self.db.execute("SELECT body FROM runs WHERE run_id=?", (run["run_id"],)).fetchone()
            if existing:
                if existing[0] != body:
                    raise GraphError("run ID conflict")
                return run
            self.db.execute("INSERT INTO runs VALUES (?,?,?,?,?,0)",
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
                    AND historical=0 AND json_extract(body,'$.worktree')=?
                    ORDER BY timestamp DESC,run_id LIMIT 1) FROM selected
        """, (*[x for pair in selected for x in pair], _digest(str(self.root))))
        runs = [json.loads(row[0]) for row in rows if row[0]]
        current = fingerprint(self.root) if runs else None
        for card in selected.values():
            card["latest_run"] = None
        for run in runs:
            if self._matches(run, current):
                selected[run["key"], run["revision"]]["latest_run"] = run | {"current": True}

    @snapshot
    def status(self):
        pending = {r["key"]: missing(json.loads(r["body"])) for r in self.db.execute(
            "SELECT key,body FROM cards WHERE status='proposed' ORDER BY key LIMIT 100")}
        return {"schema": 2, "pending_keys": list(pending),
                "pending_missing": {key: gaps for key, gaps in pending.items() if gaps},
                **self.counts()}

    def counts(self):
        counts = dict(self.db.execute("SELECT status,count(*) FROM cards GROUP BY status"))
        return {"pending": counts.get("proposed", 0),
                "approved": counts.get("verified", 0),
                "runs": self.db.execute("SELECT count(*) FROM runs").fetchone()[0]}

    @snapshot
    def search(self, query, *, at=None, limit=5, expand=True):
        cards = self.candidates(query, at=at, limit=limit, expand=expand)
        self.details(cards)
        return cards

    def candidates(self, query, *, at=None, limit=5, expand=True, topics=None):
        if type(limit) is not int or not 1 <= limit <= 5:
            raise GraphError("limit must be 1–5")
        instant = _instant(at) if at is not None else _now()
        if topics:
            candidates = [(row, "related") for row in retrieval.topic_seeds(self.db, topics, instant)]
        else:
            candidates = retrieval.seeds(self.db, query, instant)
        result, warnings, visited = [], [], set()
        remaining = 36
        depth = 0
        while True:
            front = []
            conflicted = retrieval.conflicts(self.db, candidates, instant)
            stale = retrieval.stale_dependencies(self.db, candidates, instant, self._fresh)
            for row, matched in candidates:
                visited.add(row["id"])
                card = _card(row)
                if row["id"] in conflicted or row["id"] in stale or not self._fresh(card):
                    status = "conflicted" if row["id"] in conflicted else "stale"
                    warnings.append({"status": status, "key": row["key"], "revision": row["revision"],
                                     "matched_by": matched})
                    continue
                front.append(row["id"])
                result.append(card | {"matched_by": matched, "reason": None})
                if len(result) == limit:
                    break
            if not front and not conflicted and candidates and candidates[0][1] == "exact":
                candidates = [(row, match) for row, match in retrieval.text_seeds(self.db, query, instant)
                              if row["id"] not in visited]
                continue
            if not expand or not front or depth == 2 or len(result) == limit or not remaining:
                break
            neighbors = retrieval.neighbors(self.db, front, visited, instant, remaining)
            depth += 1
            remaining -= len(neighbors)
            candidates = [(row, "linked") for row in neighbors]
        result.extend(warnings[:limit - len(result)])
        return result

    def details(self, result):
        self._attach_runs(result)
        methods = {card["method"] for card in result if card.get("method")}
        observations = {method: symbols.observe(self.root, method) for method in methods}
        for card in result:
            if card.get("method"):
                card["symbol_observation"] = observations[card["method"]]
