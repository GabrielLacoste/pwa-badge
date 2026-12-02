"""The service: the main loop that wires the session bus, the focus, the dock and the files together."""

from __future__ import annotations

import logging
from pathlib import Path

from gi.repository import Gio, GLib

from .dock import Dock
from .focus import FocusTracker, default_screen
from .gnome import SHELL_NAME
from .monitor import NotificationMonitor
from .notification_list import GnomeNotificationList
from .paths import Paths
from .service import BadgeService

log = logging.getLogger(__name__)

# The dock forgets the badges when it restarts: they are sent again this often
RESEND_SECONDS = 30
# Wait for the browser to finish writing the .desktop files before reading them again
RESCAN_DELAY_SECONDS = 2


class Daemon:
    def __init__(self, paths: Paths, close_notifications: bool = True) -> None:
        self._paths = paths
        self._loop = GLib.MainLoop()
        self._exit_code = 0
        self._rescan_scheduled = False
        bus = Gio.bus_get_sync(Gio.BusType.SESSION)
        self._bus = bus
        self._focus = FocusTracker(bus, default_screen(), on_change=self._on_focus_changed)
        self._service = BadgeService(paths, Dock(bus), GnomeNotificationList(bus), self._focus,
                                     close_notifications)
        self._monitor = NotificationMonitor(self._service, on_disconnected=self._stop_with_error)
        # Kept: a file monitor stops when it is garbage-collected
        self._file_monitors: list[Gio.FileMonitor] = []

    def run(self) -> int:
        self._focus.start()
        self._service.rescan()
        self._watch_files()
        self._monitor.start()
        Gio.bus_watch_name_on_connection(self._bus, SHELL_NAME, Gio.BusNameWatcherFlags.NONE,
                                         self._on_shell_appeared, self._on_shell_vanished)
        GLib.timeout_add_seconds(RESEND_SECONDS, self._resend_badges)
        self._loop.run()
        return self._exit_code

    def _on_focus_changed(self) -> None:
        self._service.on_focus_changed()

    def _on_shell_appeared(self, _connection, _name, _owner) -> None:
        self._focus.ask_shell_focus()

    def _on_shell_vanished(self, _connection, _name) -> None:
        self._service.on_shell_restarted()

    def _stop_with_error(self, reason: str) -> None:
        log.error("Session bus connection closed%s", f": {reason}" if reason else "")
        self._exit_code = 1
        self._loop.quit()

    def _resend_badges(self) -> bool:
        self._service.resend_badges()
        return GLib.SOURCE_CONTINUE

    # --- The PWAs and the config, read again when they change ---

    def _watch_files(self) -> None:
        self._file_monitors = [self._watch(self._paths.applications_dir, Gio.File.monitor_directory),
                               self._watch(self._paths.apps_file, Gio.File.monitor_file),
                               self._watch(self._paths.labels_file, Gio.File.monitor_file)]

    def _watch(self, path: Path, monitor) -> Gio.FileMonitor:
        file_monitor = monitor(Gio.File.new_for_path(str(path)), Gio.FileMonitorFlags.NONE, None)
        file_monitor.connect("changed", self._on_files_changed)
        return file_monitor

    def _on_files_changed(self, *_args) -> None:
        if not self._rescan_scheduled:
            self._rescan_scheduled = True
            GLib.timeout_add_seconds(RESCAN_DELAY_SECONDS, self._rescan)

    def _rescan(self) -> bool:
        self._rescan_scheduled = False
        self._service.rescan()
        return GLib.SOURCE_REMOVE
