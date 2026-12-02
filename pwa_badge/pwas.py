"""The PWAs installed by the Chromium-based browsers, and the ones of a known web app."""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from .apps import App, AppCatalog
from .desktop_file import read_desktop_entry
from .errors import PwaBadgeError
from .notifications import Notification

log = logging.getLogger(__name__)

# Prefix of the .desktop files of a browser's PWAs -> words found in the app name or the
# desktop-entry hint of that browser's notifications
BROWSERS = {
    "chrome": ("google chrome", "google-chrome"),
    "chromium": ("chromium",),
    "brave": ("brave",),
    "msedge": ("microsoft edge", "microsoft-edge"),
    "vivaldi": ("vivaldi",),
}
# <browser>-<app id>-<profile>.desktop
DESKTOP_FILE_RE = re.compile(r"^(%s)-([a-p]{32})-(.+)\.desktop$" % "|".join(BROWSERS))


@dataclass(frozen=True)
class InstalledPwa:
    """A PWA installed by a browser: its .desktop file and the keys of its [Desktop Entry]."""

    path: Path
    browser: str
    app_id: str
    profile: str
    entry: dict[str, str]

    @classmethod
    def from_path(cls, path: Path) -> InstalledPwa | None:
        """The PWA of a .desktop file, or None when it is not one of a browser's PWAs."""
        match = DESKTOP_FILE_RE.match(path.name)
        if match is None:
            return None
        entry = read_desktop_entry(path)
        if entry is None:
            return None
        return cls(path, *match.groups(), entry)

    @property
    def desktop_id(self) -> str:
        return self.path.name

    @property
    def stem(self) -> str:
        return self.path.stem

    @property
    def name(self) -> str:
        return self.entry.get("Name", "")

    @property
    def icon(self) -> str:
        return self.entry.get("Icon", "")

    @property
    def profile_name(self) -> str:
        return self.profile.replace("_", " ")


def installed_pwas(applications_dir: Path) -> list[InstalledPwa]:
    """Every PWA installed by a Chromium-based browser."""
    candidates = (InstalledPwa.from_path(path) for path in sorted(applications_dir.glob("*.desktop")))
    return [pwa for pwa in candidates if pwa is not None]


@dataclass(eq=False)
class Pwa:
    """An installed PWA of a known web app, with its badge count."""

    installed: InstalledPwa
    app: App
    count: int = 0
    # Ids of its notifications still in the GNOME notification list: closed when it gets the focus
    notification_ids: set[int] = field(default_factory=set)

    @property
    def browser(self) -> str:
        return self.installed.browser

    @property
    def desktop_id(self) -> str:
        return self.installed.desktop_id

    @property
    def name(self) -> str:
        return self.installed.name

    @property
    def window_ids(self) -> set[str]:
        """X11 window class instance, and Wayland app id of a browser running natively."""
        return {f"crx_{self.installed.app_id}", self.installed.stem}

    def is_recipient_of(self, notification: Notification) -> bool:
        """The notification comes from the site of this PWA, in the browser of this PWA."""
        browser_words = BROWSERS[self.browser]
        sent_by_its_browser = any(word in notification.sender_names for word in browser_words)
        return sent_by_its_browser and self.app.matches(notification.host)

    def take_state_of(self, previous: Pwa) -> None:
        """Keep the count and the notifications when the PWAs are read again."""
        self.count = previous.count
        self.notification_ids = previous.notification_ids

    def __repr__(self) -> str:
        return f"{self.name} ({self.browser}, {self.desktop_id})"


def known_pwas(installed: list[InstalledPwa], catalog: AppCatalog) -> dict[str, Pwa]:
    """The installed PWAs of a known web app, keyed by .desktop file."""
    pwas = {}
    for pwa in installed:
        app = catalog.find_by_pwa_name(pwa.name)
        if app is None:
            log.debug("PWA %r (%s) is not a known web app", pwa.name, pwa.desktop_id)
            continue
        pwas[pwa.desktop_id] = Pwa(pwa, app)
    return pwas


# How a command names a PWA, from the most to the least precise
_QUERY_MATCHERS: tuple[Callable[[InstalledPwa, str], bool], ...] = (
    lambda pwa, query: query in (pwa.desktop_id, pwa.stem, pwa.app_id),
    lambda pwa, query: pwa.name.lower() == query.lower(),
    lambda pwa, query: query.lower() in pwa.name.lower(),
)


def find_installed_pwa(pwas: list[InstalledPwa], query: str, browser: str | None = None) -> InstalledPwa:
    """The PWA a command names: its .desktop file, app id, or (part of) its name."""
    candidates = [pwa for pwa in pwas if not browser or pwa.browser == browser]
    for matcher in _QUERY_MATCHERS:
        matches = [pwa for pwa in candidates if matcher(pwa, query)]
        if len(matches) == 1:
            return matches[0]
        if matches:
            raise PwaBadgeError(f"{query!r} names {len(matches)} PWAs, give its .desktop file or --browser:\n"
                                + "\n".join(f"  {pwa.desktop_id}  {pwa.name}" for pwa in matches))
    raise PwaBadgeError(f"No installed PWA named {query!r}: see 'pwa-badge list'")
