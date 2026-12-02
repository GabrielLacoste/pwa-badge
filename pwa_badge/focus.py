"""The window that has the focus.

Given by the pwa-badge GNOME Shell extension when it answers (X11 and Wayland), otherwise
read with Wnck (X11, or the XWayland windows on Wayland).
"""

from __future__ import annotations

import logging
from collections.abc import Callable

from gi.repository import Gio, GLib, Wnck

from .gnome import FOCUS_INTERFACE, FOCUS_PATH, SHELL_NAME

log = logging.getLogger(__name__)


def default_screen() -> Wnck.Screen | None:
    """The Wnck screen, or None without an X11 display."""
    screen = Wnck.Screen.get_default()
    if screen is not None:
        screen.force_update()
    return screen


class FocusTracker:
    """The class and app ids of the focused window. `on_change` is called when it changes."""

    def __init__(self, bus: Gio.DBusConnection, screen, on_change: Callable[[], None]) -> None:
        self._bus = bus
        self._screen = screen
        self._on_change = on_change
        # Given by the GNOME Shell extension; None until it answers, the focus is then read with Wnck
        self._shell_focus: set[str] | None = None

    @property
    def uses_shell_extension(self) -> bool:
        return self._shell_focus is not None

    def start(self) -> None:
        if self._screen is not None:
            self._screen.connect("active-window-changed", self.on_active_window_changed)
        self._bus.signal_subscribe(SHELL_NAME, FOCUS_INTERFACE, "FocusChanged", FOCUS_PATH, None,
                                   Gio.DBusSignalFlags.NONE, self.on_shell_focus_changed)

    def has_focus(self, window_ids: set[str]) -> bool:
        return bool(self.focused_ids() & window_ids)

    def focused_ids(self) -> set[str]:
        if self._shell_focus is not None:
            return self._shell_focus
        window = self._screen.get_active_window() if self._screen else None
        if window is None:
            return set()
        return {window.get_class_instance_name() or "", window.get_class_group_name() or ""} - {""}

    def ask_shell_focus(self) -> None:
        """GNOME Shell (re)started: ask the extension for the focus."""
        self._bus.call(SHELL_NAME, FOCUS_PATH, FOCUS_INTERFACE, "GetFocus", None, GLib.VariantType("(as)"),
                       Gio.DBusCallFlags.NONE, -1, None, self.on_get_focus)

    def forget_shell_focus(self) -> None:
        """GNOME Shell stopped: back to Wnck until the extension answers again."""
        self._shell_focus = None

    def on_get_focus(self, connection: Gio.DBusConnection, result: Gio.AsyncResult) -> None:
        try:
            self._set_shell_focus(connection.call_finish(result).unpack()[0])
        except GLib.Error as error:
            log.debug("GetFocus failed: %s", error.message)
            if self._shell_focus is None and self._screen is None:
                log.warning("Neither the pwa-badge GNOME Shell extension nor an X11 display: the focus is not "
                            "tracked, the badges are cleared only by a click on a notification")

    def on_shell_focus_changed(self, _connection, _sender, _path, _interface, _signal,
                               parameters: GLib.Variant) -> None:
        self._set_shell_focus(parameters.unpack()[0])

    def on_active_window_changed(self, _screen, _previous) -> None:
        # Wnck also sees the XWayland windows on Wayland: the extension gives every window
        if self._shell_focus is None:
            self._on_change()

    def _set_shell_focus(self, ids: list[str]) -> None:
        if self._shell_focus is None:
            log.info("Focus given by the pwa-badge GNOME Shell extension")
        self._shell_focus = set(ids)
        self._on_change()
