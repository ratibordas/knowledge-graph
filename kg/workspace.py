"""Read a bounded set of owner-selected graphs without copying their records."""
from contextlib import closing, contextmanager, ExitStack
import os
import sqlite3

from . import projects, retrieval
from .core import Graph, GraphError, _instant, _now


def repository(project, name):
    if name is None:
        return project
    for label, member in project.repositories():
        if name == label:
            return member
    raise GraphError("repository is not available in this workspace")


@contextmanager
def _reader(member):
    # Opening an empty member for lookup must not create a graph.
    if not os.path.lexists(member.home / 'graph.sqlite'):
        if os.path.lexists(member.home / 'exclusions.sqlite'):
            raise GraphError("missing repository graph")
        yield None
        return
    with closing(Graph(member.home, member.root, read_only=True)) as graph, graph.db:
        graph.db.execute('BEGIN')
        if graph._behind():
            raise GraphError("repository requires local recovery")
        yield graph


def status(project, current):
    result = project.summary() | current
    if project.members:
        summaries = {}
        for name, member in project.repositories():
            if member == project:
                counts = {k: current[k] for k in ('approved', 'pending', 'runs')}
            else:
                try:
                    with _reader(member) as graph:
                        counts = graph.counts() if graph else dict(approved=0, pending=0, runs=0)
                except (OSError, ValueError, sqlite3.Error):
                    counts = {'unavailable': True}
            summaries[name] = {'root': str(member.root), **counts}
        if projects.resolve() != project:
            raise GraphError("workspace changed during lookup")
        result['workspace']['summaries'] = summaries
    return result


def _ranked(groups, local):
    priorities = {'exact': 0, 'fts': 1, 'related': 2, 'linked': 3}
    if any(c['matched_by'] == 'exact' and c['status'] == 'verified'
           for cards in groups.values() for c in cards):
        # A concrete method or ticket and its business context outrank loose words.
        priorities.update(related=1, fts=2)
    ranked = []
    for name, cards in groups.items():
        for offset, card in enumerate(cards):
            rank = priorities[card['matched_by']] if card['status'] == 'verified' else 4
            ranked.append(((rank, offset, name != local), card))
    return [card for _, card in sorted(ranked, key=lambda pair: pair[0])]


def _expand(graphs, groups, instant, local):
    # Up to two hops, e.g. API method -> task -> feature -> UI.
    # Match typed business identifiers, never a coincidental method/test name.
    seen = set()
    frontier = _ranked(groups, local)[:5]
    for _ in range(2):
        topics = list(dict.fromkeys(
            (field, c[field].casefold()) for c in frontier
            for field in ('task', 'feature') if c.get(field)))
        topics = [t for t in topics if t not in seen]
        if not topics:
            return
        seen.update(topics)
        added = []
        for name, graph in graphs.items():
            found = {c['key'] for c in groups[name]}
            for card in graph.candidates('', at=instant, topics=topics, expand=False):
                if card['key'] not in found:
                    card['repo'] = name
                    groups[name].append(card)
                    added.append(card)
        _conflicts(graphs, added, instant)
        frontier = added[:36]


def _conflicts(graphs, cards, instant):
    conditions = {}
    for card in cards:
        if card.get('condition'):
            key = retrieval._normalize(card['scope'], card['condition'])
            conditions.setdefault(key, []).append(card)
    if not conditions:
        return
    results = {}
    for graph in graphs.values():
        for condition in retrieval.conflicting_conditions(graph.db, conditions, instant, results):
            for card in conditions[condition]:
                warning = {k: card[k] for k in ('key', 'revision', 'repo', 'matched_by')}
                card.clear()
                card.update(warning, status='conflicted')


def _candidates(graphs, query, instant, expand, selected=None):
    groups = {name: [card | {'repo': name} for card in
                     graph.candidates(query, at=instant, expand=expand)]
              for name, graph in graphs.items() if selected is None or name == selected}
    _conflicts(graphs, [c for rows in groups.values() for c in rows], instant)
    return groups


def doctor(project, query):
    """Check each store once and compare direct hits using each member's ranking."""
    if not project.members:
        raise GraphError("no active workspace in this directory")
    if query is not None and not query.strip():
        raise GraphError("expected a non-empty query")
    report = {'ok': not project.unavailable, 'workspace_id': project.members[0].project_id,
              'repo': project.repo, 'unavailable': project.unavailable, 'repositories': {}}
    with ExitStack() as stack:
        graphs = {}
        for name, member in project.repositories():
            try:
                graph = stack.enter_context(_reader(member))
                if graph is None:
                    report['repositories'][name] = {'storage': 'empty'}
                    continue
                for db in ('main', 'ledger'):
                    if graph.db.execute(f'PRAGMA {db}.quick_check(1)').fetchone()[0] != 'ok':
                        raise GraphError("integrity check failed")
                report['repositories'][name] = {'storage': 'ok', **graph.counts()}
                graphs[name] = graph
            except (OSError, ValueError, sqlite3.Error):
                report['repositories'][name] = {'storage': 'unavailable'}
                report['ok'] = False
        if report['ok'] and query is not None:
            groups = _candidates(graphs, query, _now(), False)
            visible = [{(c['repo'], c['key'], c['revision']) for c in _ranked(groups, name)[:5]
                        if c['status'] == 'verified'} for name in report['repositories']]
            common = set.intersection(*visible)
            report['common_matches'] = [dict(repo=r, key=k, revision=v) for r, k, v in sorted(common)]
            report['ok'] = bool(common)
    if projects.resolve() != project:
        raise GraphError("workspace changed during diagnostics")
    return report


def search(project, query, *, at=None, expand=True, repo=None, local=False):
    if not project.members:
        repository(project, repo)
        with closing(Graph(project.home, project.root, project=project)) as graph:
            return graph.search(query, at=at, expand=expand)

    selected = project.repo if local else repo
    repository(project, selected)
    instant = _instant(at) if at is not None else _now()
    with ExitStack() as stack:
        graphs = {}
        for name, member in project.repositories():
            graph = stack.enter_context(_reader(member))
            if graph:
                graphs[name] = graph
        groups = _candidates(graphs, query, instant, expand, selected)
        if expand and selected is None:
            _expand(graphs, groups, instant, project.repo)
        cards = _ranked(groups, project.repo)[:5]
        for name in {c['repo'] for c in cards}:
            graphs[name].details([c for c in cards if c['repo'] == name])
    if projects.resolve() != project:
        raise GraphError("workspace changed during search")
    return cards
