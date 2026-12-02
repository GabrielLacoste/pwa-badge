"""Labels: a name and/or a letter on the icon of a PWA, kept in the labels file.

The browser rewrites the .desktop file of a PWA when it updates it: the labels are then
applied again by the service.
"""

from __future__ import annotations

import configparser
import logging
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from .desktop_file import read_desktop_entry, set_desktop_entry_keys
from .errors import PwaBadgeError
from .label_icon import LabelIconPainter
from .paths import Paths
from .pwas import InstalledPwa

log = logging.getLogger(__name__)

DEFAULT_LABEL_COLOR = "#2e7d32"
LABEL_OPTIONS = ("name", "letter", "color")
# Unicode categories that would break a line of a .desktop file
FORBIDDEN_CATEGORIES = ("Cc", "Cf", "Zl", "Zp")


def check_label_text(value: str, option: str) -> None:
    """A label is written in a .desktop file: no line break or other control character."""
    if any(unicodedata.category(character) in FORBIDDEN_CATEGORIES for character in value):
        raise PwaBadgeError(f"{option}: line breaks and other control characters are not allowed")


@dataclass(frozen=True)
class LabelRequest:
    """What "pwa-badge label" asks for: the options given on the command line."""

    name: str | None = None
    letter: str | None = None
    color: str | None = None

    def validate(self) -> None:
        if not self.options():
            raise PwaBadgeError("Give --letter, --name and/or --color")
        if self.letter and not 1 <= len(self.letter) <= 2:
            raise PwaBadgeError("--letter: 1 or 2 characters")
        for option, value in self.options().items():
            check_label_text(value, f"--{option}")

    def options(self) -> dict[str, str]:
        return {option: getattr(self, option) for option in LABEL_OPTIONS if getattr(self, option)}


class LabelStore:
    """The labels file: one section per .desktop file."""

    def __init__(self, labels_file: Path) -> None:
        self.path = labels_file

    def read(self) -> configparser.ConfigParser:
        labels = configparser.ConfigParser(interpolation=None)
        try:
            labels.read(self.path, encoding="utf-8")
        except configparser.Error as error:
            log.error("%s ignored: %s", self.path, error)
        return labels

    def write(self, labels: configparser.ConfigParser) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("w", encoding="utf-8") as file:
            labels.write(file)


class Labeller:
    """Puts the labels on the .desktop files of the PWAs, and takes them off."""

    def __init__(self, paths: Paths) -> None:
        self._applications_dir = paths.applications_dir
        self.store = LabelStore(paths.labels_file)
        self._painter = LabelIconPainter(paths.icons_dir, paths.label_icons_dir)

    def letter_of(self, desktop_id: str) -> str:
        return self.store.read().get(desktop_id, "letter", fallback="")

    def label(self, pwa: InstalledPwa, request: LabelRequest) -> configparser.SectionProxy:
        """Keep the label of a PWA and apply it. Its new label is returned."""
        labels = self.store.read()
        if not labels.has_section(pwa.desktop_id):
            labels.add_section(pwa.desktop_id)
        label = labels[pwa.desktop_id]
        self._remember_original(label, pwa)
        label.update(request.options())
        if request.color and "letter" not in label:
            raise PwaBadgeError("--color needs a letter: add --letter")
        self.store.write(labels)
        self.apply_all()
        return label

    def unlabel(self, pwa: InstalledPwa) -> str:
        """Give the PWA back the name and icon of the browser. Its name is returned."""
        labels = self.store.read()
        if not labels.has_section(pwa.desktop_id):
            raise PwaBadgeError(f"{pwa.desktop_id} has no label")
        label = labels[pwa.desktop_id]
        original = {"Name": label.get("original_name", ""), "Icon": label.get("original_icon", "")}
        set_desktop_entry_keys(pwa.path, {key: value for key, value in original.items() if value})
        labels.remove_section(pwa.desktop_id)
        self.store.write(labels)
        self._painter.remove(pwa.stem)
        return original["Name"]

    def apply_all(self) -> None:
        """Give the labelled PWAs their name and icon again (the browser rewrites its .desktop files)."""
        labels = self.store.read()
        for desktop_id in labels.sections():
            self._apply(desktop_id, labels[desktop_id])

    def _remember_original(self, label: configparser.SectionProxy, pwa: InstalledPwa) -> None:
        """What "pwa-badge unlabel" gives back: the values written by the browser."""
        label.setdefault("original_name", pwa.name)
        if pwa.icon and not self._painter.is_painted(pwa.icon):
            label["original_icon"] = pwa.icon

    def _apply(self, desktop_id: str, label: configparser.SectionProxy) -> None:
        path = self._applications_dir / desktop_id
        entry = read_desktop_entry(path) if path.is_file() else None
        if entry is None:
            return
        try:
            for option in LABEL_OPTIONS:
                check_label_text(label.get(option, ""), f"{self.store.path} [{desktop_id}] {option}")
        except PwaBadgeError as error:
            log.error("Label not applied: %s", error)
            return
        values = self._desktop_values(path, entry, label)
        try:
            if set_desktop_entry_keys(path, values):
                log.info("Label applied to %s: %s", desktop_id, ", ".join(f"{k}={v}" for k, v in values.items()))
        except OSError as error:
            log.error("Label of %s not applied: %s", desktop_id, error)

    def _desktop_values(self, path: Path, entry: dict[str, str], label: configparser.SectionProxy) -> dict[str, str]:
        values = {}
        if label.get("name"):
            values["Name"] = label["name"]
        if label.get("letter"):
            icon = self._painter.paint(path.stem, self._icon_source(entry, label), label["letter"],
                                       label.get("color", DEFAULT_LABEL_COLOR))
            if icon:
                values["Icon"] = str(icon)
        return values

    def _icon_source(self, entry: dict[str, str], label: configparser.SectionProxy) -> str:
        """The icon of the browser: the one in the .desktop file, unless it already has a letter."""
        icon = entry.get("Icon", "")
        if not icon or self._painter.is_painted(icon):
            return label.get("original_icon", "")
        return icon
