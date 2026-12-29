"""Measure cold CLI hook processes in a disposable synthetic project."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
import math
import os
from unittest.mock import patch
from pathlib import Path
import sqlite3
import statistics
import subprocess
import sys
import time

from kg.core import Graph
from kg.projects import register
from kg import queue
from .pilot import _isolated_projects


def _populate(graph):
    for i in range(10_000):
        key = f"rule-{i}"
        graph.propose({
            "key": key, "title": f"Example {i}", "rule": "Count completed payments",
            "rationale": "Only paid orders", "scope": "regular orders", "exceptions": "none",
            "task": f"ORD-{i}", "method": f"can_discount_{i}", "test": f"test.py::test_refund_{i}",
            "links": [f"rule-{n}" for n in range(max(0, i - 3), i)],
        })
        graph.approve(key, graph.review(key)["token"])


def _plan(graph, prompt, limit):
    # All bound values come from this fixture. Never log the SQL or input text.
    captured = []
    graph.db.set_trace_callback(captured.append)
    try:
        rows = graph.search(prompt, limit=limit)
    finally:
        graph.db.set_trace_callback(None)
    statements = [q for q in captured if q.strip().startswith(("SELECT", "WITH"))]
    return {
        "rows": len(rows), "selects": len(statements),
        "plan": [row[3] for sql in statements for row in graph.db.execute("EXPLAIN QUERY PLAN " + sql)],
    }


def _exercise(project, home, case, prompt, i):
    event = {
        "cwd": str(project.root), "session_id": f"session-{i % 2}", "turn_id": f"{case}-{i}",
        "hook_event_name": "UserPromptSubmit" if prompt else "PostToolUse",
    }
    if prompt:
        event["prompt"] = prompt
    else:
        event.update(tool_name="Bash", tool_use_id=f"tool-{i}", tool_response={"exit_code": 0})
    env = {
        "KG_HOME": str(home), "HOME": str(home.parent), "PATH": os.environ["PATH"],
        "PYTHONPATH": str(Path(__file__).resolve().parents[1]),
    }
    start = time.perf_counter()
    result = subprocess.run(
        [sys.executable, "-P", "-m", "kg", "hook"], cwd=project.root, env=env, text=True,
        capture_output=True, input=json.dumps(event), timeout=3, check=True,
    )
    elapsed = (time.perf_counter() - start) * 1000
    response = json.loads(result.stdout)
    if prompt:
        text = response["hookSpecificOutput"]["additionalContext"]
        if "unavailable" in text.lower() or ('"status":"verified"' in text) != (case != "empty"):
            raise AssertionError("unexpected retrieval result")
    elif response:
        raise AssertionError("observation not recorded")
    return elapsed


def main():
    report = {"sqlite": sqlite3.sqlite_version, "cards": 10_000, "sessions": 2, "samples": 20}
    queries = {"rare": "can_discount_3097", "common": "payments", "empty": "nonexistent", "write": None}
    with _isolated_projects() as (base, home):
        root = base / "project"
        root.mkdir()
        project = register(root, codex=True)
        with closing(Graph(project.home, project.root)) as graph:
            with patch("kg.owner.confirm"):
                _populate(graph)
            report["links"] = graph.db.execute("SELECT count(*) FROM links").fetchone()[0]
            report["plans"] = {
                name: {n: _plan(graph, query, n) for n in (1, 5)}
                for name, query in queries.items() if query
            }
        with queue.journal(project) as db:
            for i in range(20):
                queue.accept(project, db, "SessionStart", f"queue-{i}", None, "startup")
            started = time.perf_counter()
            drained = queue.drain(db)
            report["drain"] = {"events": drained, "ms": round((time.perf_counter() - started) * 1000, 2)}
            with db, queue.journal(project) as other:
                db.execute("BEGIN IMMEDIATE")
                started = time.perf_counter()
                try:
                    queue.accept(project, other, "SessionStart", "locked", None, "startup")
                except sqlite3.OperationalError as error:
                    if error.sqlite_errorcode != sqlite3.SQLITE_BUSY:
                        raise
                    report["busy_ms"] = round((time.perf_counter() - started) * 1000, 2)
                else:
                    raise AssertionError("competing journal writer did not block")
        with ThreadPoolExecutor(2) as pool:
            for name, prompt in queries.items():
                samples = []
                # Five pairs per second, two independent processes per pair.
                start = time.perf_counter()
                for pair in range(10):
                    time.sleep(max(0, start + pair * .2 - time.perf_counter()))
                    jobs = [pool.submit(_exercise, project, home, name, prompt, pair * 2 + n) for n in range(2)]
                    samples.extend(job.result() for job in jobs)
                report[name] = {
                    "avg_ms": round(statistics.mean(samples), 2),
                    "p95_ms": round(sorted(samples)[math.ceil(.95 * len(samples)) - 1], 2),
                }
        with queue.journal(project) as db:
            if queue.status(db)["pending"]:
                raise AssertionError("unprocessed events")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
