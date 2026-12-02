"""The badge counts: what happens to the badges on each notification, click and change of focus."""

from __future__ import annotations

import logging

from .apps import AppCatalog
from .dock import Dock
from .focus import FocusTracker
from .labels import Labeller
from .notification_list import GnomeNotificationList
from .notifications import Notification
from .paths import Paths
from .pwas import Pwa, installed_pwas, known_pwas

log = logging.getLogger(__name__)

MAX_PENDING = 64


class PendingNotifications:
    """Notify calls whose answer (the notification id) has not arrived yet.

    (sender, serial) of the call -> desktop id of its PWA. The oldest are forgotten past `limit`.
    """

    def __init__(self, limit: int = MAX_PENDING) -> None:
        self._limit = limit
        self._calls: dict[tuple[str, int], str] = {}

    def add(self, sender: str, serial: int, desktop_id: str) -> None:
        if len(self._calls) >= self._limit:
            del self._calls[next(iter(self._calls))]
        self._calls[(sender, serial)] = desktop_id

    def pop(self, sender: str, serial: int) -> str | None:
        return self._calls.pop((sender, serial), None)

    def clear(self) -> None:
        self._calls.clear()

    def __len__(self) -> int:
        return len(self._calls)

    def __contains__(self, call: tuple[str, int]) -> bool:
        return call in self._calls


class BadgeService:
    """Counts the notifications of each PWA and shows the count on its dock icon."""

    def __init__(self, paths: Paths, dock: Dock, notification_list: GnomeNotificationList,
                 focus: FocusTracker, close_notifications: bool = True) -> None:
        self._paths = paths
        self._labeller = Labeller(paths)
        self._dock = dock
        self._notification_list = notification_list
        self._focus = focus
        self.close_notifications = close_notifications
        self.pwas: dict[str, Pwa] = {}
        self.pending = PendingNotifications()

    # --- The PWAs ---

    def rescan(self) -> None:
        """Read the PWAs and the config again (a PWA installed later), keeping the counts."""
        self._labeller.apply_all()
        catalog = AppCatalog.load(self._paths.apps_file)
        pwas = known_pwas(installed_pwas(self._paths.applications_dir), catalog)
        for desktop_id, pwa in pwas.items():
            if desktop_id in self.pwas:
                pwa.take_state_of(self.pwas[desktop_id])
        self._clear_removed(pwas)
        self._log_if_changed(pwas)
        self.pwas = pwas
        for pwa in pwas.values():
            self._dock.show_badge(pwa)

    def resend_badges(self) -> None:
        """The dock forgets the badges when it restarts."""
        for pwa in self.pwas.values():
            if pwa.count:
                self._dock.show_badge(pwa)

    def _clear_removed(self, pwas: dict[str, Pwa]) -> None:
        for desktop_id, pwa in self.pwas.items():
            if desktop_id not in pwas and pwa.count:
                pwa.count = 0
                self._dock.show_badge(pwa)

    def _log_if_changed(self, pwas: dict[str, Pwa]) -> None:
        if list(map(repr, pwas.values())) == list(map(repr, self.pwas.values())):
            return
        if pwas:
            log.info("PWAs: %s", ", ".join(map(repr, pwas.values())))
        else:
            log.warning("No PWA of a known web app in %s: waiting for one", self._paths.applications_dir)

    # --- The notifications (NotificationListener) ---

    def on_notify(self, notification: Notification, sender: str = "", serial: int = 0) -> None:
        if notification.is_shell_copy:
            return
        pwa = self._recipient_of(notification)
        if pwa is None:
            log.debug("Notification ignored: sender %r, host %r", notification.sender_names,
                      notification.host[:60])
            return
        if sender:
            self.pending.add(sender, serial, pwa.desktop_id)
        if self._focus.has_focus(pwa.window_ids):
            log.info("Notification for %s, its window has the focus: no badge", pwa)
        elif notification.is_replacement:
            log.info("Notification for %s replaces notification %d: count unchanged", pwa, notification.replaces_id)
        else:
            pwa.count += 1
            log.info("Notification for %s: count %d", pwa, pwa.count)
            self._dock.show_badge(pwa)

    def on_notify_reply(self, destination: str, reply_serial: int, notification_id: int) -> None:
        """The answer to a Notify call: the id of the notification in the GNOME notification list."""
        pwa = self.pwas.get(self.pending.pop(destination, reply_serial) or "")
        if pwa is not None:
            log.debug("Notification %d is from %s", notification_id, pwa)
            pwa.notification_ids.add(notification_id)

    def on_action_invoked(self, notification_id: int) -> None:
        """A click on a notification: the browser shows its PWA, which may not report its focus."""
        pwa = next((p for p in self.pwas.values() if notification_id in p.notification_ids), None)
        if pwa is not None:
            # GNOME Shell removes the clicked notification itself
            pwa.notification_ids.discard(notification_id)
            self._clear(pwa, "notification clicked")

    def on_notification_closed(self, notification_id: int) -> None:
        for pwa in self.pwas.values():
            pwa.notification_ids.discard(notification_id)

    def on_shell_restarted(self) -> None:
        """The notification ids start again from 1 when GNOME Shell restarts."""
        self.pending.clear()
        self._focus.forget_shell_focus()
        for pwa in self.pwas.values():
            pwa.notification_ids.clear()

    def _recipient_of(self, notification: Notification) -> Pwa | None:
        return next((pwa for pwa in self.pwas.values() if pwa.is_recipient_of(notification)), None)

    # --- The focus ---

    def on_focus_changed(self) -> None:
        for pwa in self.pwas.values():
            if (pwa.count or pwa.notification_ids) and self._focus.has_focus(pwa.window_ids):
                self._clear(pwa, "has the focus")

    def _clear(self, pwa: Pwa, reason: str) -> None:
        """Clear the badge of a PWA, and remove its notifications from the GNOME notification list.

        The dock counts them on the icon of the PWA as long as they are in the list.
        """
        if pwa.count:
            log.info("%s %s: badge off", pwa, reason)
            pwa.count = 0
            self._dock.show_badge(pwa)
        if pwa.notification_ids and self.close_notifications:
            log.info("%s: %d notification(s) removed from the list", pwa, len(pwa.notification_ids))
            self._notification_list.close(pwa.notification_ids)
        pwa.notification_ids.clear()
