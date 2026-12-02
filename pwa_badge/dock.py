"""The badges on the dock icons: the Unity LauncherEntry API.

Read by the Ubuntu Dock, Dash to Dock and the KDE Plasma task manager.
"""

from __future__ import annotations

import re

from gi.repository import Gio, GLib

from .pwas import Pwa

LAUNCHER_PATH_PREFIX = "/com/canonical/unity/launcherentry/pwabadge_"
LAUNCHER_INTERFACE = "com.canonical.Unity.LauncherEntry"


class Dock:
    def __init__(self, bus: Gio.DBusConnection) -> None:
        self._bus = bus

    def show_badge(self, pwa: Pwa) -> None:
        """Show the count of the PWA on its icon, or no badge when it is 0."""
        properties = {"count": GLib.Variant("x", pwa.count),
                      "count-visible": GLib.Variant("b", pwa.count > 0)}
        object_path = LAUNCHER_PATH_PREFIX + re.sub(r"\W", "_", pwa.desktop_id)
        self._bus.emit_signal(None, object_path, LAUNCHER_INTERFACE, "Update",
                              GLib.Variant("(sa{sv})", (f"application://{pwa.desktop_id}", properties)))
