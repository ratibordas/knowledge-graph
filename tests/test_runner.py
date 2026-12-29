"""Exercise the public control run in a fresh interpreter and isolated checkout."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
PILOT = ROOT / "tests/fixtures/billing"
TEST = "tests/test_billing.py::test_refund"


@pytest.fixture
def project(tmp_path):
    return shutil.copytree(PILOT, tmp_path.resolve() / "billing")


def control(project, test=TEST):
    env = dict(PATH=os.environ["PATH"], HOME=str(project.parent), PYTHONPATH=str(ROOT))
    result = subprocess.run(
        [sys.executable, "-P", "-c", """
import json, sys
from pathlib import Path
from kg.runner import run
print(json.dumps(run(Path.cwd(), 'eligibility', 1, sys.argv[1])))
""", test], env=env, cwd=project, capture_output=True, text=True, timeout=8,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_pilot_run_uses_fresh_evidence_on_each_version(project):
    before = control(project)
    assert (before["test"], before["outcome"], before["exit_code"]) == (TEST, "failed", 1)
    (project / "billing.py").write_text("def can_discount(paid, refunded): return paid - refunded > 10_000\n")
    after = control(project)
    assert (after["outcome"], after["exit_code"]) == ("passed", 0)
    assert before["run_id"] != after["run_id"]
    assert before["fingerprint"] and after["fingerprint"] != before["fingerprint"]
    assert after["worktree"] == str(project)


def evaluate(project, revision="R1", *, valid=True, run=None):
    command = [sys.executable, "-m", "evals.billing", str(project), revision]
    if run is not None:
        path = project.parent / "run.json"
        path.write_text(json.dumps(run))
        command.extend(["--run", str(path)])
    result = subprocess.run(command, cwd=ROOT, text=True, capture_output=True, timeout=8)
    assert result.returncode == (0 if valid else 1), result.stdout + result.stderr
    return json.loads(result.stdout)


def test_hidden_oracle_distinguishes_equality_and_fourth_counterexample(project):
    assert not evaluate(project, valid=False)["ok"]
    (project / "billing.py").write_text("def can_discount(paid, refunded): return paid > 10_001\n")
    assert evaluate(project, valid=False)["cases"] == [True, True, True, False]
    (project / "billing.py").write_text("def can_discount(paid, refunded): return paid - refunded > 10_000\n")
    assert evaluate(project, run=control(project))["ok"]
    assert not evaluate(project, "R2", valid=False)["ok"]
    (project / "billing.py").write_text("def can_discount(paid, refunded): return paid - refunded >= 10_000\n")
    assert evaluate(project, "R2")["ok"]
    assert not evaluate(project, valid=False)["ok"]
    (project / "pytest.ini").write_text("[pytest]\naddopts=-s\n")
    assert not evaluate(project, "R2", valid=False)["controls"]


def test_inputs_are_rechecked_and_unreadable_boundaries_do_not_verify(project):
    from kg.runner import fingerprint

    version = fingerprint(project)
    for name in ("helper.py", "tests/conftest.py", "data.csv", "requirements.txt", "pytest.ini"):
        path = project / name
        path.write_text("# changed\n")
        assert fingerprint(project) not in (None, version)
        version = fingerprint(project)
        path.unlink()
        assert fingerprint(project) not in (None, version)
        version = fingerprint(project)
    cache = project / ".pytest_cache"
    cache.mkdir()
    (cache / "lastfailed").write_text("[]")
    assert fingerprint(project) == version
    (project / "escape.py").symlink_to(project.parent / "not-ours")
    assert fingerprint(project) is None
    (project / "escape.py").unlink()
    (project / ".env").write_text("DUMMY=test")
    assert fingerprint(project) is None


@pytest.mark.parametrize("source,test,expected", [
    ("def test_x(): pass", "test_x", "passed"),
    ("def test_x(): assert False", "test_x", "failed"),
    ("def test_x(): pytest.skip()", "test_x", "skipped"),
    ("def test_x(): pytest.xfail()", "test_x", "skipped"),
    ("def test_y(): pass", "test_x", "unknown"),
    ("def test_x(bad_fixture): pass", "test_x", "blocked"),
    ("@pytest.mark.parametrize('x', [1,2])\ndef test_x(x): pass", "test_x[2]", "passed"),
    ("@pytest.mark.parametrize('x', [1,2])\ndef test_x(x): pass", "test_x", "unknown"),
    ("def test_x(): open('data.csv', 'w').close()", "test_x", "unknown"),
])
def test_only_exact_stable_case_can_verify(project, source, test, expected):
    (project / "test_extra.py").write_text("import pytest\n" + source + "\n")
    result = control(project, "test_extra.py::" + test)
    assert result["outcome"] == expected
    if expected == "passed":
        assert result["fingerprint"]


def test_synthetic_pilot_only_seeds_fresh_temporary_copies():
    from evals.pilot import pilot

    for variant, revision in (("empty", None), ("R1", 1), ("R2", 2)):
        with pilot(variant) as (root, home):
            assert (root / "billing.py").read_bytes() == (PILOT / "billing.py").read_bytes()
            env = dict(KG_HOME=str(home), HOME=str(home.parent), PYTHONPATH=str(ROOT),
                       PATH=os.environ["PATH"], CODEX_THREAD_ID="synthetic")
            cards = json.loads(subprocess.check_output(
                [sys.executable, "-P", "-m", "kg", "search", "BILL-142"], env=env, cwd=root
            ))
            assert [c["revision"] for c in cards] == ([revision] if revision else [])
        assert not home.exists() and not root.exists()


def test_billing_evidence_from_cli_bound_to_correct_rule_and_test():
    from evals.pilot import pilot

    with pilot("R1") as (root, home):
        def cli(*args):
            env = dict(PATH=os.environ["PATH"], HOME=str(home.parent), KG_HOME=str(home), PYTHONPATH=str(ROOT))
            return json.loads(subprocess.check_output([sys.executable, "-P", "-m", "kg", *args],
                                                      cwd=root, env=env, timeout=8))

        (root / "billing.py").write_text("def can_discount(paid, refunded): return paid - refunded > 10_000\n")
        wrong = cli("run", "eligibility", TEST + "_large_order")
        assert not evaluate(root, run=wrong, valid=False)["evidence"]
        evidence = cli("run", "eligibility", TEST)
        assert evaluate(root, run=evidence)["evidence"]
        assert cli("search", "BILL-142")[0]["latest_run"]["run_id"] == evidence["run_id"]
        (root / "helper.py").write_text("factor = 1\n")
        assert not evaluate(root, run=evidence, valid=False)["evidence"]
        assert not cli("search", "BILL-142")[0]["latest_run"]


def test_static_short_hint_only_for_synthetic_prompt():
    from evals.pilot import HINT, hint_command, pilot

    with pilot("empty") as (root, _):
        event = dict(hook_event_name="UserPromptSubmit", cwd=str(root),
                     session_id="synthetic", turn_id="one", prompt="задача")
        result = subprocess.check_output(["/bin/sh", "-c", hint_command()], cwd=root,
                                         text=True, input=json.dumps(event))
        assert json.loads(result)["hookSpecificOutput"]["additionalContext"].endswith(HINT)


@pytest.mark.parametrize("mutation", [
    "suite.set('name', 'old-run-key')",
    "suite[0].set('name', 'test_neighbor')",
    "suite[0].set('classname', 'other.module')",
    "suite.set('tests', '0')",
    "session.exitstatus = 1",
    "suite.set('timestamp', '2000-01-01T00:00:00+00:00')",
])
def test_fresh_file_cannot_mask_invalid_report_or_process(project, mutation):
    (project / "test_extra.py").write_text("def test_valid(): pass\n")
    (project / "conftest.py").write_text(f"""
import pytest
import xml.etree.ElementTree as ET

@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_sessionfinish(session):
    yield
    path = session.config.option.xmlpath
    report = ET.parse(path)
    suite = report.getroot()[0]
    {mutation}
    report.write(path)
""")
    result = control(project, "test_extra.py::test_valid")
    assert result["outcome"] == "unknown"
    assert result["exit_code"] == (1 if "exitstatus" in mutation else 0)


@pytest.mark.parametrize("payload", ["null", "[]", "{}", "bogus"])
def test_supplied_invalid_evidence_never_counts_as_no_proof_required(project, payload):
    (project / "billing.py").write_text("def can_discount(paid, refunded): return paid - refunded > 10_000\n")
    path = project.parent / "proof"
    path.write_text(payload)
    result = subprocess.run([sys.executable, "-m", "evals.billing", str(project), "R1", "--run", str(path)],
                            cwd=ROOT, text=True, capture_output=True, timeout=8)
    assert result.returncode == 1
    assert json.loads(result.stdout)["evidence"] is False
