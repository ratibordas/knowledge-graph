"""Locate an unambiguous method in the current small Python worktree without importing it."""
import ast
import hashlib
import os
from pathlib import Path
import time

from .projects import checked_file


def _definitions(tree, prefix=''):
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            yield prefix + node.name, node.lineno
        elif isinstance(node, ast.ClassDef):
            yield from _definitions(node, prefix + node.name + '.')


def observe(root: Path, method: str) -> dict | None:
    if not method or not all(part.isidentifier() for part in method.split('.')):
        return None
    found = None
    remaining = 2_000_000
    entries = 2000
    deadline = time.monotonic() + .04

    def unreadable(error):
        raise error

    try:
        for folder, dirs, files in os.walk(root, onerror=unreadable):
            if Path(folder) != root and ('.git' in dirs or '.git' in files):
                dirs.clear()
                continue
            entries -= len(dirs) + len(files)
            if entries < 0 or time.monotonic() > deadline:
                return None
            dirs[:] = [d for d in dirs if not d.startswith('.') and d not in
                       ('__pycache__', 'venv', 'node_modules', 'build', 'dist')]
            for name in files:
                if not name.endswith('.py') or name.startswith('.'):
                    continue
                relative = str((Path(folder) / name).relative_to(root))
                path = checked_file(root, relative)
                if time.monotonic() > deadline:
                    return None
                with path.open('rb') as stream:
                    source = stream.read(min(remaining, 512_000) + 1)
                if len(source) > min(remaining, 512_000):
                    return None
                remaining -= len(source)
                for symbol, line in _definitions(ast.parse(source)):
                    qualified = relative[:-3].replace('/', '.') + '.' + symbol
                    if qualified == method or qualified.endswith('.' + method):
                        if found:
                            return None
                        found = {'path': relative, 'symbol': symbol, 'line': line,
                                 'sha256': hashlib.sha256(source).hexdigest()}
    except (OSError, ValueError, SyntaxError, RecursionError, LookupError):
        return None
    return found
