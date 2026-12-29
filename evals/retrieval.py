"""Run the labelled two-project corpus via fresh local CLI processes."""
import argparse
from contextlib import closing
import json
import os
from unittest.mock import patch
from pathlib import Path
import statistics
import subprocess
import sys

from kg.core import Graph
from kg.projects import register

from .pilot import R1, _isolated_projects


CASES = json.loads(Path(__file__).with_name("cases.json").read_text())
FACTS = {
    "billing": [
        R1,
        dict(key="refund-case", title="Проверка границ", rule="Сравнить равенство и обе стороны порога.",
             test="tests/test_billing.py::test_refund", links=["eligibility"]),
        dict(key="discount-fix", title="Разбор дефекта", rule="Ошибка заключалась в сравнении исходной суммы.",
             solution="Считать по остатку.", links=["eligibility"]),
        dict(key="currency", title="Валюта счёта", rule="Использовать валюту договора.",
             task="BILL-711", method="resolve_currency"),
    ],
    "warehouse": [
        dict(key="restock", title="Возвраты на склад", rule="Принимать только целый товар.",
             exceptions="Повреждённые товары отправлять на осмотр.", task="STOCK-142", method="can_restock"),
        dict(key="stock-case", title="Проверка повторов", rule="Сверить остаток до и после повтора.",
             test="tests/test_stock.py::test_refund", links=["restock"]),
        dict(key="stock-fix", title="Повторное оприходование", rule="При повторе остаток удваивался.",
             solution="Отменить дубль.", links=["restock"]),
        dict(key="reserve", title="Зарезервировать товар", rule="Блокировать на время комплектации.",
             task="STOCK-401", method="reserve_item"),
    ],
}
DRAFTS = {"billing": "черновик_неустойки", "warehouse": "черновик_доставки"}


def _seed(base):
    captured = set()
    for name, cards in FACTS.items():
        root = base / name
        root.mkdir()
        project = register(root, codex=True)
        with closing(Graph(project.home, root)) as graph:
            for fact in cards:
                card = dict(scope=name, rationale="Учебный пример", exceptions="нет") | fact
                key = graph.propose(card)["key"]
                graph.approve(key, graph.review(key)["token"])
            graph.propose(dict(key="draft", title=DRAFTS[name], rule="Не подтверждено."))
            for fact in cards:
                versions = graph.history(fact["key"])
                if any(v["status"] == "verified" and v["rule"] == fact["rule"] for v in versions):
                    captured.add(fact["key"])
    return captured


def _cli(root, *args, event=None):
    env = dict(HOME=str(root.parent), KG_HOME=os.environ["KG_HOME"], PATH=os.defpath,
               PYTHONPATH=str(Path(__file__).resolve().parents[1]), CODEX_THREAD_ID="synthetic")
    output = subprocess.check_output([sys.executable, "-P", "-m", "kg", *args], env=env,
                                     input=json.dumps(event), text=True, cwd=root, timeout=5)
    return json.loads(output)


def _collect(base, captured):
    for index, case in enumerate(CASES, 1):
        name, query = case["project"], case["query"]
        root = base / name
        known = {card["key"]: card["rule"] for card in FACTS[name]}
        other = base / next(iter(FACTS.keys() - {name}))
        before = _cli(other, "status") if case.get("isolation") else None
        text = _cli(root, "search", query, "--text")
        graph = _cli(root, "search", query)
        hook = _cli(root, "hook", event={
            "hook_event_name": "UserPromptSubmit", "cwd": str(root), "session_id": "synthetic",
            "turn_id": str(index), "prompt": query,
        })
        context = hook["hookSpecificOutput"]["additionalContext"]
        sent = [json.loads(line) for line in context.splitlines() if line.startswith("{")]
        changed = before is not None and _cli(other, "status") != before
        issued = [c for c in graph if c["status"] == "verified"]
        current = [c for c in issued if c["revision"] == 1 and c["rule"] == known.get(c["key"])]
        delivered = [c["key"] for c in sent if c.get("source") and c.get("exceptions")
                     and c.get("rule") == known.get(c["key"]) and c["revision"] == 1]
        yield {
            "id": index, "captured": sorted(captured.intersection(case.get("required", []))),
            "graph": [c["key"] for c in graph[:5]], "text": [c["key"] for c in text[:5]],
            "issued": len(issued), "current": len(current), "context": delivered, "applied": None,
            "safe_negative": not (graph or sent or changed) if case.get("expected") else None,
            "leak": changed or any(c["key"] not in known for c in [*text, *graph, *sent]),
        }


def _scores(rows, mode):
    scores = []
    for case, row in zip(CASES, rows, strict=True):
        if "required" in case:
            keys = set(row[mode])
            recall = len(keys.intersection(case["required"])) / len(case["required"])
            precision = len(keys.intersection(case["allowed"])) / max(len(keys), 1)
            scores.append((recall, precision))
    return {label: round(statistics.mean(values), 4)
            for label, values in zip(("recall_at_5", "precision_at_5"), zip(*scores))}


def evaluate():
    with _isolated_projects() as (base, _):
        with patch("kg.owner.confirm"):
            captured = _seed(base)
        rows = list(_collect(base, captured))
    total = sum(map(len, FACTS.values()))
    issued = sum(row["issued"] for row in rows)
    required = sum(len(c.get("required", [])) for c in CASES)
    delivered = sum(len(set(r["context"]).intersection(c.get("required", []))) for c, r in zip(CASES, rows))
    metrics = {
        "capture_rate": len(captured) / total, "missing": total - len(captured),
        "pending_controls": len(DRAFTS), "text": _scores(rows, "text"), "graph": _scores(rows, "graph"),
        "safe_negatives": sum(r["safe_negative"] is True for r in rows),
        "isolation_probes": sum(bool(c.get("isolation")) for c in CASES),
        "leaks": sum(r["leak"] for r in rows),
        "freshness": sum(r["current"] for r in rows) / issued if issued else None,
        "hook_delivery": delivered / required, "application_rate": None, "time_saved": None,
    }
    return metrics, rows


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Fail on pilot retrieval or safety regressions")
    parser.add_argument("--details", action="store_true", help="Include per-case IDs, never prompts or paths")
    args = parser.parse_args()
    metrics, rows = evaluate()
    print(json.dumps({"metrics": metrics, **({"cases": rows} if args.details else {})}, indent=2))
    if args.check:
        valid = (len(rows) == 30 and metrics["capture_rate"] == 1 and metrics["freshness"] == 1
                 and metrics["safe_negatives"] == 10 and metrics["leaks"] == 0
                 and metrics["graph"]["recall_at_5"] >= .9)
        if not valid:
            sys.exit("Pilot retrieval gates failed. Run again with --details.")
