"""Check the public guide and its synthetic example without contacting Codex."""
import json
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]


def documents():
    return [*ROOT.glob("*.md"), *(ROOT / "docs").rglob("*.md"), ROOT / "evals/README.md"]


def test_public_docs_and_examples_omit_local_identifiers_and_credentials():
    forbidden = re.compile(
        r"/(?:Users|home)/[^/\s]+/|~/\.agents/skills/|[\w.+-]+@[\w.-]+\.[a-z]{2,}"
        r"|-----BEGIN [A-Z ]*PRIVATE KEY|\b(?:sk-|ghp_|AKIA|github_pat_|bearer )[\w-]{8,}"
        r"|(?:password|token|api[_ -]?key|secret)[\"']?\s*[:=]\s*\S+", re.I
    )
    skill = ROOT / "skills/local-kg"
    for path in [*documents(), ROOT / "examples/AGENTS.md", ROOT / "evals/cases.json", skill / "SKILL.md",
                 skill / "agents/openai.yaml", skill / "scripts/kg"]:
        for number, line in enumerate(path.read_text().splitlines(), 1):
            if forbidden.search(line):
                raise AssertionError(f"Check sensitive data at {path.relative_to(ROOT)}:{number}")


def test_readme_billing_example_can_be_reviewed_and_reproduces_the_bug(tmp_path):
    import os
    import shutil
    import subprocess
    import sys

    guide = (ROOT / "README.md").read_text()
    proposal, = re.findall(r"kg propose <<'JSON'\n(.*?)\nJSON\n", guide, re.S)
    card = json.loads(proposal)
    project = shutil.copytree(ROOT / "tests/fixtures/billing", tmp_path / "billing")

    def kg(*args, data=""):
        result = subprocess.run(
            [sys.executable, "-P", "-m", "kg", *args], input=data, text=True,
            cwd=project, capture_output=True, check=True, timeout=10,
            env={"PATH": os.defpath, "PYTHONPATH": str(ROOT),
                 "HOME": str(tmp_path), "KG_HOME": str(tmp_path / "data")},
        )
        return json.loads(result.stdout)

    assert kg("register", "--private")["codex"] is False
    assert kg("propose", data=proposal)["status"] == "proposed"
    preview = kg("review", "eligibility")
    assert preview["missing"] == []
    assert preview["proposal"]["rule"] == card["rule"]
    assert kg("search", "BILL-142") == []
    run = kg("run", "eligibility", "tests/test_billing.py::test_refund")
    assert run["revision"] == preview["proposal"]["revision"]
    assert run["outcome"] == "failed"


def test_repository_navigation_and_local_links():
    paths = documents()
    required = {"README.md", "AGENTS.md", "DOMAIN.md", "docs/architecture.md",
                "docs/specs/local-kg.md", "evals/README.md"}
    assert required <= {str(path.relative_to(ROOT)) for path in paths}
    for path in paths:
        body = path.read_text()
        assert body.startswith("# ") and body.count("\n```") % 2 == 0, path
        for link in re.findall(r"\]\(([^)]+)\)", body):
            if link.startswith(("https://", "http://")):
                continue
            target, _, anchor = link.partition("#")
            dest = (path.parent / target).resolve() if target else path
            assert dest.is_relative_to(ROOT) and dest.exists(), (path, link)
            if anchor:
                headers = re.findall(r"^#+ (.+)$", dest.read_text(), re.M)
                assert anchor in {re.sub(r"[^\w -]", "", h.lower()).replace(" ", "-")
                                  for h in headers}, (path, link)
