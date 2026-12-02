"""The known web apps: which PWA gets the notifications of which hosts."""

from __future__ import annotations

import configparser
import logging
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)

# A PWA whose name contains "name" gets the notifications of "hosts".
# The apps file adds apps or replaces these, with the same format.
DEFAULT_APPS = """
[Microsoft Teams]
name = teams
hosts = teams.cloud.microsoft teams.microsoft.com teams.live.com

[Outlook]
name = outlook
hosts = outlook.office.com outlook.office365.com outlook.live.com outlook.cloud.microsoft

[Gmail]
name = gmail
hosts = mail.google.com

[Google Chat]
name = google chat
hosts = chat.google.com

[Google Calendar]
name = google calendar
hosts = calendar.google.com

[Slack]
name = slack
hosts = app.slack.com

[Discord]
name = discord
hosts = discord.com

[WhatsApp]
name = whatsapp
hosts = web.whatsapp.com

[Messenger]
name = messenger
hosts = www.messenger.com messenger.com

[Telegram]
name = telegram
hosts = web.telegram.org

[Proton Mail]
name = proton mail
hosts = mail.proton.me

[Element]
name = element
hosts = app.element.io
"""


@dataclass(frozen=True)
class App:
    """A known web app: the words in its PWA name and the hosts of its notifications."""

    title: str
    name: str
    hosts: tuple[str, ...]

    @classmethod
    def from_config(cls, title: str, name: str, hosts: str) -> App:
        return cls(title, name.lower(), tuple(hosts.lower().split()))

    def matches(self, host: str) -> bool:
        return any(_is_same_site(host, known) for known in self.hosts)

    def matches_pwa_name(self, pwa_name: str) -> bool:
        return self.name in pwa_name.lower()


def _is_same_site(host: str, known: str) -> bool:
    """The host itself, a subdomain, or the host behind a proxy suffix
    (Defender for Cloud Apps: teams.microsoft.com.mcas.ms)."""
    is_subdomain = host.endswith("." + known)
    is_behind_proxy = host.startswith(known + ".")
    return host == known or is_subdomain or is_behind_proxy


class AppCatalog:
    """The known web apps: the built-in ones, added to or replaced by the apps file."""

    def __init__(self, apps: Iterable[App]) -> None:
        self._apps = list(apps)

    @classmethod
    def load(cls, apps_file: Path) -> AppCatalog:
        config = _read_config(apps_file)
        return cls(app for title in config.sections() if (app := _app_from_section(config[title])))

    def __iter__(self) -> Iterator[App]:
        return iter(self._apps)

    def find_by_pwa_name(self, pwa_name: str) -> App | None:
        return next((app for app in self._apps if app.matches_pwa_name(pwa_name)), None)


def _read_config(apps_file: Path) -> configparser.ConfigParser:
    config = configparser.ConfigParser(interpolation=None)
    config.read_string(DEFAULT_APPS)
    try:
        config.read(apps_file, encoding="utf-8")
    except configparser.Error as error:
        log.error("%s ignored: %s", apps_file, error)
    return config


def _app_from_section(section: configparser.SectionProxy) -> App | None:
    name, hosts = section.get("name", ""), section.get("hosts", "")
    if not (name and hosts):
        log.warning("[%s] ignored: it needs name and hosts", section.name)
        return None
    return App.from_config(section.name, name, hosts)
