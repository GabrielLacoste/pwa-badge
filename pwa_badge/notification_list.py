"""The GNOME notification list: the dock counts its notifications on the icon of their app."""

from __future__ import annotations

import logging
from collections.abc import Iterable

from gi.repository import Gio, GLib

from .gnome import NOTIFICATIONS_INTERFACE, NOTIFICATIONS_PATH, SHELL_NAME

log = logging.getLogger(__name__)


class GnomeNotificationList:
    def __init__(self, bus: Gio.DBusConnection) -> None:
        self._bus = bus

    def close(self, notification_ids: Iterable[int]) -> None:
        """Remove notifications from the list, as a click on them does."""
        for notification_id in sorted(notification_ids):
            self._bus.call(SHELL_NAME, NOTIFICATIONS_PATH, NOTIFICATIONS_INTERFACE, "CloseNotification",
                           GLib.Variant("(u)", (notification_id,)), None, Gio.DBusCallFlags.NONE, -1, None,
                           self.on_closed)

    @staticmethod
    def on_closed(connection: Gio.DBusConnection, result: Gio.AsyncResult) -> None:
        try:
            connection.call_finish(result)
        except GLib.Error as error:
            # Not GNOME Shell, or the notification is already gone
            log.debug("CloseNotification failed: %s", error.message)
