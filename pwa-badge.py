#!/usr/bin/env python3
"""pwa-badge: notification badges on the dock icons of Chromium-based PWAs on Linux.

Chrome, Brave, Edge and the other Chromium-based browsers do not show the badge of an
installed web app (PWA) on its dock icon on Linux. This program listens to the desktop
notifications on the session bus. The first line of the body of a web notification is
the host of the site that sent it: the notification is matched to the PWA of that site,
in the browser that sent it, and a badge is put on the dock icon of that PWA.

The badge counts the notifications received since the window of the PWA last had the
focus, and is cleared when it gets the focus or when one of its notifications is clicked.
The real unread count of the site is not available.

The badge uses the Unity LauncherEntry API, read by the Ubuntu Dock, Dash to Dock and the
KDE Plasma task manager. The focus is given by the pwa-badge GNOME Shell extension when it
is enabled (X11 and Wayland), otherwise read with Wnck (X11, or XWayland windows).

Labels: "pwa-badge label" renames a PWA and/or puts a letter on its icon, to tell apart two
PWAs of the same site. The service applies the labels again when the browser rewrites the
.desktop file of the PWA.
"""

from __future__ import annotations

import argparse
import configparser
import logging
import os
import re
import stat
import subprocess
import sys
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

# Wnck only works on X11: on Wayland it sees the XWayland windows
os.environ.setdefault("GDK_BACKEND", "x11")
# GTK, loaded by Wnck, removes its own options (--name, --class, --display) from sys.argv
ARGV = sys.argv[1:]

import gi  # noqa: E402

gi.require_version("Gio", "2.0")
gi.require_version("Wnck", "3.0")
from gi.repository import Gio, GLib, Wnck  # noqa: E402

DATA_HOME = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
CONFIG_HOME = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
APPLICATIONS_DIR = DATA_HOME / "applications"
ICONS_DIR = DATA_HOME / "icons"
CONFIG_DIR = CONFIG_HOME / "pwa-badge"
CONFIG_FILE = CONFIG_DIR / "apps.ini"
LABELS_FILE = CONFIG_DIR / "labels.ini"
LABEL_ICONS_DIR = ICONS_DIR / "pwa-badge"
DEFAULT_LABEL_COLOR = "#2e7d32"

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
DESKTOP_RE = re.compile(r"^(%s)-([a-p]{32})-(.+)\.desktop$" % "|".join(BROWSERS))

# Known web apps: a PWA whose name contains "name" gets the notifications of "hosts".
# CONFIG_FILE adds apps or replaces these, with the same format.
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

NOTIFY_RULE = "type='method_call',interface='org.freedesktop.Notifications',member='Notify'"
NOTIFY_SIGNATURE = "(susssasa{sv}i)"
# The answers of the notification server: the answer to Notify is the id of the notification
REPLY_RULE = "type='method_return',sender='org.freedesktop.Notifications'"
# A click on a notification (ActionInvoked) and the end of a notification (NotificationClosed)
SIGNAL_RULE = "type='signal',interface='org.freedesktop.Notifications'"
NOTIFICATION_SIGNALS = {"ActionInvoked": "(us)", "NotificationClosed": "(uu)"}
# GNOME Shell itself, behind the org.freedesktop.Notifications relay. The relay only lets
# the sender of a notification close it; GNOME Shell lets the user's session close any.
SHELL_NAME = "org.gnome.Shell"
NOTIFICATIONS_PATH = "/org/freedesktop/Notifications"
NOTIFICATIONS_INTERFACE = "org.freedesktop.Notifications"
# The pwa-badge GNOME Shell extension (extension/): the class and app id of the focused window
FOCUS_PATH = "/io/github/pwabadge/Focus"
FOCUS_INTERFACE = "io.github.pwabadge.Focus"
# Notify calls whose answer (the notification id) has not arrived yet
MAX_PENDING = 64
LAUNCHER_PATH = "/com/canonical/unity/launcherentry/pwabadge_"
# The dock forgets the badges when it restarts: they are sent again this often
RESEND_SECONDS = 30
# Wait for the browser to finish writing the .desktop files before reading them again
RESCAN_DELAY_SECONDS = 2

log = logging.getLogger("pwa-badge")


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
        # host, a subdomain, or the host behind a proxy suffix
        # (Defender for Cloud Apps: teams.microsoft.com.mcas.ms)
        return any(host == h or host.endswith("." + h) or host.startswith(h + ".") for h in self.hosts)


@dataclass(frozen=True)
class InstalledPwa:
    """A PWA installed by a browser: its .desktop file and the keys of its [Desktop Entry]."""

    path: Path
    browser: str
    app_id: str
    profile: str
    entry: dict[str, str]

    @property
    def desktop_id(self) -> str:
        return self.path.name

    @property
    def stem(self) -> str:
        return self.path.stem

    @property
    def name(self) -> str:
        return self.entry.get("Name", "")


@dataclass(eq=False)
class Pwa:
    """An installed PWA of a known web app, with its badge count."""

    installed: InstalledPwa
    app: App
    count: int = field(default=0)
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
        # X11 window class instance, and Wayland app id of a browser running natively
        return {f"crx_{self.installed.app_id}", self.installed.stem}

    def __repr__(self) -> str:
        return f"{self.name} ({self.browser}, {self.desktop_id})"


def load_apps() -> list[App]:
    config = configparser.ConfigParser(interpolation=None)
    config.read_string(DEFAULT_APPS)
    try:
        config.read(CONFIG_FILE, encoding="utf-8")
    except configparser.Error as error:
        log.error("%s ignored: %s", CONFIG_FILE, error)
    apps = []
    for title in config.sections():
        name, hosts = config.get(title, "name", fallback=""), config.get(title, "hosts", fallback="")
        if name and hosts:
            apps.append(App.from_config(title, name, hosts))
        else:
            log.warning("[%s] ignored: it needs name and hosts", title)
    return apps


def read_desktop(path: Path) -> dict[str, str] | None:
    """The keys of the [Desktop Entry] section of a .desktop file, or None."""
    entry = configparser.ConfigParser(interpolation=None, strict=False)
    entry.optionxform = str
    try:
        entry.read(path, encoding="utf-8")
        return dict(entry["Desktop Entry"])
    except (configparser.Error, UnicodeDecodeError, KeyError):
        return None


def installed_pwas() -> list[InstalledPwa]:
    """Every PWA installed by a Chromium-based browser."""
    pwas = []
    for path in sorted(APPLICATIONS_DIR.glob("*.desktop")):
        match = DESKTOP_RE.match(path.name)
        entry = read_desktop(path) if match else None
        if entry is not None:
            pwas.append(InstalledPwa(path, *match.groups(), entry))
    return pwas


def find_app(apps: list[App], name: str) -> App | None:
    return next((a for a in apps if a.name in name.lower()), None)


def find_pwas(apps: list[App]) -> dict[str, Pwa]:
    """The installed PWAs of a known web app, keyed by .desktop file."""
    pwas = {}
    for installed in installed_pwas():
        app = find_app(apps, installed.name)
        if app is None:
            log.debug("PWA %r (%s) is not a known web app", installed.name, installed.desktop_id)
            continue
        pwas[installed.desktop_id] = Pwa(installed, app)
    return pwas


def notification_host(body: str) -> str:
    """Host of the site that sent a web notification: the first line of its body."""
    first_line = body.split("\n", 1)[0].strip().lower()
    host = re.sub(r"^[a-z]+://", "", first_line)
    return re.split(r"[/:\s]", host, maxsplit=1)[0]


# --- Labels: a name and/or a letter on the icon of a PWA, kept in LABELS_FILE ---

def check_label_text(value: str, option: str) -> None:
    """A label is written in a .desktop file: no line break or other control character."""
    if any(unicodedata.category(c) in ("Cc", "Cf", "Zl", "Zp") for c in value):
        raise ValueError(f"{option}: line breaks and other control characters are not allowed")


def read_labels() -> configparser.ConfigParser:
    labels = configparser.ConfigParser(interpolation=None)
    try:
        labels.read(LABELS_FILE, encoding="utf-8")
    except configparser.Error as error:
        log.error("%s ignored: %s", LABELS_FILE, error)
    return labels


def write_labels(labels: configparser.ConfigParser) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    with LABELS_FILE.open("w", encoding="utf-8") as file:
        labels.write(file)


def set_desktop_keys(path: Path, values: dict[str, str]) -> bool:
    """Set keys of the [Desktop Entry] section of a .desktop file. True when the file changed."""
    lines = path.read_text(encoding="utf-8").split("\n")
    section, header, found = None, None, set()
    new_lines = list(lines)
    for i, line in enumerate(lines):
        if line.strip().startswith("["):
            section = line.strip()
            if section == "[Desktop Entry]":
                header = i
        elif section == "[Desktop Entry]" and "=" in line:
            key = line.split("=", 1)[0].strip()
            if key in values:
                found.add(key)
                new_lines[i] = f"{key}={values[key]}"
    if header is not None:
        for key in values.keys() - found:
            new_lines.insert(header + 1, f"{key}={values[key]}")
    if new_lines == lines:
        return False
    temporary = path.with_name(path.name + ".pwa-badge.tmp")
    temporary.write_text("\n".join(new_lines), encoding="utf-8")
    temporary.chmod(stat.S_IMODE(path.stat().st_mode))
    temporary.replace(path)
    return True


def resolve_icon(icon: str) -> Path | None:
    """The PNG of an icon: an absolute path, or the largest hicolor icon of that name."""
    if not icon:
        return None
    if Path(icon).is_absolute():
        return Path(icon) if Path(icon).is_file() else None

    def size(path: Path) -> int:  # .../hicolor/<size>x<size>/apps/<icon>.png
        match = re.match(r"\d+", path.parts[-3])
        return int(match.group()) if match else 0

    return max(ICONS_DIR.glob(f"hicolor/*/apps/{icon}.png"), key=size, default=None)


def label_font(image_font, size: int):
    for name in ("DejaVuSans-Bold.ttf", "LiberationSans-Bold.ttf", "FreeSansBold.ttf"):
        try:
            return image_font.truetype(name, size)
        except OSError:
            pass
    try:
        path = subprocess.run(["fc-match", "-f", "%{file}", "sans:bold"],
                              capture_output=True, text=True, check=False).stdout
        return image_font.truetype(path, size)
    except (OSError, ValueError):
        return image_font.load_default(size)


def label_icon(stem: str, source: str, letter: str, color: str) -> Path | None:
    """The icon of a PWA with a letter in its bottom-right corner, made when needed."""
    try:
        from PIL import Image, ImageColor, ImageDraw, ImageFont
    except ImportError:
        log.error("Pillow is missing (python3-pil): no letter on the icon of %s", stem)
        return None
    source_path = resolve_icon(source)
    if source_path is None:
        log.error("Icon %r of %s not found: no letter on it", source, stem)
        return None
    try:
        rgb = ImageColor.getrgb(color)[:3]
    except ValueError:
        log.error("Color %r of %s is not a color name or #rrggbb", color, stem)
        return None
    output = LABEL_ICONS_DIR / f"{stem}-{letter.encode().hex()}-{re.sub(r'[^0-9A-Za-z]', '', color)}.png"
    if output.is_file() and output.stat().st_mtime >= source_path.stat().st_mtime:
        return output
    size = 512
    with Image.open(source_path) as source_image:
        image = source_image.convert("RGBA").resize((size, size))
    draw = ImageDraw.Draw(image)
    # bottom-right: the dock shows the notification badge in the top-right corner
    box = (size * 0.51, size * 0.51, size * 0.99, size * 0.99)
    draw.rounded_rectangle(box, radius=size // 10, fill=rgb + (255,), outline=(255, 255, 255, 255),
                           width=size // 36)
    font = label_font(ImageFont, int(size * (0.45 if len(letter) == 1 else 0.3)))
    draw.text(((box[0] + box[2]) / 2, (box[1] + box[3]) / 2 + size // 80), letter, font=font,
              fill="white", anchor="mm")
    LABEL_ICONS_DIR.mkdir(parents=True, exist_ok=True)
    image.save(output)
    return output


def apply_labels() -> None:
    """Give the labelled PWAs their name and icon again (the browser rewrites its .desktop files)."""
    labels = read_labels()
    for desktop_id in labels.sections():
        path = APPLICATIONS_DIR / desktop_id
        entry = read_desktop(path) if path.is_file() else None
        if entry is None:
            continue
        label = labels[desktop_id]
        try:
            for option in ("name", "letter", "color"):
                check_label_text(label.get(option, ""), f"{LABELS_FILE} [{desktop_id}] {option}")
        except ValueError as error:
            log.error("Label not applied: %s", error)
            continue
        values = {}
        if label.get("name"):
            values["Name"] = label["name"]
        if label.get("letter"):
            icon = entry.get("Icon", "")
            source = label.get("original_icon", "") if not icon or icon.startswith(str(LABEL_ICONS_DIR)) else icon
            labelled = label_icon(path.stem, source, label["letter"], label.get("color", DEFAULT_LABEL_COLOR))
            if labelled:
                values["Icon"] = str(labelled)
        try:
            if set_desktop_keys(path, values):
                log.info("Label applied to %s: %s", desktop_id, ", ".join(f"{k}={v}" for k, v in values.items()))
        except OSError as error:
            log.error("Label of %s not applied: %s", desktop_id, error)


# --- The service ---

class PwaBadge:
    def __init__(self, close_notifications: bool = True) -> None:
        self.apps: list[App] = []
        self.pwas: dict[str, Pwa] = {}
        self.close_notifications = close_notifications
        # (sender, serial) of a Notify call -> desktop id of its PWA, until the answer gives its id
        self.pending: dict[tuple[str, int], str] = {}
        self.rescan_pending = False
        # Class and app ids of the focused window, given by the GNOME Shell extension; None
        # until it answers, the focus is then read with Wnck
        self.shell_focus: set[str] | None = None
        self.loop = GLib.MainLoop()
        self.exit_code = 0
        self.bus = Gio.bus_get_sync(Gio.BusType.SESSION)
        self.screen = Wnck.Screen.get_default()
        if self.screen is not None:
            self.screen.force_update()
            self.screen.connect("active-window-changed", self.on_active_window_changed)
        self.bus.signal_subscribe(SHELL_NAME, FOCUS_INTERFACE, "FocusChanged", FOCUS_PATH, None,
                                  Gio.DBusSignalFlags.NONE, self.on_shell_focus_changed)
        self.rescan()
        self.monitors = [self.watch(APPLICATIONS_DIR, Gio.File.monitor_directory),
                         self.watch(CONFIG_FILE, Gio.File.monitor_file),
                         self.watch(LABELS_FILE, Gio.File.monitor_file)]
        self.start_monitor()
        # The notification ids start again from 1 when GNOME Shell restarts
        self.shell_watch = Gio.bus_watch_name_on_connection(
            self.bus, SHELL_NAME, Gio.BusNameWatcherFlags.NONE, self.on_shell_appeared, self.on_shell_vanished)
        GLib.timeout_add_seconds(RESEND_SECONDS, self.resend)

    def run(self) -> int:
        self.loop.run()
        return self.exit_code

    def watch(self, path: Path, monitor) -> Gio.FileMonitor:
        """Read the PWAs and the config again when they change (a PWA installed later)."""
        file_monitor = monitor(Gio.File.new_for_path(str(path)), Gio.FileMonitorFlags.NONE, None)
        file_monitor.connect("changed", self.on_files_changed)
        return file_monitor

    def on_files_changed(self, *_args) -> None:
        if not self.rescan_pending:
            self.rescan_pending = True
            GLib.timeout_add_seconds(RESCAN_DELAY_SECONDS, self.rescan)

    def rescan(self) -> bool:
        self.rescan_pending = False
        apply_labels()
        self.apps = load_apps()
        pwas = find_pwas(self.apps)
        for desktop_id, pwa in pwas.items():
            if desktop_id in self.pwas:
                pwa.count = self.pwas[desktop_id].count
                pwa.notification_ids = self.pwas[desktop_id].notification_ids
        for desktop_id, pwa in self.pwas.items():
            if desktop_id not in pwas and pwa.count:
                pwa.count = 0
                self.send(pwa)
        if list(map(repr, pwas.values())) != list(map(repr, self.pwas.values())):
            if pwas:
                log.info("PWAs: %s", ", ".join(map(repr, pwas.values())))
            else:
                log.warning("No PWA of a known web app in %s: waiting for one", APPLICATIONS_DIR)
        self.pwas = pwas
        for pwa in pwas.values():
            self.send(pwa)
        return GLib.SOURCE_REMOVE

    def start_monitor(self) -> None:
        """Listen to the Notify calls on the session bus and their answers, on a private connection.

        Private: a connection that becomes a monitor can no longer send anything.
        """
        address = Gio.dbus_address_get_for_bus_sync(Gio.BusType.SESSION, None)
        self.monitor = Gio.DBusConnection.new_for_address_sync(
            address,
            Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION,
            None, None)
        self.monitor.add_filter(self.on_filter)
        self.monitor.connect("closed", self.on_monitor_closed)
        self.monitor.call_sync(
            "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus.Monitoring", "BecomeMonitor",
            GLib.Variant("(asu)", ([NOTIFY_RULE, REPLY_RULE, SIGNAL_RULE], 0)), None, Gio.DBusCallFlags.NONE, -1,
            None)

    def on_filter(self, connection: Gio.DBusConnection | None, message: Gio.DBusMessage,
                  incoming: bool) -> Gio.DBusMessage | None:
        """Every message of the monitor connection, in the GDBus worker thread.

        The Notify calls, the answers and the signals of the notification server are handed to
        the main loop and dropped: GDBus would otherwise answer the calls, and the bus
        disconnects a monitor that sends a message. The answers to the connection's own calls
        and the other signals are kept.
        """
        if not incoming:
            return message
        body = message.get_body()
        message_type = message.get_message_type()
        if message_type == Gio.DBusMessageType.SIGNAL:
            if message.get_interface() != NOTIFICATIONS_INTERFACE:
                return message
            member = message.get_member()
            if body is not None and body.get_type_string() == NOTIFICATION_SIGNALS.get(member):
                handler = self.on_action_invoked if member == "ActionInvoked" else self.on_notification_closed
                GLib.idle_add(handler, body.unpack()[0])
            return None
        if message_type == Gio.DBusMessageType.METHOD_RETURN:
            if connection is not None and message.get_destination() == connection.get_unique_name():
                return message
            if body is not None and body.get_type_string() == "(u)":
                GLib.idle_add(self.on_notify_reply, message.get_destination(), message.get_reply_serial(),
                              body.unpack()[0])
            return None
        if message_type != Gio.DBusMessageType.METHOD_CALL:
            return message
        if message.get_member() == "Notify" and body is not None and body.get_type_string() == NOTIFY_SIGNATURE:
            GLib.idle_add(self.on_notify, *body.unpack(), message.get_sender() or "", message.get_serial())
        return None

    def on_monitor_closed(self, _connection, _remote_peer_vanished, error) -> None:
        log.error("Session bus connection closed%s", f": {error.message}" if error else "")
        self.exit_code = 1
        self.loop.quit()

    def on_notify(self, app_name: str, replaces_id: int, _icon: str, _summary: str, body: str,
                  _actions: list, hints: dict, _timeout: int, sender: str = "", serial: int = 0) -> bool:
        # GNOME Shell sends the same notification again to its own handler, with these hints
        if "x-shell-sender" in hints:
            return GLib.SOURCE_REMOVE
        host = notification_host(body)
        browser = f"{app_name} {hints.get('desktop-entry', '')}".lower()
        pwa = next((p for p in self.pwas.values()
                    if p.app.matches(host) and any(w in browser for w in BROWSERS[p.browser])), None)
        if pwa is None:
            log.debug("Notification ignored: sender %r, host %r", browser, host[:60])
            return GLib.SOURCE_REMOVE
        if sender:
            if len(self.pending) >= MAX_PENDING:
                del self.pending[next(iter(self.pending))]
            self.pending[(sender, serial)] = pwa.desktop_id
        if self.is_active(pwa):
            log.info("Notification for %s, its window has the focus: no badge", pwa)
        elif replaces_id:
            log.info("Notification for %s replaces notification %d: count unchanged", pwa, replaces_id)
        else:
            pwa.count += 1
            log.info("Notification for %s: count %d", pwa, pwa.count)
            self.send(pwa)
        return GLib.SOURCE_REMOVE

    def on_notify_reply(self, destination: str, reply_serial: int, notification_id: int) -> bool:
        """The answer to a Notify call: the id of the notification in the GNOME notification list."""
        pwa = self.pwas.get(self.pending.pop((destination, reply_serial), ""))
        if pwa is not None:
            log.debug("Notification %d is from %s", notification_id, pwa)
            pwa.notification_ids.add(notification_id)
        return GLib.SOURCE_REMOVE

    def on_action_invoked(self, notification_id: int) -> bool:
        """A click on a notification: the browser shows its PWA, which may not report its focus."""
        pwa = next((p for p in self.pwas.values() if notification_id in p.notification_ids), None)
        if pwa is not None:
            pwa.notification_ids.discard(notification_id)
            self.clear(pwa, "notification clicked")
        return GLib.SOURCE_REMOVE

    def on_notification_closed(self, notification_id: int) -> bool:
        for pwa in self.pwas.values():
            pwa.notification_ids.discard(notification_id)
        return GLib.SOURCE_REMOVE

    def on_shell_appeared(self, _connection, _name, _owner) -> None:
        self.bus.call(SHELL_NAME, FOCUS_PATH, FOCUS_INTERFACE, "GetFocus", None, GLib.VariantType("(as)"),
                      Gio.DBusCallFlags.NONE, -1, None, self.on_get_focus)

    def on_get_focus(self, connection: Gio.DBusConnection, result: Gio.AsyncResult) -> None:
        try:
            self.set_shell_focus(connection.call_finish(result).unpack()[0])
        except GLib.Error as error:
            log.debug("GetFocus failed: %s", error.message)
            if self.shell_focus is None and self.screen is None:
                log.warning("Neither the pwa-badge GNOME Shell extension nor an X11 display: the focus is not "
                            "tracked, the badges are cleared only by a click on a notification")

    def on_shell_focus_changed(self, _connection, _sender, _path, _interface, _signal,
                               parameters: GLib.Variant) -> None:
        self.set_shell_focus(parameters.unpack()[0])

    def set_shell_focus(self, ids: list[str]) -> None:
        if self.shell_focus is None:
            log.info("Focus given by the pwa-badge GNOME Shell extension")
        self.shell_focus = set(ids)
        self.on_focus_changed()

    def on_shell_vanished(self, _connection, _name) -> None:
        self.pending.clear()
        self.shell_focus = None
        for pwa in self.pwas.values():
            pwa.notification_ids.clear()

    def focused_ids(self) -> set[str]:
        """The class and app ids of the focused window."""
        if self.shell_focus is not None:
            return self.shell_focus
        window = self.screen.get_active_window() if self.screen else None
        if window is None:
            return set()
        return {window.get_class_instance_name() or "", window.get_class_group_name() or ""} - {""}

    def is_active(self, pwa: Pwa) -> bool:
        return bool(self.focused_ids() & pwa.window_ids)

    def on_active_window_changed(self, _screen, _previous) -> None:
        # Wnck also sees the XWayland windows on Wayland: the extension gives every window
        if self.shell_focus is None:
            self.on_focus_changed()

    def on_focus_changed(self) -> None:
        for pwa in self.pwas.values():
            if (pwa.count or pwa.notification_ids) and self.is_active(pwa):
                self.clear(pwa, "has the focus")

    def clear(self, pwa: Pwa, reason: str) -> None:
        """Clear the badge of a PWA, and remove its notifications from the GNOME notification list."""
        if pwa.count:
            log.info("%s %s: badge off", pwa, reason)
            pwa.count = 0
            self.send(pwa)
        if pwa.notification_ids:
            if self.close_notifications:
                self.close(pwa)
            pwa.notification_ids.clear()

    def close(self, pwa: Pwa) -> None:
        """Remove the notifications of a PWA from the GNOME notification list, as a click on them does.

        The dock counts them on the icon of the PWA as long as they are in the list.
        """
        log.info("%s: %d notification(s) removed from the list", pwa, len(pwa.notification_ids))
        for notification_id in sorted(pwa.notification_ids):
            self.bus.call(SHELL_NAME, NOTIFICATIONS_PATH, NOTIFICATIONS_INTERFACE, "CloseNotification",
                          GLib.Variant("(u)", (notification_id,)), None, Gio.DBusCallFlags.NONE, -1, None,
                          self.on_closed)
        pwa.notification_ids.clear()

    @staticmethod
    def on_closed(connection: Gio.DBusConnection, result: Gio.AsyncResult) -> None:
        try:
            connection.call_finish(result)
        except GLib.Error as error:
            # Not GNOME Shell, or the notification is already gone
            log.debug("CloseNotification failed: %s", error.message)

    def send(self, pwa: Pwa) -> None:
        properties = {"count": GLib.Variant("x", pwa.count),
                      "count-visible": GLib.Variant("b", pwa.count > 0)}
        self.bus.emit_signal(
            None, LAUNCHER_PATH + re.sub(r"\W", "_", pwa.desktop_id), "com.canonical.Unity.LauncherEntry",
            "Update", GLib.Variant("(sa{sv})", (f"application://{pwa.desktop_id}", properties)))

    def resend(self) -> bool:
        for pwa in self.pwas.values():
            if pwa.count:
                self.send(pwa)
        return GLib.SOURCE_CONTINUE


# --- Command line ---

def find_pwa(query: str, browser: str | None) -> InstalledPwa:
    """The installed PWA a command names: its .desktop file, app id, or (part of) its name."""
    pwas = [p for p in installed_pwas() if not browser or p.browser == browser]
    for matcher in (lambda p: query in (p.desktop_id, p.stem, p.app_id),
                    lambda p: p.name.lower() == query.lower(),
                    lambda p: query.lower() in p.name.lower()):
        matches = [p for p in pwas if matcher(p)]
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            sys.exit(f"{query!r} names {len(matches)} PWAs, give its .desktop file or --browser:\n"
                     + "\n".join(f"  {p.desktop_id}  {p.name}" for p in matches))
    sys.exit(f"No installed PWA named {query!r}: see 'pwa-badge list'")


def command_list(_args: argparse.Namespace) -> int:
    labels, apps = read_labels(), load_apps()
    rows = []
    for pwa in installed_pwas():
        app = find_app(apps, pwa.name)
        letter = labels.get(pwa.desktop_id, "letter", fallback="")
        rows.append((pwa.name, pwa.browser, pwa.profile.replace("_", " "), app.title if app else "-",
                     letter, pwa.desktop_id))
    if not rows:
        print(f"No PWA in {APPLICATIONS_DIR}")
        return 0
    header = ("NAME", "BROWSER", "PROFILE", "WEB APP", "LETTER", "DESKTOP FILE")
    widths = [max(len(row[i]) for row in [header, *rows]) for i in range(len(header))]
    for row in [header, *rows]:
        print("  ".join(cell.ljust(width) for cell, width in zip(row, widths)).rstrip())
    return 0


def command_label(args: argparse.Namespace) -> int:
    if not (args.letter or args.name or args.color):
        sys.exit("Give --letter, --name and/or --color")
    if args.letter and not 1 <= len(args.letter) <= 2:
        sys.exit("--letter: 1 or 2 characters")
    try:
        for option in ("name", "letter", "color"):
            check_label_text(getattr(args, option) or "", f"--{option}")
    except ValueError as error:
        sys.exit(str(error))
    pwa = find_pwa(args.pwa, args.browser)
    labels = read_labels()
    if not labels.has_section(pwa.desktop_id):
        labels.add_section(pwa.desktop_id)
    label = labels[pwa.desktop_id]
    # what "pwa-badge unlabel" gives back: the values written by the browser
    if "original_name" not in label:
        label["original_name"] = pwa.name
    icon = pwa.entry.get("Icon", "")
    if icon and not icon.startswith(str(LABEL_ICONS_DIR)):
        label["original_icon"] = icon
    for option in ("name", "letter", "color"):
        if getattr(args, option):
            label[option] = getattr(args, option)
    if args.color and "letter" not in label:
        sys.exit("--color needs a letter: add --letter")
    write_labels(labels)
    apply_labels()
    name = label.get("name") or pwa.name
    letter = f", letter {label['letter']!r} ({label.get('color', DEFAULT_LABEL_COLOR)})" if "letter" in label else ""
    print(f"{pwa.desktop_id}: name {name!r}{letter}")
    apps = load_apps()
    if find_app(apps, label["original_name"]) and not find_app(apps, name):
        print(f"Warning: {name!r} is no longer a known web app, pwa-badge will not count its notifications.\n"
              f"Keep the words of its web app in the name, or add it to {CONFIG_FILE}")
    print("If the dock still shows the old icon, close the PWA and open it again.")
    return 0


def command_unlabel(args: argparse.Namespace) -> int:
    pwa = find_pwa(args.pwa, args.browser)
    labels = read_labels()
    if not labels.has_section(pwa.desktop_id):
        sys.exit(f"{pwa.desktop_id} has no label")
    label = labels[pwa.desktop_id]
    values = {"Name": label.get("original_name", ""), "Icon": label.get("original_icon", "")}
    set_desktop_keys(pwa.path, {key: value for key, value in values.items() if value})
    labels.remove_section(pwa.desktop_id)
    write_labels(labels)
    for icon in LABEL_ICONS_DIR.glob(f"{pwa.stem}-*.png"):
        icon.unlink()
    print(f"{pwa.desktop_id}: name {values['Name']!r} and icon of the browser given back")
    return 0


def command_run(args: argparse.Namespace) -> int:
    return PwaBadge(close_notifications=not getattr(args, "keep_notifications", False)).run()


def main() -> int:
    logging.basicConfig(level=os.environ.get("PWA_BADGE_LOG", "INFO"), format="%(levelname)s %(message)s")
    parser = argparse.ArgumentParser(
        prog="pwa-badge", description="Notification badges on the dock icons of Chromium-based PWAs.")
    commands = parser.add_subparsers(dest="command", metavar="COMMAND")
    run = commands.add_parser(
        "run", help="listen to the notifications and set the badges (default, run by the service)")
    run.add_argument("--keep-notifications", action="store_true",
                     help="do not remove the notifications of a PWA from the GNOME notification list "
                          "when it gets the focus")
    commands.add_parser("list", help="list the installed PWAs")
    label = commands.add_parser(
        "label", help="rename a PWA and/or put a letter on its icon",
        description="Rename a PWA and/or put a letter on its icon, to tell apart two PWAs of the same site. "
                    f"Kept in {LABELS_FILE} and applied again when the browser rewrites the PWA.")
    unlabel = commands.add_parser("unlabel", help="give a PWA back its name and icon")
    for command in (label, unlabel):
        command.add_argument("pwa", help="name (or part of it), .desktop file or app id of the PWA (see list)")
        command.add_argument("--browser", choices=sorted(BROWSERS), help="only the PWAs of this browser")
    label.add_argument("--letter", help="1 or 2 characters in the bottom-right corner of the icon")
    label.add_argument("--color", help=f"background of the letter: name or #rrggbb (default {DEFAULT_LABEL_COLOR})")
    label.add_argument("--name", help="new name of the PWA in the dock and the app menu")
    args = parser.parse_args(ARGV)
    handlers = {"list": command_list, "label": command_label, "unlabel": command_unlabel}
    return handlers.get(args.command, command_run)(args)


if __name__ == "__main__":
    sys.exit(main())
