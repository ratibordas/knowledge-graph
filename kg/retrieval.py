"""Bounded candidate selection, lexical matching and revision-scoped edges."""
import json
import re

from .store import GraphError

_IDENTIFIERS = ("task", "method", "test", "feature")
_STOP = set("в и из от по на для или что это как после проверь исправь во не про есть ли "
            "a the for and is fix how to can".split())


def targets(db, key, links, instant):
    if not links:
        return {}
    placeholders = ",".join("?" * len(links))
    matched = dict(db.execute(f"""
        SELECT key,revision FROM cards WHERE key IN ({placeholders})
        AND status='verified' AND start<=? AND end>?
    """, (*links, instant, instant)))
    if len(matched) != len(links) or key in matched:
        raise GraphError("links must refer to other active verified rules")
    return matched


def index(db, row_id, key, body):
    db.executemany("""
        INSERT INTO links(src,dst) SELECT ?,id FROM cards WHERE key=? AND revision=?
    """, ((row_id, target, revision) for target, revision in body["linked_revisions"].items()))
    db.executemany("INSERT INTO entities VALUES(?,?,?)", (
        (row_id, name, body[name].casefold()) for name in _IDENTIFIERS if body.get(name)
    ))
    if body.get("condition"):
        condition = _normalize(body["scope"], body["condition"])
        db.execute("INSERT INTO entities VALUES(?,'condition',?)", (row_id, condition))
    words = " ".join([key, *(
        str(v) for k, v in body.items()
        if v and k not in ("links", "linked_revisions", "source_version", "valid_from", "valid_until", "source")
    )])
    words = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", words)
    db.execute("INSERT INTO lookup(rowid,words) VALUES (?,?)", (row_id, words))


def _normalize(*values):
    return json.dumps([" ".join(value.casefold().split()) for value in values])


def conflicts(db, candidates, instant):
    """Only explicit conditions in the same normalized scope imply a conflict."""
    conditions = {}
    for row, _ in candidates:
        body = json.loads(row["body"])
        if body.get("condition"):
            conditions.setdefault(_normalize(body["scope"], body["condition"]), set()).add(row["id"])
    if not conditions:
        return set()
    blocked = conflicting_conditions(db, conditions, instant, {})
    return {card for key in blocked for card in conditions[key]}


def conflicting_conditions(db, conditions, instant, results):
    marks = ",".join("?" * len(conditions))
    rows = db.execute(f"""
        SELECT e.value,c.body FROM entities e JOIN cards c ON c.id=e.card
        WHERE e.kind='condition' AND e.value IN ({marks})
            AND c.status='verified' AND c.start<=? AND c.end>?
    """, (*conditions, instant, instant))
    blocked = set()
    for condition, content in rows:
        body = json.loads(content)
        result = _normalize(body.get("result", body["rule"]), body.get("units", ""), body["exceptions"])
        if result != results.setdefault(condition, result):
            blocked.add(condition)
    return blocked


def _term(word):
    if len(word) >= 5 and re.fullmatch("[а-яё]+", word):
        stem = re.sub(r"(ами|ями|ого|его|ой|ый|ая|ей|ие|ые|ов|ам|ах|ях|ом|ем|ую|[ауеияыо])$", "", word)
        return f'"{stem}"*'
    return f'"{word}"'


def _identifiers(query):
    return list(dict.fromkeys(re.findall(r"[\w:.-]+", query[:4096].casefold())))[:24]


def seeds(db, query, instant):
    """Overfetch four short pages so rejected matches do not occupy seed slots."""
    identifiers = _identifiers(query)
    if not identifiers:
        return []
    identifiers.append(query[:4096].casefold().strip())
    marks = ",".join("?" * len(identifiers))
    # Drive lookup by the matching rowids. Scanning the status/key index in
    # sort order walks every verified card in each repository with no match.
    exact = db.execute(f"""
        SELECT * FROM cards NOT INDEXED WHERE id IN (
            SELECT id FROM cards WHERE key IN ({marks})
            UNION SELECT card FROM entities WHERE value IN ({marks})
        ) AND status='verified' AND start<=? AND end>? ORDER BY key LIMIT 48
    """, (*identifiers, *identifiers, instant, instant)).fetchall()
    if exact:
        return [(row, "exact") for row in exact]
    return text_seeds(db, query, instant)


def topic_seeds(db, topics, instant):
    """Join only typed, explicit business identifiers across repository boundaries."""
    return db.execute("""
        SELECT * FROM cards NOT INDEXED WHERE id IN (
            SELECT e.card FROM json_each(?) t JOIN entities e
                ON e.value=json_extract(t.value,'$[1]') AND e.kind=json_extract(t.value,'$[0]')
        ) AND status='verified' AND start<=? AND end>? ORDER BY key LIMIT 48
    """, (json.dumps(topics), instant, instant))


def text_seeds(db, query, instant):
    identifiers = _identifiers(query)
    # Match a compound identifier as a phrase. A different test in the same
    # module or a ticket with the same prefix is not an exact reference.
    terms = []
    for identifier in identifiers:
        words = re.findall(r"[^\W_]+", identifier)
        if len(words) > 1:
            terms.append('"' + " ".join(words) + '"')
        elif words and words[0] not in _STOP:
            terms.append(_term(words[0]))
    if not terms:
        return []
    rows = db.execute("""
        SELECT cards.* FROM lookup JOIN cards ON cards.id=lookup.rowid
        WHERE lookup MATCH ? AND status='verified' AND start<=? AND end>?
        ORDER BY rank,key LIMIT 48
    """, (" OR ".join(terms), instant, instant))
    return [(row, "fts") for row in rows]


def neighbors(db, front, visited, instant, limit):
    marks = ",".join("?" * len(front))
    seen = ",".join("?" * len(visited))
    return db.execute(f"""
        SELECT * FROM cards NOT INDEXED WHERE id IN (
            SELECT dst FROM links WHERE src IN ({marks})
            UNION SELECT src FROM links WHERE dst IN ({marks})
            UNION SELECT b.card FROM entities a JOIN entities b
                ON a.kind=b.kind AND a.value=b.value WHERE a.card IN ({marks}) AND a.kind!='condition'
        ) AND status='verified' AND start<=? AND end>? AND id NOT IN ({seen})
        ORDER BY key LIMIT ?
    """, (*front, *front, *front, instant, instant, *visited, limit)).fetchall()


def stale_dependencies(db, candidates, instant, fresh):
    """Validate the shared dependency closure once, independent of fan-out.

    This only checks provenance. The separate retrieval walk still reads at
    most 36 neighboring claims and never emits third-degree neighbors.
    """
    roots = [row["id"] for row, _ in candidates if json.loads(row["body"]).get("links")]
    if not roots:
        return set()
    ancestors = db.execute("""
        WITH RECURSIVE required(id) AS (
            SELECT value FROM json_each(?)
            UNION SELECT dst FROM required JOIN links ON links.src=required.id
        )
        SELECT id,body,status='verified' AND start<=? AND end>? AS active
        FROM required JOIN cards USING(id)
        WHERE status!='verified' OR start>? OR end<=? OR json_extract(body,'$.source')!='owner'
    """, (json.dumps(roots), instant, instant, instant, instant))
    invalid = [row["id"] for row in ancestors if not row["active"] or not fresh(json.loads(row["body"]))]
    if not invalid:
        return set()
    return {r[0] for r in db.execute("""
        WITH RECURSIVE invalid(id) AS (
            SELECT value FROM json_each(?)
            UNION SELECT src FROM invalid JOIN links ON links.dst=invalid.id
        )
        SELECT id FROM invalid
    """, (json.dumps(invalid),))}
