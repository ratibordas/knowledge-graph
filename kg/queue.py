"""A local journal of bounded, sanitized hook signals. It contains no card content."""
from contextlib import contextmanager, closing
import hashlib
import json
import os
import sqlite3
import time


def digest(*parts):
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()


@contextmanager
def journal(project):
    path = project.home / 'events.sqlite'
    os.close(os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600))
    with closing(sqlite3.connect(path, timeout=.02)) as db:
        version = db.execute('PRAGMA user_version').fetchone()[0]
        if version not in (0, 1):
            raise ValueError('unsupported event journal')
        if not version:
            db.executescript("""
                BEGIN IMMEDIATE;
                CREATE TABLE IF NOT EXISTS events(
                    id TEXT PRIMARY KEY NOT NULL, session TEXT, turn TEXT, event TEXT,
                    expected INTEGER, outcome TEXT, received REAL, processed REAL, replays INTEGER DEFAULT 0
                );
                CREATE INDEX IF NOT EXISTS pending ON events(received) WHERE processed IS NULL;
                CREATE TABLE IF NOT EXISTS turns(
                    turn TEXT PRIMARY KEY NOT NULL, session TEXT, started REAL, expected INTEGER DEFAULT 0,
                    decided INTEGER DEFAULT 0, ended INTEGER DEFAULT 0, interrupted INTEGER DEFAULT 0
                );
                CREATE INDEX IF NOT EXISTS active ON turns(session, started DESC) WHERE ended=0;
                CREATE INDEX IF NOT EXISTS missed ON turns(started) WHERE expected=1 AND decided=0;
                PRAGMA user_version=1;
                COMMIT;
            """)
        yield db


def session_key(project, session):
    return digest(project.project_id, str(project.root), session)


def accept(project, db, event, session, turn, stage, expected=False, outcome=None):
    session = session_key(project, session)
    turn = digest(session, turn)
    event_id = digest(turn, event, stage)
    with db:
        db.execute("""INSERT INTO events(id,session,turn,event,expected,outcome,received)
                    VALUES(?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET replays=replays+1""",
                   (event_id, session, turn, event, expected, outcome, time.time()))
    return event_id


def drain(db):
    with db:
        db.execute('BEGIN IMMEDIATE')
        rows = db.execute("""SELECT id,session,turn,event,expected,received FROM events
                           WHERE processed IS NULL ORDER BY received,rowid LIMIT 20""").fetchall()
        for event_id, session, turn, event, expected, received in rows:
            if event == 'UserPromptSubmit':
                # A new turn without a matching Stop must not silently close the previous task.
                db.execute("""UPDATE turns SET ended=1,interrupted=1
                           WHERE session=? AND turn<>? AND ended=0 AND started<=?""",
                           (session, turn, received))
            if event != 'SessionStart':
                db.execute("""INSERT INTO turns(turn, session, started, expected, ended, interrupted)
                           VALUES(?,?,?,?,?,?) ON CONFLICT(turn) DO UPDATE SET
                           expected=max(expected,excluded.expected), ended=max(ended,excluded.ended),
                           interrupted=max(interrupted,excluded.interrupted)""",
                           (turn, session, received, expected, event in ('Stop', 'Interrupt'),
                            event == 'Interrupt'))
            db.execute('UPDATE events SET processed=? WHERE id=?', (time.time(), event_id))
    return len(rows)


def missed(db):
    return [r[0] for r in db.execute("""SELECT turn FROM turns WHERE expected=1 AND decided=0
                                     AND ended=1 ORDER BY started LIMIT 20""")]


def dismiss(db, turn):
    with db:
        if not db.execute('UPDATE turns SET decided=1 WHERE turn=? AND ended=1', (turn,)).rowcount:
            raise ValueError('unknown finished turn')


def status(db):
    count, since = db.execute('SELECT count(*),min(received) FROM events WHERE processed IS NULL').fetchone()
    last, replays = db.execute('SELECT max(processed),coalesce(sum(replays),0) FROM events').fetchone()
    recent = db.execute("""SELECT outcome FROM events WHERE event='UserPromptSubmit'
                         ORDER BY received DESC LIMIT 1""").fetchone()
    return {
        'lookup': json.loads(recent[0]) if recent and recent[0] else None,
        'tools': dict(db.execute("""SELECT coalesce(outcome,'unknown'),count(*) FROM events
                                   WHERE event='PostToolUse' AND processed IS NOT NULL GROUP BY 1""")),
        'processed': dict(db.execute("""SELECT event,count(*) FROM events
                                       WHERE processed IS NOT NULL GROUP BY event""")),
        'pending': count, 'oldest_seconds': round(time.time() - since, 1) if count else 0,
        'last_recorded': last, 'replays': replays, 'missed': missed(db),
        'interrupted': db.execute('SELECT count(*) FROM turns WHERE interrupted=1').fetchone()[0],
    }


def observe_action(project, *, proposed):
    """An explicit CLI action can only acknowledge an active turn in its own session."""
    session = os.environ.get('CODEX_THREAD_ID') or os.environ.get('CODEX_SESSION_ID')
    if not project.codex or not session:
        return
    # A prompt may start at the workspace root and propose a fix inside a service.
    # Acknowledge only the active turn, never create journals in other repositories.
    for member in [project, *(m for m in project.members if m.project_id != project.project_id)]:
        if not (member.home / 'events.sqlite').is_file():
            continue
        with journal(member) as db, db:
            turn = db.execute("""SELECT turn FROM turns WHERE session=? AND ended=0
                              ORDER BY started DESC LIMIT 1""", (session_key(member, session),)).fetchone()
            if turn and db.execute("""UPDATE turns SET expected=1,decided=max(decided,?)
                                    WHERE turn=? AND ended=0""", (proposed, turn[0])).rowcount:
                return


def lookup(db, event_id, result, revisions):
    # Opaque identifiers cannot bring forgotten card text or its key back from diagnostics.
    value = {'result': result, 'revisions': [digest(key, rev) for key, rev in revisions]}
    with db:
        db.execute('UPDATE events SET outcome=? WHERE id=?', (json.dumps(value), event_id))
