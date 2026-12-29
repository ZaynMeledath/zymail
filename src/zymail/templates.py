import os
import shlex
import subprocess
import tempfile
from pathlib import Path

from .config import Problem


def checked(value: str) -> str:
    if not value.strip() or len(value) > 32000 or "\x00" in value:
        raise Problem("Provide 1–32,000 characters of plain text.")
    return value.strip()


def read(path: Path, *exclude: Path) -> str:
    path = path.expanduser()
    if not path.is_file():
        raise Problem(f"No template at {path}. Use zymail template set FILE.")
    if any(p.exists() and path.samefile(p) for p in exclude):
        raise Problem("The CV cannot be used as an email template.")
    with path.open(encoding="utf-8-sig") as f:
        return checked(f.read(32001))


def edit(value: str) -> str:
    editor = (
        os.getenv("VISUAL")
        or os.getenv("EDITOR")
        or ("notepad" if os.name == "nt" else "vi")
    )
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "zymail.txt"
        path.write_text(value, encoding="utf-8")
        args = [s.strip('"') for s in shlex.split(editor, posix=os.name != "nt")]
        if not args or subprocess.run([*args, str(path)], check=False).returncode:
            raise Problem("Editor failed. Check VISUAL or EDITOR.")
        return read(path)
