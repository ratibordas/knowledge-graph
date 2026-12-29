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


def dispatch():
    parser = argparse.ArgumentParser(prog='kg')
    commands = parser.add_subparsers(dest='command', required=True)
    register = commands.add_parser('register', help='register the current project root')
    access = register.add_mutually_exclusive_group()
    access.add_argument('--codex', action='store_true', default=None, help='allow context delivery to Codex')
    access.add_argument('--private', dest='codex', action='store_false', default=None)
    bind = register.add_mutually_exclusive_group()
    bind.add_argument('--move', metavar='ID')
    bind.add_argument('--worktree', metavar='ID')
    commands.add_parser('hooks-config')
    commands.add_parser('hook')
    commands.add_parser('status')
    commands.add_parser('doctor')
    commands.add_parser('replay', help='process up to 20 pending events')
    commands.add_parser('no-decision').add_argument('turn')
    for name in ('backup', 'restore'):
        commands.add_parser(name).add_argument('path', type=Path)
    for name in ('review', 'approve', 'reject', 'history', 'forget'):
        command = commands.add_parser(name)
        command.add_argument('key')
        if name == 'reject':
            command.add_argument('--reason', required=True)
    commands.add_parser('propose', help='read a decision JSON object on stdin')
    run = commands.add_parser('run', help='capture the actual outcome of one pytest node')
    run.add_argument('key')
    run.add_argument('test')
    search = commands.add_parser('search')
    search.add_argument('query')
    search.add_argument('--at')
    search.add_argument('--text', action='store_true', help='disable graph expansion')
    note = commands.add_parser('import')
    note.add_argument('path')
    note.add_argument('--section', required=True)
    note.add_argument('--apply', metavar='PREVIEW_ID')
    for field in ('scope', 'exceptions', 'rationale'):
        note.add_argument('--' + field)
    args = parser.parse_args()
    if args.command == 'hooks-config':
        return hooks.configuration()
    if args.command == 'hook':
        try:
            return hooks.handle(read_input())
        except Exception:
            return {'systemMessage': 'KG event not recorded. Check kg status.'}
    if args.command == 'register':
        owner.require_owner()
        return projects.register(Path.cwd(), codex=args.codex, move=args.move,
                                 worktree=args.worktree).summary()
    project = projects.resolve()
    if not project.codex or args.command not in ('propose', 'run', 'search', 'history', 'status', 'doctor'):
        owner.require_owner()
    if args.command in ('no-decision', 'doctor', 'replay'):
        with queue.journal(project) as db:
            if args.command == 'doctor':
                return diagnostics(project, db)
            if args.command == 'replay':
                return {'drained': queue.drain(db), 'events': queue.status(db)}
            queue.dismiss(db, args.turn)
            return {'dismissed': True}
    from .core import Graph
    with closing(Graph(project.home, project.root)) as graph:
        if args.command == 'backup':
            return graph.backup(args.path)
        if args.command == 'restore':
            return graph.restore(args.path)
        if args.command == 'forget':
            from .cards import check_key
            check_key(args.key)
            return graph.forget(args.key)
        if args.command == 'import':
            from .notes import selected_note
            return selected_note(graph, args)
        if args.command == 'status':
            with queue.journal(project) as db:
                return project.summary() | graph.status() | {'events': queue.status(db)}
        if args.command in ('propose', 'run'):
            if args.command == 'propose':
                card = graph.propose(read_input())
            else:
                from .runner import run
                revision = graph.run_revision(args.key, args.test)
                evidence = run(project.root, args.key, revision, args.test)
                if projects.resolve() != project:
                    raise ValueError('access changed during run')
                card = graph.record_run(evidence)
            try:
                queue.observe_action(project, proposed=args.command == 'propose')
            except (OSError, sqlite3.Error):
                card['warning'] = 'saved, could not mark turn'
            return card
        if args.command == 'search':
            return graph.search(args.query, at=args.at, expand=not args.text)
        if args.command == 'history':
            history = graph.history(args.key)
            if owner.agent():
                return [{'revision': card['revision']} for card in history[:1] if card['revision']]
            return history
        if args.command in ('review', 'approve', 'reject'):
            preview = graph.review(args.key)
            token = preview.pop('token')
            if args.command == 'review':
                return preview
            owner.confirm(f'KG {args.command} {args.key} in {project.root}', preview)
            if projects.resolve() != project:
                raise ValueError('project changed')
            if args.command == 'reject':
                return graph.reject(args.key, token, args.reason)
            return graph.approve(args.key, token)


def main():
    os.umask(0o077)
    try:
        print(json.dumps(dispatch(), ensure_ascii=False))
    except (ValueError, OSError, sqlite3.Error) as exc:
        print(json.dumps({'error': str(exc)}), file=sys.stderr)
        return 1
    return 0
