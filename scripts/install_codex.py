"""Link one local installation, without enrolling any project or installing hooks."""
import os
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
START = "<!-- local-kg:start -->"
END = "<!-- local-kg:end -->"
TEMPLATE = ROOT / "examples/AGENTS.md"
INSTRUCTIONS = f"{START}\n{TEMPLATE.read_text().strip()}\n{END}\n"


def install(home, codex):
    instructions = codex / "AGENTS.md"
    if instructions.is_symlink():
        raise ValueError(f"Refusing to edit a symlink: {instructions}")
    old = instructions.read_text() if instructions.exists() else ""
    if (START in old or END in old) and INSTRUCTIONS.strip() not in old:
        raise ValueError(f"Review the existing local-kg block in {instructions}")
    links = {
        home / ".local/bin/kg": ROOT / ".venv/bin/kg",
        codex / "skills/local-kg": ROOT / "skills/local-kg",
    }
    for link, target in links.items():
        if not target.exists():
            raise ValueError(f"Missing {target}. Run make install from the checkout.")
        if os.path.lexists(link) and not (link.is_symlink() and link.resolve() == target):
            raise ValueError(f"Refusing to replace {link}")
    for link, target in links.items():
        if not link.is_symlink():
            link.parent.mkdir(parents=True, exist_ok=True)
            link.symlink_to(target)
    if START not in old:
        with instructions.open("a") as out:
            out.write(("\n\n" if old else "") + INSTRUCTIONS)


if __name__ == "__main__":
    os.umask(0o077)
    home = Path.home()
    codex = Path(os.environ.get("CODEX_HOME") or home / ".codex").expanduser()
    try:
        install(home, codex)
    except (OSError, ValueError) as error:
        raise SystemExit(str(error))
    print(f"Installed kg and local-kg. Instructions: {codex / 'AGENTS.md'}")
    print(f"From a trusted project in your own terminal, run {home / '.local/bin/kg'} register --codex")
