"""The same entry point serves the terminal and local Codex command hooks."""
import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import sys

from . import hooks, owner, projects, queue


def read_input():
    raw = sys.stdin.buffer.read(1024 * 1024 + 1)
    if len(raw) > 1024 * 1024:
        raise ValueError('input too large')
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        raise ValueError('expected JSON object on stdin') from None
    if not isinstance(data, dict):
        raise ValueError('expected JSON object on stdin')
    return data


def diagnostics(project, db):
    # Probe this process only. A local CLI cannot attest to Codex trust or its sandbox.
    db.execute('BEGIN IMMEDIATE')
    db.rollback()
    fts = 'fts5' in {row[0] for row in db.execute('PRAGMA module_list')}
    observed = db.execute("""SELECT 1 FROM events WHERE event='UserPromptSubmit'
                           AND processed IS NOT NULL LIMIT 1""").fetchone()
    return project.summary() | {
        'sqlite_version': sqlite3.sqlite_version, 'fts5': fts, 'event_writer': True,
        'hook_delivery': ('prompt observed' if observed else 'unconfirmed') if project.codex else 'CLI only',
        'hook_trust': 'verify in Codex /hooks', 'sandbox_isolation': 'unverified',
        'owner_confirmation': ('macOS user verification required, untested' if owner.supported()
                               else 'unavailable, drafts only'),
    }


class Version(argparse.Action):
    def __call__(self, parser, namespace, values, option_string=None):
        # Keep distribution metadata off the prompt hook's startup path.
        from importlib.metadata import version
        print('kg ' + version('local-codex-kg'))
        parser.exit()


def dispatch():
    parser = argparse.ArgumentParser(prog='kg')
    parser.add_argument('--version', action=Version, nargs=0, help='show the installed version')
    commands = parser.add_subparsers(dest='command', required=True)
    register = commands.add_parser('register', help='register the current project root')
    access = register.add_mutually_exclusive_group()
    access.add_argument('--codex', action='store_true', default=None, help='allow context delivery to Codex')
    access.add_argument('--private', dest='codex', action='store_false', default=None)
    bind = register.add_mutually_exclusive_group()
    bind.add_argument('--move', metavar='ID')
    bind.add_argument('--worktree', metavar='ID')
    group = commands.add_parser('workspace', help='share verified context across selected repositories')
    action = group.add_mutually_exclusive_group(required=True)
    action.add_argument('--codex', action='store_true', help='enable this root and replace its member list')
    action.add_argument('--clear', action='store_true', help='remove sharing, keeping each local graph')
    group.add_argument('roots', nargs='*', type=Path)
    commands.add_parser('hooks-config')
    commands.add_parser('hook')
    commands.add_parser('status')
    commands.add_parser('upgrade')
    doctor = commands.add_parser('doctor')
    doctor.add_argument('--workspace', action='store_true', help='check the shared repositories read-only')
    doctor.add_argument('--query', help='check for a common verified result in the workspace')
    commands.add_parser('replay', help='process up to 20 pending events')
    commands.add_parser('no-decision').add_argument('turn')
    for name in ('backup', 'restore'):
        commands.add_parser(name).add_argument('path', type=Path)
    for name in ('review', 'approve', 'reject', 'history', 'forget', 'revoke'):
        command = commands.add_parser(name)
        command.add_argument('key')
        if name == 'history':
            command.add_argument('--repo')
        if name in ('reject', 'revoke'):
            command.add_argument('--reason', required=True)
    commands.add_parser('propose', help='read a decision JSON object on stdin')
    run = commands.add_parser('run', help='capture the actual outcome of one pytest node')
    run.add_argument('key')
    run.add_argument('test')
    search = commands.add_parser('search')
    search.add_argument('query')
    search.add_argument('--at')
    search.add_argument('--text', action='store_true', help='disable graph expansion')
    scope = search.add_mutually_exclusive_group()
    scope.add_argument('--local', action='store_true', help='search only the current repository')
    scope.add_argument('--repo', help='filter by repository name from kg status')
    note = commands.add_parser('import')
    note.add_argument('path')
    note.add_argument('--section', required=True)
    note.add_argument('--apply', metavar='PREVIEW_ID')
    for field in ('scope', 'exceptions', 'rationale', 'rule'):
        note.add_argument('--' + field)
    args = parser.parse_args()
    if args.command == 'hooks-config':
        return hooks.configuration()
    if args.command == 'hook':
        try:
            return hooks.handle(read_input())
        except Exception:
            return {'systemMessage': 'KG event not recorded. Check kg status.'}
    if args.command == 'workspace':
        owner.require_owner()
        return projects.configure_workspace(args.roots, clear=args.clear)
    if args.command == 'register':
        owner.require_owner()
        return projects.register(Path.cwd(), codex=args.codex, move=args.move,
                                 worktree=args.worktree).summary()
    project = projects.resolve()
    if not project.codex or args.command not in ('propose', 'run', 'search', 'history', 'status', 'doctor'):
        owner.require_owner()
    if args.command == 'doctor' and args.workspace:
        from . import workspace
        return workspace.doctor(project, args.query)
    if args.command == 'doctor' and args.query is not None:
        raise ValueError('--query requires --workspace')
    if args.command in ('no-decision', 'doctor', 'replay'):
        with queue.journal(project) as db:
            if args.command == 'doctor':
                return diagnostics(project, db)
            if args.command == 'replay':
                return {'drained': queue.drain(db), 'events': queue.status(db)}
            queue.dismiss(db, args.turn)
            return {'dismissed': True}
    from . import workspace
    from .core import Graph
    if args.command == 'search':
        return workspace.search(project, args.query, at=args.at, expand=not args.text,
                                local=args.local, repo=args.repo)
    target = workspace.repository(project, args.repo) if args.command == 'history' else project
    if target != project and not (target.home / 'graph.sqlite').exists():
        return []
    with closing(Graph(target.home, target.root, project=target, read_only=target != project,
                       upgrade=args.command == 'upgrade')) as graph:
        if args.command == 'upgrade':
            return graph.status()
        if args.command == 'backup':
            return graph.backup(args.path)
        if args.command == 'restore':
            return graph.restore(args.path)
        if args.command == 'revoke':
            return graph.revoke(args.key, args.reason)
        if args.command == 'forget':
            from .cards import check_key
            check_key(args.key)
            return graph.forget(args.key)
        if args.command == 'import':
            from .notes import selected_note
            return selected_note(graph, args)
        if args.command == 'status':
            with queue.journal(project) as db:
                events = queue.status(db)
            return workspace.status(project, graph.status()) | {'events': events}
        if args.command in ('propose', 'run'):
            if args.command == 'propose':
                card = graph.propose(read_input())
            else:
                card = graph.run(args.key, args.test)
            try:
                queue.observe_action(project, proposed=args.command == 'propose')
            except (OSError, ValueError, sqlite3.Error):
                card['warning'] = 'saved, could not mark turn'
            if project.members:
                card['repo'] = project.repo
            return card
        if args.command == 'history':
            history = graph.history(args.key, latest_only=owner.agent())
            if project.members and projects.resolve() != project:
                raise ValueError('workspace changed during lookup')
            if project.members:
                return [card | {'repo': args.repo or project.repo} for card in history]
            return history
        if args.command in ('review', 'approve', 'reject'):
            preview = graph.review(args.key)
            token = preview.pop('token')
            if args.command == 'review':
                result = preview
            elif args.command == 'reject':
                result = graph.reject(args.key, token, args.reason)
            else:
                result = graph.approve(args.key, token)
            if project.members:
                result['repo'] = project.repo
            return result


def main():
    os.umask(0o077)
    try:
        result = dispatch()
        failed = isinstance(result, dict) and result.get('ok') is False
        print(json.dumps(result, ensure_ascii=False), file=sys.stderr if failed else sys.stdout)
        return int(failed)
    except (ValueError, OSError, sqlite3.Error) as exc:
        print(json.dumps({'error': str(exc)}), file=sys.stderr)
        return 1
