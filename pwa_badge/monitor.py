"""The Notify calls, their answers and the signals of the notification server on the session bus.

Seen with a D-Bus monitor connection (org.freedesktop.DBus.Monitoring.BecomeMonitor) and
handed to a NotificationListener in the main loop.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Protocol

from gi.repository import Gio, GLib

from .gnome import NOTIFICATIONS_INTERFACE, NOTIFY_SIGNATURE
from .notifications import Notification


NOTIFY_RULE = "type='method_call',interface='org.freedesktop.Notifications',member='Notify'"
# The answers of the notification server: the answer to Notify is the id of the notification
REPLY_RULE = "type='method_return',sender='org.freedesktop.Notifications'"
NOTIFY_REPLY_SIGNATURE = "(u)"
# A click on a notification (ActionInvoked) and the end of a notification (NotificationClosed)
SIGNAL_RULE = "type='signal',interface='org.freedesktop.Notifications'"
NOTIFICATION_SIGNALS = {"ActionInvoked": "(us)", "NotificationClosed": "(uu)"}


class NotificationListener(Protocol):
    def on_notify(self, notification: Notification, sender: str, serial: int) -> None: ...

    def on_notify_reply(self, destination: str, reply_serial: int, notification_id: int) -> None: ...

    def on_action_invoked(self, notification_id: int) -> None: ...

    def on_notification_closed(self, notification_id: int) -> None: ...


class NotificationMonitor:
    def __init__(self, listener: NotificationListener, on_disconnected: Callable[[str], None]) -> None:
        self._listener = listener
        self._on_disconnected = on_disconnected
        self._connection: Gio.DBusConnection | None = None
        self._filters = {
            Gio.DBusMessageType.SIGNAL: self._filter_signal,
            Gio.DBusMessageType.METHOD_RETURN: self._filter_reply,
            Gio.DBusMessageType.METHOD_CALL: self._filter_call,
        }
        self._signal_handlers = {
            "ActionInvoked": listener.on_action_invoked,
            "NotificationClosed": listener.on_notification_closed,
        }

    def start(self) -> None:
        """Become a monitor, on a private connection: a monitor can no longer send anything."""
        address = Gio.dbus_address_get_for_bus_sync(Gio.BusType.SESSION, None)
        self._connection = Gio.DBusConnection.new_for_address_sync(
            address,
            Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION,
            None, None)
        self._connection.add_filter(self.filter)
        self._connection.connect("closed", self.on_closed)
        self._connection.call_sync(
            "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus.Monitoring", "BecomeMonitor",
            GLib.Variant("(asu)", ([NOTIFY_RULE, REPLY_RULE, SIGNAL_RULE], 0)), None, Gio.DBusCallFlags.NONE, -1,
            None)

    def filter(self, connection: Gio.DBusConnection | None, message: Gio.DBusMessage,
               incoming: bool) -> Gio.DBusMessage | None:
        """Every message of the monitor connection, in the GDBus worker thread.

        The Notify calls, the answers and the signals of the notification server are handed to
        the main loop and dropped: GDBus would otherwise answer the calls, and the bus
        disconnects a monitor that sends a message. The answers to the connection's own calls
        and the other signals are kept.
        """
        if not incoming:
            return message
        message_filter = self._filters.get(message.get_message_type())
        return message_filter(connection, message) if message_filter else message

    def on_closed(self, _connection, _remote_peer_vanished, error) -> None:
        self._on_disconnected(error.message if error else "")

    def _filter_signal(self, _connection, message: Gio.DBusMessage) -> Gio.DBusMessage | None:
        if message.get_interface() != NOTIFICATIONS_INTERFACE:
            return message
        member = message.get_member()
        arguments = _arguments(message, NOTIFICATION_SIGNALS.get(member))
        if arguments is not None:
            notification_id = arguments[0]
            _in_main_loop(self._signal_handlers[member], notification_id)
        return None

    def _filter_reply(self, connection: Gio.DBusConnection | None,
                      message: Gio.DBusMessage) -> Gio.DBusMessage | None:
        if connection is not None and message.get_destination() == connection.get_unique_name():
            return message
        arguments = _arguments(message, NOTIFY_REPLY_SIGNATURE)
        if arguments is not None:
            _in_main_loop(self._listener.on_notify_reply, message.get_destination(), message.get_reply_serial(),
                          arguments[0])
        return None

    def _filter_call(self, _connection, message: Gio.DBusMessage) -> None:
        arguments = _arguments(message, NOTIFY_SIGNATURE) if message.get_member() == "Notify" else None
        if arguments is not None:
            _in_main_loop(self._listener.on_notify, Notification.from_notify_args(*arguments),
                          message.get_sender() or "", message.get_serial())
        return None


def _arguments(message: Gio.DBusMessage, signature: str | None) -> tuple | None:
    """The arguments of a message, when they have this signature."""
    body = message.get_body()
    if signature is None or body is None or body.get_type_string() != signature:
        return None
    return body.unpack()


def _in_main_loop(handler: Callable[..., None], *args) -> None:
    def run_once() -> bool:
        handler(*args)
        return GLib.SOURCE_REMOVE

    GLib.idle_add(run_once)
