"""A desktop notification, as sent with org.freedesktop.Notifications.Notify."""

from __future__ import annotations

import re
from dataclasses import dataclass


def notification_host(body: str) -> str:
    """Host of the site that sent a web notification: the first line of its body."""
    first_line = body.split("\n", 1)[0].strip().lower()
    without_scheme = re.sub(r"^[a-z]+://", "", first_line)
    return re.split(r"[/:\s]", without_scheme, maxsplit=1)[0]


@dataclass(frozen=True)
class Notification:
    app_name: str
    replaces_id: int
    body: str
    hints: dict

    @classmethod
    def from_notify_args(cls, app_name: str, replaces_id: int, _icon: str, _summary: str, body: str,
                         _actions: list, hints: dict, _timeout: int) -> Notification:
        """The arguments of a Notify call, in its order."""
        return cls(app_name, replaces_id, body, hints)

    @property
    def host(self) -> str:
        return notification_host(self.body)

    @property
    def sender_names(self) -> str:
        """The app name and the desktop-entry hint: they name the browser that sent it."""
        return f"{self.app_name} {self.hints.get('desktop-entry', '')}".lower()

    @property
    def is_shell_copy(self) -> bool:
        """GNOME Shell sends the same notification again to its own handler, with this hint."""
        return "x-shell-sender" in self.hints

    @property
    def is_replacement(self) -> bool:
        return bool(self.replaces_id)
