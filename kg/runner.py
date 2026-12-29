"""Explicit, local pytest runs. Only normalized evidence leaves the temporary directory."""
from datetime import datetime, timezone
import hashlib
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import uuid
import xml.etree.ElementTree as ET

from .projects import checked_file


_SKIP = {".git", "__pycache__", ".pytest_cache", ".venv", ".mypy_cache", ".ruff_cache"}
_DATA = {".py", ".pyi", ".toml", ".cfg", ".ini", ".txt", ".md", ".csv", ".json",
         ".jsonl", ".tsv", ".yaml", ".yml", ".rst", ".lock", ".in", ".sql", ".xml"}


def _unreadable(exc):
    raise exc


def fingerprint(root: Path) -> str | None:
    """Small, self-contained checkouts only. Missing inputs invalidate all proof."""
    from importlib.metadata import distributions
    import site

    remaining = 32 * 1024 * 1024
    entries = 2000
    deadline = time.monotonic() + .15
    try:
        root = root.resolve(strict=True)
        packages = sorted((p.name, p.version) for p in distributions(path=site.getsitepackages()))
        digest = hashlib.sha256(repr((root, sys.executable, sys.version, packages)).encode())
        for path, dirs, files, directory in os.fwalk(root, onerror=_unreadable):
            entries -= len(dirs) + len(files)
            if entries < 0 or time.monotonic() > deadline:
                return None
            if Path(path) != root and (".git" in dirs or ".git" in files):
                return None
            dirs[:] = sorted(set(dirs) - _SKIP)
            for name in dirs:
                if not stat.S_ISDIR(os.stat(name, dir_fd=directory, follow_symlinks=False).st_mode):
                    return None
            for name in sorted(files):
                if name in {".git", ".DS_Store"}:
                    continue
                if name.lower().startswith((".env", "secret", "credential")):
                    return None
                if Path(name).suffix.lower() not in _DATA and name not in {
                    ".gitignore", ".python-version", "Makefile", "LICENSE", "Dockerfile", "Pipfile"
                }:
                    return None
                if time.monotonic() > deadline:
                    return None
                fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
                with os.fdopen(fd, "rb") as data:
                    info = os.fstat(fd)
                    if not stat.S_ISREG(info.st_mode) or info.st_size > remaining:
                        return None
                    content = data.read(info.st_size + 1)
                    if len(content) != info.st_size:
                        return None
                remaining -= len(content)
                digest.update(os.fsencode(os.path.relpath(os.path.join(path, name), root)) + b"\0")
                digest.update(hashlib.sha256(content).digest())
        return digest.hexdigest()
    except (OSError, ValueError, TypeError, RecursionError):
        return None


def _outcome(report, run_id, test, code, started):
    if code < 0 or code == 2:
        return "blocked"
    try:
        info = report.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_size > 2_000_000
                or info.st_mtime_ns < started):
            return "unknown"
        xml = report.read_bytes()
        if b"<!DOCTYPE" in xml:
            return "unknown"
        suites = ET.fromstring(xml)
        suite, = suites
        case, = suite
        observed = datetime.fromisoformat(suite.get("timestamp", ""))
        if not started / 1e9 <= observed.timestamp() <= time.time():
            return "unknown"
        path, *classes, name = test.split("::")
        classname = ".".join([path[:-3].replace("/", "."), *classes])
        if (suites.tag != "testsuites" or suite.tag != "testsuite"
                or suite.get("name") != run_id or suite.get("tests") != "1"
                or case.tag != "testcase" or case.get("classname") != classname
                or case.get("name") != name):
            return "unknown"
        counts = tuple(suite.get(key) for key in ("errors", "failures", "skipped"))
        tags = tuple(child.tag for child in case)
        return {
            (0, ("0", "0", "0"), ()): "passed",
            (1, ("0", "1", "0"), ("failure",)): "failed",
            (0, ("0", "0", "1"), ("skipped",)): "skipped",
            (1, ("1", "0", "0"), ("error",)): "blocked",
        }.get((code, counts, tags), "unknown")
    except (OSError, ET.ParseError, ValueError, LookupError, OverflowError):
        return "unknown"


def run(root: Path, key: str, revision: int | None, test: str) -> dict:
    root = root.resolve(strict=True)
    if not isinstance(test, str) or not re.fullmatch(
        r"(?:[\w-]+/)*\w[\w-]*\.py(?:::[A-Za-z_]\w*){1,2}(?:\[[\w.,+-]+\])?", test
    ):
        raise ValueError("expected a relative pytest node ID")
    checked_file(root, test.split("::")[0])
    run_id = uuid.uuid4().hex
    before = fingerprint(root)
    code, outcome = None, "blocked"
    config = ("pytest.toml", ".pytest.toml", "pytest.ini", ".pytest.ini",
              "pyproject.toml", "tox.ini", "setup.cfg")
    with TemporaryDirectory() as folder:
        report = Path(folder) / "report.xml"
        command = [
            sys.executable, "-I", "-B", "-X", f"pycache_prefix={folder}/pycache", "-c",
            "import sys,pytest; sys.path.insert(0, '.'); sys.exit(pytest.main())",
            "-p", "no:cacheprovider", "-o", f"junit_suite_name={run_id}",
            f"--junitxml={report}", "--rootdir=.", "--confcutdir=.",
        ]
        if not any((root / name).is_file() for name in config):
            command.extend(["-c", os.devnull])
        env = {"HOME": folder, "PATH": os.defpath, "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"}
        try:
            started = time.time_ns()
            result = subprocess.run([*command, test], cwd=root, env=env, stdin=subprocess.DEVNULL,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
            code = result.returncode
            outcome = _outcome(report, run_id, test, code, started)
        except (OSError, subprocess.TimeoutExpired):
            pass
    if before is None or before != fingerprint(root):
        before = None
        if outcome in {"passed", "failed"}:
            outcome = "unknown"
    return dict(run_id=run_id, key=key, revision=revision, test=test, outcome=outcome,
                fingerprint=before, worktree=str(root), exit_code=code,
                environment=f"Python {sys.version.split()[0]} ({sys.platform})",
                timestamp=datetime.now(timezone.utc).isoformat())
