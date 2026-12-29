"""Project registration. Resolve paths physically before consulting project data."""
from contextlib import closing
from dataclasses import dataclass
import os
from pathlib import Path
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

    @property
    def home(self) -> Path:
        if uuid.UUID(self.project_id).hex != self.project_id:
            raise ValueError('invalid project identity')
        return data_home() / 'projects' / self.project_id

    def summary(self):
        return {'project_id': self.project_id, 'root': str(self.root), 'codex': self.codex}


def _matches(path, device, inode):
    try:
        stat = Path(path).stat()
    except OSError:
        return False
    return (stat.st_dev, stat.st_ino) == (device, inode)


def register(root: Path, *, codex=None, move=None, worktree=None) -> Project:
    root = root.resolve(strict=True)
    home = data_home()
    stat = root.stat()
    if home.is_relative_to(root) or root.is_relative_to(home):
        raise ValueError('KG_HOME must be separate from the project')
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
        copies = db.execute('SELECT * FROM copies').fetchall()
        selected = move or worktree
        if selected is not None and not any(key == selected for _, key, *_ in copies):
            raise ValueError('unknown project ID')
        project_id = selected or uuid.uuid4().hex
        for path, existing, enabled, device, inode in copies:
            if Path(path) != root and (root.is_relative_to(path) or Path(path).is_relative_to(root)):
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
            db.execute('DELETE FROM copies WHERE root=?', (missing[0],))
        project = Project(project_id, root, bool(codex), stat.st_dev, stat.st_ino)
        private_dir(project.home)
        db.execute('UPDATE copies SET codex=? WHERE project_id=?', (project.codex, project_id))
        db.execute('INSERT OR REPLACE INTO copies VALUES(?,?,?,?,?)',
                   (str(root), project_id, project.codex, project.device, project.inode))
        return project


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
        if 'device' not in {row[1] for row in db.execute('PRAGMA table_info(copies)')}:
            raise ValueError('register the project again to verify the directory')
        roots = [Project(key, Path(path), bool(enabled), device, inode) for path, key, enabled, device, inode
                 in db.execute('SELECT * FROM copies') if root.is_relative_to(path)]
    if len(roots) != 1 or not _within(roots[0].root, root):
        raise ValueError('project not registered or ambiguous')
    project = roots[0]
    if not _matches(project.root, project.device, project.inode):
        raise ValueError('project directory changed or unverified')
    if not project.home.is_dir() or (home / 'projects').is_symlink():
        raise ValueError('project data unavailable')
    private_dir(project.home)
    return project
