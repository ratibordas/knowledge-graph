"""Project registration. Resolve paths physically before consulting project data."""
from contextlib import closing, contextmanager
from dataclasses import dataclass, replace
import os
from pathlib import Path
import re
import sqlite3
import uuid


def data_home() -> Path:
    return Path(os.environ.get('KG_HOME', '~/.local/share/kg')).expanduser().resolve()


def private_dir(directory: Path) -> None:
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = directory.stat()
    if directory.is_symlink() or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError('KG_HOME and its data directories must be private (0700)')


@dataclass(frozen=True)
class Project:
    project_id: str
    root: Path
    codex: bool
    device: int
    inode: int
    # First entry is the workspace root. Members have no backreferences.
    members: tuple["Project", ...] = ()
    unavailable: int = 0

    @property
    def repo(self):
        return next((m.root.name for m in self.members if m.project_id == self.project_id), None)

    def repositories(self):
        return [(m.root.name, self if m.project_id == self.project_id else m)
                for m in self.members]

    @property
    def home(self) -> Path:
        if uuid.UUID(self.project_id).hex != self.project_id:
            raise ValueError('invalid project identity')
        return data_home() / 'projects' / self.project_id

    def summary(self):
        result = {'project_id': self.project_id, 'root': str(self.root), 'codex': self.codex}
        if self.members:
            result['repo'] = self.repo
            result['workspace'] = {'id': self.members[0].project_id,
                                   'repositories': [m.root.name for m in self.members]}
        return result


def _matches(path, device, inode):
    try:
        stat = Path(path).stat()
    except OSError:
        return False
    return (stat.st_dev, stat.st_ino) == (device, inode)


@contextmanager
def _registry():
    home = data_home()
    private_dir(home)
    private_dir(home / 'projects')
    registry = home / 'registry.sqlite'
    os.close(os.open(registry, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600))
    with closing(sqlite3.connect(registry, timeout=.05)) as db, db:
        db.execute('BEGIN IMMEDIATE')
        db.execute('''CREATE TABLE IF NOT EXISTS copies(
                    root TEXT PRIMARY KEY NOT NULL, project_id TEXT NOT NULL, codex INTEGER NOT NULL,
                    device INTEGER, inode INTEGER)''')
        if 'device' not in {row[1] for row in db.execute('PRAGMA table_info(copies)')}:
            db.execute('ALTER TABLE copies ADD COLUMN device INTEGER')
            db.execute('ALTER TABLE copies ADD COLUMN inode INTEGER')
        db.execute("""CREATE TABLE IF NOT EXISTS workspace_members(
            workspace_id TEXT NOT NULL, project_id TEXT PRIMARY KEY NOT NULL,
            root TEXT UNIQUE NOT NULL)""")
        db.execute("CREATE INDEX IF NOT EXISTS by_workspace ON workspace_members(workspace_id)")
        yield db


def register(root: Path, *, codex=None, move=None, worktree=None) -> Project:
    with _registry() as db:
        return _bind(db, root, codex=codex, move=move, worktree=worktree)


def _git_root(root):
    marker = root / '.git'
    return not marker.is_symlink() and (marker.is_file() or marker.is_dir())


def _bind(db, root, *, codex=None, move=None, worktree=None, workspace_copies=None):
    root = root.resolve(strict=True)
    home = data_home()
    stat = root.stat()
    if not root.is_dir() or home.is_relative_to(root) or root.is_relative_to(home):
        raise ValueError('KG_HOME must be separate from the project')
    copies = (workspace_copies if workspace_copies is not None
              else db.execute('SELECT * FROM copies').fetchall())
    known = any(path == str(root) for path, *_ in copies)
    selected = move or worktree
    if selected is not None and not any(key == selected for _, key, *_ in copies):
        raise ValueError('unknown project ID')
    project_id = selected or uuid.uuid4().hex
    for path, existing, enabled, device, inode in copies:
        parent, child = (Path(path), root) if root.is_relative_to(path) else (root, Path(path))
        if not known and child != parent and child.is_relative_to(parent):
            if workspace_copies is None or not _git_root(child):
                raise ValueError('overlapping project roots')
        if Path(path) == root:
            if selected:
                raise ValueError('root already registered')
            if device is not None and not _matches(root, device, inode):
                raise ValueError('registered project was replaced, move it explicitly')
            project_id = existing
        if existing == project_id and codex is None:
            codex = bool(enabled)
    if move:
        missing = [path for path, key, _, device, inode in copies if key == move and
                   (not os.path.lexists(path) or device is not None and not _matches(path, device, inode))]
        if len(missing) != 1:
            raise ValueError('move requires exactly one absent worktree')
        membership = db.execute('SELECT workspace_id FROM workspace_members WHERE root=?',
                                (missing[0],)).fetchone()
        if membership and (root.name != Path(missing[0]).name
                           or (membership[0] != move and not _git_root(root))):
            raise ValueError('remove this repository from its workspace before renaming it')
        db.execute('DELETE FROM copies WHERE root=?', (missing[0],))
        db.execute('UPDATE workspace_members SET root=? WHERE root=?', (str(root), missing[0]))
    project = Project(project_id, root, bool(codex), stat.st_dev, stat.st_ino)
    private_dir(project.home)
    db.execute('UPDATE copies SET codex=? WHERE project_id=?', (project.codex, project_id))
    db.execute('INSERT OR REPLACE INTO copies VALUES(?,?,?,?,?)',
               (str(root), project_id, project.codex, project.device, project.inode))
    return project


def configure_workspace(paths, *, clear=False):
    """Replace membership atomically. Keep graph files and project IDs in place."""
    root = Path.cwd().resolve()
    if clear:
        if paths:
            raise ValueError('clear does not accept members')
        with _registry() as db:
            deleted = db.execute("""DELETE FROM workspace_members WHERE workspace_id=(
                SELECT project_id FROM copies WHERE root=? AND device=? AND inode=?)""",
                (str(root), root.stat().st_dev, root.stat().st_ino))
            if not deleted.rowcount:
                raise ValueError('run from the registered workspace root')
        return resolve().summary()
    if not 1 <= len(paths) <= 32:
        raise ValueError('specify 1 to 32 repository roots')
    roots = [root, *(Path(path).resolve(strict=True) for path in paths)]
    if any(root.is_relative_to(path) or not _git_root(path) for path in roots[1:]):
        raise ValueError('each member must be a Git root')
    if (len({p.name.casefold() for p in roots}) != len(roots)
            or not all(re.fullmatch(r'[\w][\w.-]{0,79}', p.name) for p in roots)):
        raise ValueError('use distinct repository names containing letters, digits, dot, dash or underscore')
    with _registry() as db:
        copies = db.execute('SELECT * FROM copies').fetchall()
        members = [_bind(db, p, codex=True, workspace_copies=copies) for p in roots]
        workspace = members[0].project_id
        db.execute('DELETE FROM workspace_members WHERE workspace_id=?', (workspace,))
        for member in members:
            if db.execute('SELECT 1 FROM workspace_members WHERE project_id=?',
                          (member.project_id,)).fetchone():
                raise ValueError('repository already belongs to a workspace or duplicates a worktree')
            db.execute('INSERT INTO workspace_members VALUES(?,?,?)',
                       (workspace, member.project_id, str(member.root)))
    return resolve().summary()


def _within(root: Path, directory: Path) -> bool:
    if not directory.is_relative_to(root):
        return False
    while directory != root:
        if os.path.lexists(directory / '.git'):
            return False
        directory = directory.parent
    return True


def checked_file(root: Path, relative: str) -> Path:
    root = root.resolve()
    if not isinstance(relative, str) or Path(relative).is_absolute() or '..' in Path(relative).parts:
        raise ValueError('outside project')
    path = root / relative
    try:
        physical = path.resolve(strict=True)
    except (OSError, RuntimeError):
        raise ValueError('source unavailable') from None
    if not (_within(root, path.parent) and _within(root, physical.parent) and physical.is_file()):
        raise ValueError('outside project')
    return physical


def resolve() -> Project:
    home = data_home()
    registry = home / 'registry.sqlite'
    if not registry.is_file() or registry.is_symlink():
        raise ValueError('project not registered')
    private_dir(home)
    root = Path.cwd().resolve()
    with closing(sqlite3.connect(registry.as_uri() + '?mode=ro', uri=True, timeout=.05)) as db:
        db.execute('BEGIN')
        if 'device' not in {row[1] for row in db.execute('PRAGMA table_info(copies)')}:
            raise ValueError('register the project again to verify the directory')
        roots = [Project(key, Path(path), bool(enabled), device, inode) for path, key, enabled, device, inode
                 in db.execute('SELECT * FROM copies') if root.is_relative_to(path)]
        if not roots:
            raise ValueError('project not registered or ambiguous')
        project = max(roots, key=lambda p: len(p.root.parts))
        if not _within(project.root, root) or (len(roots) > 1 and not _git_root(project.root)):
            raise ValueError('project not registered or ambiguous')
        if not _available(project):
            raise ValueError('project directory changed or unverified')
        if not project.codex or not db.execute(
                "SELECT 1 FROM sqlite_schema WHERE name='workspace_members'").fetchone():
            return project
        return _with_workspace(db, project)


def _available(project):
    if not _matches(project.root, project.device, project.inode) or project.root.resolve() != project.root:
        return False
    if not project.home.is_dir() or project.home.parent.is_symlink():
        return False
    private_dir(project.home)
    return True


def _with_workspace(db, project):
    rows = db.execute("""
        SELECT m.workspace_id,c.project_id,c.root,c.device,c.inode FROM workspace_members m
        JOIN copies c ON c.root=m.root AND c.project_id=m.project_id
        WHERE c.codex=1 AND m.workspace_id=(
            SELECT workspace_id FROM workspace_members WHERE project_id=?)
        ORDER BY m.project_id=m.workspace_id DESC,c.root
    """, (project.project_id,))
    members, unavailable = [], 0
    for workspace, key, path, device, inode in rows:
        member = Project(key, Path(path), True, device, inode)
        if not _available(member) or (key != workspace and not _git_root(member.root)):
            unavailable += 1
            continue
        if not members and key != workspace:
            return project
        members.append(member)
    if not any(m.project_id == project.project_id for m in members):
        return project
    return replace(project, members=tuple(members), unavailable=unavailable)
