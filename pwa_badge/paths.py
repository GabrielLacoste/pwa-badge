"""Where pwa-badge reads and writes its files (XDG base directories)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def _xdg_dir(variable: str, default: Path) -> Path:
    return Path(os.environ.get(variable) or default)


@dataclass(frozen=True)
class Paths:
    applications_dir: Path
    icons_dir: Path
    config_dir: Path

    @classmethod
    def from_environment(cls) -> Paths:
        data_home = _xdg_dir("XDG_DATA_HOME", Path.home() / ".local" / "share")
        config_home = _xdg_dir("XDG_CONFIG_HOME", Path.home() / ".config")
        return cls(data_home / "applications", data_home / "icons", config_home / "pwa-badge")

    @classmethod
    def under(cls, root: Path) -> Paths:
        """Every directory under one root: for the tests."""
        return cls(root / "applications", root / "icons", root / "config")

    @property
    def apps_file(self) -> Path:
        """The web apps added by the user to the built-in ones."""
        return self.config_dir / "apps.ini"

    @property
    def labels_file(self) -> Path:
        return self.config_dir / "labels.ini"

    @property
    def label_icons_dir(self) -> Path:
        """The icons with a letter, made by pwa-badge."""
        return self.icons_dir / "pwa-badge"
