"""Reading and changing the [Desktop Entry] section of a .desktop file."""

from __future__ import annotations

import configparser
import stat
from pathlib import Path

SECTION = "Desktop Entry"
SECTION_HEADER = f"[{SECTION}]"


def read_desktop_entry(path: Path) -> dict[str, str] | None:
    """The keys of the [Desktop Entry] section of a .desktop file, or None."""
    desktop = configparser.ConfigParser(interpolation=None, strict=False)
    desktop.optionxform = str  # keys are case-sensitive
    try:
        desktop.read(path, encoding="utf-8")
        return dict(desktop[SECTION])
    except (configparser.Error, UnicodeDecodeError, KeyError):
        return None


def set_desktop_entry_keys(path: Path, values: dict[str, str]) -> bool:
    """Set keys of the [Desktop Entry] section, the rest of the file unchanged.

    True when the file changed. Written line by line: configparser would lose the comments.
    """
    lines = path.read_text(encoding="utf-8").split("\n")
    new_lines = _with_keys(lines, values)
    if new_lines == lines:
        return False
    _write_atomically(path, "\n".join(new_lines))
    return True


def _with_keys(lines: list[str], values: dict[str, str]) -> list[str]:
    new_lines: list[str] = []
    section = header_index = None
    found: set[str] = set()
    for index, line in enumerate(lines):
        if line.strip().startswith("["):
            section = line.strip()
            if section == SECTION_HEADER:
                header_index = index
        elif section == SECTION_HEADER and "=" in line:
            key = line.split("=", 1)[0].strip()
            if key in values:
                found.add(key)
                line = f"{key}={values[key]}"
        new_lines.append(line)
    if header_index is not None:
        for key in values.keys() - found:
            new_lines.insert(header_index + 1, f"{key}={values[key]}")
    return new_lines


def _write_atomically(path: Path, text: str) -> None:
    """Never a half-written file for the desktop, and the mode of the file kept."""
    temporary = path.with_name(path.name + ".pwa-badge.tmp")
    temporary.write_text(text, encoding="utf-8")
    temporary.chmod(stat.S_IMODE(path.stat().st_mode))
    temporary.replace(path)
