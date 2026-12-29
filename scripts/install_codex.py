"""Link one local installation, without enrolling any project or installing hooks."""
import hashlib
import os
from pathlib import Path
from tempfile import NamedTemporaryFile


ROOT = Path(__file__).resolve().parents[1]
START = "<!-- local-kg:start -->"
END = "<!-- local-kg:end -->"
TEMPLATE = ROOT / "examples/AGENTS.md"
INSTRUCTIONS = f"{START}\n{TEMPLATE.read_text().strip()}\n{END}\n"
# SHA-256 of the unmodified v0.1.0 template inside the markers.
LEGACY = "0ff36e6727c7005e105ee5a618ff525a079e590ab6f4160b7107f813821e4608"


def update_block(original):
    if START not in original and END not in original:
        eol = "\r\n" if "\r\n" in original else "\n"
        return original + (eol * 2 if original else "") + INSTRUCTIONS.replace("\n", eol)
    if original.count(START) == original.count(END) == 1:
        before, _, rest = original.partition(START)
        block, end, after = rest.partition(END)
        content = block.replace("\r\n", "\n")
        if end and START + content + END == INSTRUCTIONS.rstrip("\n"):
            return original
        if (end and content.startswith("\n") and content.endswith("\n")
                and hashlib.sha256(content[1:-1].encode()).hexdigest() == LEGACY):
            eol = "\r\n" if block.startswith("\r\n") else "\n"
            return before + INSTRUCTIONS.rstrip("\n").replace("\n", eol) + after
    raise ValueError("Review the existing local-kg block in AGENTS.md. Local changes preserved.")


def write_instructions(path, original, replacement):
    with NamedTemporaryFile(dir=path.parent, delete=False) as file:
        temporary = Path(file.name)
        try:
            file.write(replacement.encode())
            file.flush()
            if original is None:
                os.link(temporary, path)
            else:
                if path.is_symlink() or path.read_bytes() != original:
                    raise ValueError("AGENTS.md changed during installation. Retry after review.")
                temporary.chmod(path.stat().st_mode & 0o777)
                os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def install(home, codex):
    instructions = codex / "AGENTS.md"
    if instructions.is_symlink():
        raise ValueError(f"Refusing to edit a symlink: {instructions}")
    original = instructions.read_bytes() if instructions.exists() else None
    old = (original or b"").decode()
    updated = update_block(old)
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
    if updated != old:
        write_instructions(instructions, original, updated)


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
