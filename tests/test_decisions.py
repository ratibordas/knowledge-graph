"""The confirmation and observation boundaries use disposable projects only."""
from contextlib import closing
from unittest.mock import patch

import pytest

from kg.core import Graph, GraphError
from test_core import RULE


@pytest.fixture
def graph(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    with closing(Graph(tmp_path / "home", root)) as graph:
        yield graph


@pytest.mark.parametrize("operation", ["approve", "reject"])
def test_public_api_token_alone_cannot_publish_or_reject(graph, operation, monkeypatch):
    key = graph.propose(RULE)["key"]
    token = graph.review(key)["token"]
    monkeypatch.setenv("CODEX_THREAD_ID", "synthetic")
    with pytest.raises(ValueError, match="owner operation"):
        if operation == "approve":
            graph.approve(key, token)
        else:
            graph.reject(key, token, "no")
    assert graph.status()["pending_keys"] == [key]


def test_changed_proposal_while_waiting_for_owner_cannot_publish(graph):
    key = graph.propose(RULE)["key"]
    token = graph.review(key)["token"]
    with closing(Graph(graph.home, graph.root)) as other:
        def edit(*args):
            other.propose(RULE | {"expected_revision": 1, "scope": "changed"})
        with patch("kg.owner.confirm", side_effect=edit) as prompt:
            with pytest.raises(GraphError, match="review"):
                graph.approve(key, token)
            prompt.assert_called_once()
    assert graph.status()["approved"] == 0


def test_caller_cannot_submit_an_outcome_for_a_missing_test(graph):
    key = graph.propose(RULE)["key"]
    with pytest.raises(ValueError):
        graph.run(key, RULE["test"])
    assert not hasattr(graph, "record_run")
    assert graph.status()["runs"] == 0


def test_replaying_keyless_draft_returns_one_key_without_disclosing_rejection(graph):
    body = {k: v for k, v in RULE.items() if k != "key"}
    first = graph.propose(body)
    assert graph.propose(dict(reversed(list(body.items())))) == first
    assert graph.status()["pending"] == 1
    key = first["key"]
    with patch("kg.owner.confirm"):
        graph.reject(key, graph.review(key)["token"], "Private reason")
    for retry in (body, body | {"key": key}):
        with pytest.raises(GraphError, match="rejected") as error:
            graph.propose(retry)
        assert "Private reason" not in str(error.value)
    assert graph.status()["pending"] == 0


def test_casefolded_forget_blocks_rename_but_preserves_another_scope(graph):
    graph.propose(RULE | {"key": "Topic"})
    sibling = RULE | {"key": "sibling", "scope": "wholesale"}
    graph.propose(sibling)
    graph.forget("topic")
    assert graph.history("Topic") == []
    assert graph.status()["pending_keys"] == ["sibling"]
    with pytest.raises(GraphError, match="forgotten"):
        graph.propose(RULE | {"key": "renamed"})


def _publish(graph, key, **fields):
    with patch("kg.owner.confirm"):
        graph.propose(RULE | {"key": key} | fields)
        return graph.approve(key, graph.review(key)["token"])


def test_dependent_claims_become_stale_on_source_or_target_change(graph):
    source = graph.root / "rule.md"
    source.write_text("initial")
    _publish(graph, "base", source=source.name)
    _publish(graph, "middle", links=["base"])
    _publish(graph, "dependent", links=["middle"])
    source.write_text("changed")
    for key in ("middle", "dependent"):
        assert graph.search(key)[0]["status"] == "stale"
    source.write_text("initial")
    _publish(graph, "base", expected_revision=1, rule="Updated")
    for key in ("middle", "dependent"):
        warning, = graph.search(key)
        assert warning["status"] == "stale"
        assert "rule" not in warning


def test_twelve_stale_seeds_do_not_hide_valid_matching_rule(graph):
    path = graph.root / "policies.md"
    path.write_text("first")
    for i in range(12):
        _publish(graph, f"a{i}", source=path.name)
    _publish(graph, "current")
    path.unlink()
    for query in ("BILL-142", "Скидка"):
        rows = graph.search(query)
        assert rows[0]["key"] == "current"
        assert len(rows) <= 5


def test_link_prior_observation_once_as_history_only(graph):
    test = graph.root / "test_orders.py"
    test.write_text("def test_refund(): pass")
    evidence = graph.run("eligibility", RULE["test"])
    proposal = RULE | {"run_id": evidence["run_id"]}
    for bad in ({"key": "other"}, {"test": "other.py::test_other"}, {"run_id": "missing"}):
        with pytest.raises(GraphError):
            graph.propose(proposal | bad)
    assert graph.status()["pending"] == 0
    first = graph.propose(proposal)
    assert graph.propose(proposal) == first
    with patch("kg.owner.confirm"):
        graph.approve("eligibility", graph.review("eligibility")["token"])
    assert graph.search("BILL-142")[0]["latest_run"] is None
    card, = graph.history("eligibility")
    old, = card["runs"]
    assert not old["current"]
    assert old["run_id"] == evidence["run_id"]
    with pytest.raises(GraphError):
        graph.propose(proposal | {"expected_revision": 1, "scope": "different"})


def test_newer_run_from_sibling_worktree_cannot_hide_local_evidence(graph):
    _publish(graph, "eligibility")
    other = graph.root.parent / "sibling"
    other.mkdir()
    with closing(Graph(graph.home, other)) as sibling:
        for client in (graph, sibling):
            (client.root / "test_orders.py").write_text("def test_refund(): pass")
            client.run("eligibility", RULE["test"])
        current, = [run for run in graph.history("eligibility")[0]["runs"] if run["current"]]
        assert graph.search("eligibility")[0]["latest_run"]["run_id"] == current["run_id"]
        assert sibling.search("eligibility")[0]["latest_run"]["run_id"] != current["run_id"]


def test_revoke_requires_owner_and_never_reactivates_a_previous_version(graph, monkeypatch):
    _publish(graph, "eligibility", valid_from="2025-01-01")
    _publish(graph, "eligibility", valid_from="2026-01-01", rule="Changed", expected_revision=1)
    monkeypatch.setenv("CODEX_THREAD_ID", "synthetic")
    with pytest.raises(ValueError, match="owner operation"):
        graph.revoke("eligibility", "Retired")
    assert graph.search("eligibility")[0]["revision"] == 2
    with patch("kg.owner.confirm"):
        graph.revoke("eligibility", "Retired")
    assert graph.search("eligibility") == []
    assert graph.search("eligibility", at="2025-06-01")[0]["revision"] == 1
    assert graph.history("eligibility")[0]["reason"] == "Retired"


def test_linked_source_changed_while_waiting_for_owner_blocks_approval(graph):
    path = graph.root / "rule.md"
    path.write_text("one")
    _publish(graph, "base", source=path.name)
    graph.propose(RULE | {"links": ["base"]})
    token = graph.review("eligibility")["token"]
    with patch("kg.owner.confirm", side_effect=lambda *args: path.write_text("two")):
        with pytest.raises(GraphError, match="source"):
            graph.approve("eligibility", token)
    assert graph.status()["pending"] == 1
