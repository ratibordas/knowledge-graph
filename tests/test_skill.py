"""Run the installed skill from another project, with no Codex environment markers."""
import json
import os
from pathlib import Path
import subprocess
from contextlib import closing
from unittest.mock import patch

import pytest

from kg.projects import register
from kg.core import Graph
from scripts.install_codex import install, INSTRUCTIONS


@pytest.fixture
def skill(tmp_path, monkeypatch):
    link = tmp_path / "skills with spaces" / "local-kg"
    link.parent.mkdir()
    link.symlink_to(Path(__file__).resolve().parents[1] / "skills/local-kg")
    home = tmp_path / "data"
    monkeypatch.setenv("KG_HOME", str(home))
    project = tmp_path / "example"
    project.mkdir()

    def invoke(*args, cwd=project, proposal=None, denied=False):
        result = subprocess.run(
            [link / "scripts/kg", *args], cwd=cwd, text=True, capture_output=True,
            timeout=10, input=json.dumps(proposal) if proposal else "",
            env={"HOME": str(tmp_path), "KG_HOME": str(home),
                 "PYTHONPATH": str(project), "PATH": os.defpath},
        )
        assert bool(result.returncode) == denied, result.stderr + result.stdout
        if denied:
            return result.stderr
        if args == ("probe",):
            return result.stdout.strip()
        return json.loads(result.stdout)

    return project, home, invoke


def test_probe_respects_physical_boundaries_without_creating_databases(skill):
    root, home, invoke = skill
    (root / "kg.py").write_text("raise RuntimeError('project shadowed the CLI')\n")
    assert invoke("probe") == "disabled"
    assert not home.exists()
    project = register(root, codex=False)
    assert invoke("probe") == "disabled"
    assert "owner operation" in invoke("search", "refund", denied=True)
    register(root, codex=True)
    subdir = root / "src"
    subdir.mkdir()
    assert invoke("probe", cwd=subdir) == "enabled"
    (subdir / ".git").mkdir()
    assert invoke("probe", cwd=subdir) == "disabled"
    assert invoke("probe", cwd=root.parent) == "disabled"
    root.rename(root.with_name("old"))
    root.mkdir()
    assert invoke("probe") == "disabled"
    assert not list(project.home.iterdir())


def test_skill_records_a_run_and_cannot_publish_or_change_access(skill):
    root, _, invoke = skill
    register(root, codex=True)
    (root / "test_rule.py").write_text("def test_boundary(): assert 2 > 1\n")
    card = {"key": "refund", "title": "Discount", "rule": "Subtract refunds",
            "source": "owner", "scope": "Shop", "exceptions": "Vouchers",
            "rationale": "Returned money does not count", "test": "test_rule.py::test_boundary"}
    assert invoke("propose", proposal=card)["status"] == "proposed"
    run = invoke("run", "refund", card["test"])
    assert run["outcome"] == "passed" and run["revision"] == 1
    for args in (("approve", "refund"), ("review", "refund"), ("register", "--private")):
        assert "Usage:" in invoke(*args, denied=True)
    assert invoke("search", "refund") == []
    assert invoke("history", "refund") == [{"revision": 1}]
    assert invoke("status")["pending_keys"] == ["refund"]
    register(root, codex=False)
    assert invoke("probe") == "disabled"
    assert "owner operation" in invoke("status", denied=True)


def test_same_task_in_two_projects_has_separate_rules_runs_and_access(skill):
    work, home, invoke = skill
    personal = home.parent / "personal" / work.name
    personal.mkdir(parents=True)
    roots = [(work, "Only above the threshold"), (personal, "Include equality")]
    for root, rule in roots:
        project = register(root, codex=True)
        (root / "test_policy.py").write_text("def test_refund(): pass\n")
        card = {"key": "eligibility", "task": "BILL-142", "title": "Discount",
                "rule": rule, "scope": "Orders", "exceptions": "Vouchers",
                "rationale": "Local policy", "test": "test_policy.py::test_refund"}
        assert invoke("propose", cwd=root, proposal=card)["revision"] == 1
        with closing(Graph(project.home, root)) as graph, patch("kg.owner.confirm"):
            graph.approve("eligibility", graph.review("eligibility")["token"])
    assert invoke("status", cwd=work)["project_id"] != invoke("status", cwd=personal)["project_id"]
    assert invoke("run", "eligibility", card["test"], cwd=work)["outcome"] == "passed"
    for root, rule in roots:
        result, = invoke("search", "BILL-142", cwd=root)
        assert result["rule"] == rule
        assert bool(result["latest_run"]) == (root == work)
    register(work, codex=False)
    assert invoke("probe", cwd=work) == "disabled"
    assert invoke("probe", cwd=personal) == "enabled"
    assert invoke("search", "BILL-142", cwd=personal)[0]["rule"] == roots[1][1]


def test_install_preserves_user_instructions_and_does_not_enroll_projects(tmp_path):
    codex = tmp_path / "custom codex"
    codex.mkdir()
    original = "# My rules\nPreserve these."
    instructions = codex / "AGENTS.md"
    instructions.write_text(original)
    install(tmp_path, codex)
    install(tmp_path, codex)
    assert instructions.read_text() == original + "\n\n" + INSTRUCTIONS
    assert (codex / "skills/local-kg/scripts/kg").is_file()
    assert (tmp_path / ".local/bin/kg").is_symlink()
    assert not (tmp_path / ".local/share/kg").exists()
    conflict = tmp_path / ".local/bin/kg"
    conflict.unlink()
    conflict.write_text("existing command")
    with pytest.raises(ValueError, match="Refusing to replace"):
        install(tmp_path, codex)
    assert conflict.read_text() == "existing command"


@pytest.mark.parametrize("eol", ["\n", "\r\n"])
def test_upgrade_only_changes_the_exact_previous_template(tmp_path, eol):
    codex = tmp_path / ".codex"
    codex.mkdir()
    path = codex / "AGENTS.md"
    previous = (Path(__file__).parent / "fixtures/agents-v0.1.md").read_text()
    before = "# Personal instructions\r\n\n"
    after = "\n# Keep this too\r\n"
    block = f"<!-- local-kg:start -->\n{previous}<!-- local-kg:end -->\n"
    path.write_bytes((before + block.replace("\n", eol) + after).encode())
    path.chmod(0o640)
    install(tmp_path, codex)
    install(tmp_path, codex)
    assert path.read_bytes() == (before + INSTRUCTIONS.replace("\n", eol) + after).encode()
    assert path.stat().st_mode & 0o777 == 0o640
    assert not (tmp_path / ".local/share/kg").exists()


@pytest.mark.parametrize("block", [
    INSTRUCTIONS + INSTRUCTIONS, INSTRUCTIONS.replace("Local project memory", "Custom rules"),
    "<!-- local-kg:start -->", "<!-- local-kg:end -->\n<!-- local-kg:start -->",
])
def test_installer_leaves_edited_or_ambiguous_instructions_untouched(tmp_path, block):
    codex = tmp_path / ".codex"
    codex.mkdir()
    path = codex / "AGENTS.md"
    path.write_text(block)
    with pytest.raises(ValueError, match="Review"):
        install(tmp_path, codex)
    assert path.read_text() == block
    assert not (tmp_path / ".local/bin/kg").exists()
