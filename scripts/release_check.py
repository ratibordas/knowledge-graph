"""Exercise the release file set and installed wheel without changing the user's setup."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import tomllib


ROOT = Path(__file__).resolve().parents[1]


def snapshot(dest):
    names = subprocess.check_output(["git", "ls-files", "--cached", "-z"], cwd=ROOT)
    for name in os.fsdecode(names).split("\0"):
        if not name:
            continue
        source = ROOT / name
        if source.is_symlink() or not source.is_file():
            raise SystemExit(f"Unexpected release file {name}")
        (dest / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, dest / name)
    subprocess.run(["gitleaks", "dir", "--redact", "--no-banner", str(dest)], check=True)
    subprocess.run(["gitleaks", "git", "--redact", "--no-banner", "--log-opts=--all", "."],
                   check=True, cwd=ROOT)


def verify(base):
    source, home = base / "source", base / "home"
    home.mkdir(mode=0o700)
    snapshot(source)
    env = dict(HOME=str(home), CODEX_HOME=str(home / ".codex"), KG_HOME=str(home / "kgdata"),
               PATH=os.environ["PATH"], PIP_DISABLE_PIP_VERSION_CHECK="1", PYTHONDONTWRITEBYTECODE="1")
    python = source / ".venv/bin/python"
    version = tomllib.loads((source / "pyproject.toml").read_text())["project"]["version"]

    def run(*args, cwd=source, capture=False):
        return subprocess.run(args, cwd=cwd, check=True, text=True, env=env,
                              stdout=subprocess.PIPE if capture else None).stdout

    run(sys.executable, "-I", "-m", "venv", ".venv")
    run(python, "-I", "-m", "pip", "install", "-q", ".[dev]")
    run(python, "-I", "-m", "pip", "check")
    run(source / ".venv/bin/ruff", "check", ".")
    run(python, "-I", "-c", "import kg.cli, kg.workspace, kg.setup_hooks", cwd=home)
    installer = source / "scripts/install_codex.py"
    run(python, "-I", installer, cwd=home)
    installed = home / ".local/bin/kg"
    assert run(installed, "--version", cwd=home, capture=True).strip() == f"kg {version}"
    skill = home / ".codex/skills/local-kg/scripts/kg"
    assert run(skill, "probe", cwd=home, capture=True).strip() == "disabled"
    instructions = home / ".codex/AGENTS.md"
    current = instructions.read_text()
    previous = (source / "tests/fixtures/agents-v0.1.md").read_text()
    prefix, suffix = "# Existing settings\n", "\n# Other settings\n"
    instructions.write_text(prefix + "<!-- local-kg:start -->\n" + previous +
                            "<!-- local-kg:end -->\n" + suffix)
    run(python, "-I", installer, cwd=home)
    assert instructions.read_text() == prefix + current + suffix
    assert not Path(env["KG_HOME"]).exists()
    run("make", "check")
    print(f"Local KG {version} passed release checks.")


if __name__ == "__main__":
    with TemporaryDirectory(prefix="kg-release-") as directory:
        verify(Path(directory).resolve())
