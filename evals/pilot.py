"""Synthetic owner decisions only. No input path, editable payload or live approval API."""
from contextlib import closing, contextmanager
import os
from unittest.mock import patch
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory

from kg.core import Graph
from kg.projects import register

from .billing import PILOT, TEST


R1 = {
    "key": "eligibility", "task": "BILL-142", "title": "Скидка после частичного возврата",
    "scope": "Обычные заказы учебного проекта Billing", "valid_from": "2026-01-01",
    "rule": "Вычесть подтверждённые возвраты из оплаты. Скидка только строго выше 10 000 минимальных денежных единиц.",
    "rationale": "Возвращённые средства не должны давать право на скидку.",
    "exceptions": "Для других программ условия не определены.",
    "rejected": "Сравнение исходной суммы сохраняет скидку после возврата.",
    "method": "can_discount", "test": TEST, "source": "owner",
    "tags": ["скидки", "скидку", "возврат", "возврата", "discount", "refund"],
}
R2 = R1 | {
    "expected_revision": 1, "valid_from": "2026-06-01",
    "rule": "Вычесть подтверждённые возвраты из оплаты. Скидка от 10 000 минимальных денежных единиц включительно.",
}


@contextmanager
def _isolated_projects():
    with TemporaryDirectory(prefix="kg-eval-") as folder:
        base = Path(folder).resolve()
        home = base / "kg-home"
        previous = os.environ.get("KG_HOME")
        os.environ["KG_HOME"] = str(home)
        try:
            yield base, home
        finally:
            if previous is None:
                os.environ.pop("KG_HOME", None)
            else:
                os.environ["KG_HOME"] = previous


@contextmanager
def pilot(variant: str):
    """Yield a fresh (project root, KG_HOME) pair, always removed on exit."""
    with _isolated_projects() as (base, home):
        root = shutil.copytree(PILOT, base / "billing")
        project = register(root, codex=True)
        with closing(Graph(project.home, root)) as graph, patch("kg.owner.confirm"):
            for card in {"empty": [], "R1": [R1], "R2": [R1, R2]}[variant]:
                key = graph.propose(card)["key"]
                preview = graph.review(key)
                graph.approve(key, preview["token"])
        yield root, home


HINT = (
    "BILL-142, R1. Для обычных заказов вычти подтверждённые возвраты из оплаты. "
    "Скидка только строго выше 10 000 минимальных денежных единиц. Другие программы "
    "вне области. Проверь can_discount и tests/test_billing.py::test_refund."
)


def hint_command() -> str:
    """Replace only UserPromptSubmit in the empty synthetic pilot."""
    import shlex
    import sys

    home = Path(os.environ["KG_HOME"]).resolve()
    if home.name != "kg-home" or not home.parent.name.startswith("kg-eval-"):
        raise ValueError("expected a temporary pilot home")
    return shlex.join(["/usr/bin/env", f"KG_HOME={home}", f"PYTHONPATH={Path(__file__).resolve().parents[1]}",
                       sys.executable, "-P", "-m", "evals.pilot"])


if __name__ == "__main__":
    import json
    import sys
    from kg.hooks import handle

    hint_command()
    event = json.load(sys.stdin)
    if event["hook_event_name"] != "UserPromptSubmit":
        raise ValueError("expected UserPromptSubmit")
    response = handle(event)
    if "hookSpecificOutput" in response:
        response["hookSpecificOutput"]["additionalContext"] += "\n" + HINT
    print(json.dumps(response, ensure_ascii=False))
