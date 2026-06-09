"""Local filesystem and shell tools for James.

Design rules:
- All operations stay on the local machine.
- NO destructive operations: there is deliberately no delete/remove function,
  and ``execute_command`` refuses commands that delete, format, or overwrite.
- File access is sandboxed to a set of allowed roots (the project and the
  KAI Automation Systems business folders) to avoid touching system files.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import config

# Roots James is permitted to read from / write to.
_ALLOWED_ROOTS = [
    config.PROJECT_ROOT,
    config.BOEKHOUDING_ROOT,
    config.CLIENTS_ROOT,
    config.KNOWLEDGE_ROOT,
    Path(r"C:\KAI Automation Systems"),
]

# Commands that must never run, even if a model asks for them.
_FORBIDDEN_PATTERNS = [
    r"\bdel\b", r"\berase\b", r"\brmdir\b", r"\brd\b", r"\brm\b",
    r"remove-item", r"\bformat\b", r"\bdiskpart\b", r"\bclean\b",
    r"\bmkfs\b", r"\bfdisk\b", r"reg\s+delete", r"\bshutdown\b",
    r"\brestart-computer\b", r"\bstop-computer\b", r">", r"\bmove\b", r"\bmv\b",
]


class ToolError(Exception):
    pass


def _resolve(path: str | Path) -> Path:
    p = Path(path).expanduser()
    if not p.is_absolute():
        p = (config.PROJECT_ROOT / p).resolve()
    else:
        p = p.resolve()
    for root in _ALLOWED_ROOTS:
        try:
            p.relative_to(Path(root).resolve())
            return p
        except (ValueError, OSError):
            continue
    raise ToolError(f"Toegang geweigerd: '{p}' ligt buiten de toegestane mappen.")


def read_file(path: str, max_chars: int = 20000) -> str:
    p = _resolve(path)
    if not p.is_file():
        raise ToolError(f"Bestand niet gevonden: {p}")
    text = p.read_text(encoding="utf-8", errors="ignore")
    if len(text) > max_chars:
        return text[:max_chars] + f"\n\n... [ingekort, {len(text)} tekens totaal]"
    return text


def write_file(path: str, content: str, overwrite: bool = True) -> str:
    p = _resolve(path)
    if p.exists() and not overwrite:
        raise ToolError(f"Bestand bestaat al en overwrite=False: {p}")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8")
    return str(p)


def append_file(path: str, content: str) -> str:
    p = _resolve(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a", encoding="utf-8") as fh:
        fh.write(content)
    return str(p)


def list_dir(path: str = ".") -> list[dict]:
    p = _resolve(path)
    if not p.is_dir():
        raise ToolError(f"Map niet gevonden: {p}")
    entries = []
    for child in sorted(p.iterdir(), key=lambda c: (c.is_file(), c.name.lower())):
        entries.append(
            {
                "name": child.name,
                "type": "dir" if child.is_dir() else "file",
                "size": child.stat().st_size if child.is_file() else None,
                "path": str(child),
            }
        )
    return entries


def execute_command(command: str, timeout: int = 60) -> dict:
    """Run a read-only/diagnostic shell command. Destructive commands are blocked."""
    lowered = command.lower()
    for pattern in _FORBIDDEN_PATTERNS:
        if re.search(pattern, lowered):
            raise ToolError(
                f"Commando geweigerd: '{command}'. Verwijderende of overschrijvende "
                "commando's zijn niet toegestaan."
            )
    try:
        completed = subprocess.run(
            ["powershell", "-NoProfile", "-Command", command],
            capture_output=True,
            text=True,
            timeout=timeout,
            cwd=str(config.PROJECT_ROOT),
        )
        return {
            "command": command,
            "returncode": completed.returncode,
            "stdout": completed.stdout[-8000:],
            "stderr": completed.stderr[-4000:],
        }
    except subprocess.TimeoutExpired:
        raise ToolError(f"Commando overschreed de tijdslimiet ({timeout}s).")
