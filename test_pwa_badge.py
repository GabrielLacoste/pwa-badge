"""Unit tests of pwa-badge. Run: python3 -m unittest -v

The session bus, the dock and the window focus are replaced by fakes: the tests need
neither a desktop session nor a dock. They use temporary directories, never your own
~/.local/share/applications or ~/.config/pwa-badge.
"""

import argparse
import contextlib
import io
import logging
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from gi.repository import Gio, GLib

from pwa_badge import focus as focus_module
from pwa_badge import monitor as monitor_module
from pwa_badge import notification_list as notification_list_module
from pwa_badge.apps import App, AppCatalog
from pwa_badge.cli import command_label, command_list, command_unlabel
from pwa_badge.desktop_file import read_desktop_entry, set_desktop_entry_keys
from pwa_badge.dock import Dock
from pwa_badge.errors import PwaBadgeError
from pwa_badge.focus import FocusTracker
from pwa_badge.gnome import FOCUS_INTERFACE, FOCUS_PATH, NOTIFY_SIGNATURE
from pwa_badge.label_icon import LabelIconPainter, resolve_icon
from pwa_badge.labels import Labeller, check_label_text
from pwa_badge.monitor import NotificationMonitor
from pwa_badge.notification_list import GnomeNotificationList
from pwa_badge.notifications import Notification, notification_host
from pwa_badge.paths import Paths
from pwa_badge.pwas import DESKTOP_FILE_RE, find_installed_pwa, installed_pwas, known_pwas
from pwa_badge.service import MAX_PENDING, BadgeService

try:
    import PIL  # noqa: F401
    HAVE_PIL = True
except ImportError:
    HAVE_PIL = False

TEAMS_BRAVE = "brave-oiocllghmdadfpahmllbbhkgjfmaidmm-Default.desktop"
TEAMS_CHROME = "chrome-ompifgpmddkgmclendfeacglnodjjndh-Default.desktop"
GMAIL_CHROME = "chrome-fmgjjmmmlfnkbppncabfkddbjimcfncm-Profile_3.desktop"
BITWARDEN_BRAVE = "brave-gneipglanmgpdhiohiogfnhdpoaafoob-Default.desktop"


def stem(desktop_id):
    return Path(desktop_id).stem


def desktop_text(desktop_id, name, icon=None):
    browser, app_id, profile = DESKTOP_FILE_RE.match(desktop_id).groups()
    return (
        "#!/usr/bin/env xdg-open\n"
        "[Desktop Entry]\n"
        "Version=1.0\n"
        "Terminal=false\n"
        "Type=Application\n"
        f"Name={name}\n"
        f"Exec=/opt/{browser}/{browser} --profile-directory={profile} --app-id={app_id}\n"
        f"Icon={icon or stem(desktop_id)}\n"
        f"StartupWMClass=crx_{app_id}\n"
        "\n"
        "[Desktop Action New]\n"
        "Name=New window\n"
        f"Exec=/opt/{browser}/{browser} --app-id={app_id}\n"
    )


class TempHome(unittest.TestCase):
    """Every path of pwa-badge in a temporary directory."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.paths = Paths.under(Path(tmp.name))
        self.paths.applications_dir.mkdir()
        self.paths.config_dir.mkdir()
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)

    def add_pwa(self, desktop_id, name, icon=None):
        path = self.paths.applications_dir / desktop_id
        path.write_text(desktop_text(desktop_id, name, icon), encoding="utf-8")
        path.chmod(0o600)
        return path

    def add_icon(self, name, size):
        from PIL import Image
        directory = self.paths.icons_dir / "hicolor" / f"{size}x{size}" / "apps"
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f"{name}.png"
        Image.new("RGBA", (size, size), (80, 80, 200, 255)).save(path)
        return path

    def write_config(self, text):
        self.paths.apps_file.write_text(text, encoding="utf-8")

    def catalog(self):
        return AppCatalog.load(self.paths.apps_file)

    def known_pwas(self):
        return known_pwas(installed_pwas(self.paths.applications_dir), self.catalog())

    def desktop_keys(self, desktop_id):
        return read_desktop_entry(self.paths.applications_dir / desktop_id)

    def labels(self):
        return Labeller(self.paths).store.read()


class NotificationHostTest(unittest.TestCase):
    def test_host_alone(self):
        self.assertEqual(notification_host("teams.cloud.microsoft\n\nNew message"), "teams.cloud.microsoft")

    def test_scheme_path_and_port_removed(self):
        self.assertEqual(notification_host("https://mail.google.com/mail/u/0\nHi"), "mail.google.com")
        self.assertEqual(notification_host("http://localhost:8080/app\nHi"), "localhost")

    def test_case_and_spaces(self):
        self.assertEqual(notification_host("  Teams.Cloud.Microsoft  \nx"), "teams.cloud.microsoft")

    def test_empty_body(self):
        self.assertEqual(notification_host(""), "")


class AppMatchesTest(unittest.TestCase):
    def setUp(self):
        self.teams = App.from_config("Microsoft Teams", "Teams", "teams.cloud.microsoft Teams.Microsoft.com")

    def test_from_config(self):
        self.assertEqual(self.teams.name, "teams")
        self.assertEqual(self.teams.hosts, ("teams.cloud.microsoft", "teams.microsoft.com"))

    def test_exact_host(self):
        self.assertTrue(self.teams.matches("teams.cloud.microsoft"))

    def test_subdomain(self):
        self.assertTrue(self.teams.matches("eu.teams.microsoft.com"))

    def test_proxy_suffix(self):
        self.assertTrue(self.teams.matches("teams.microsoft.com.mcas.ms"))

    def test_look_alike_hosts(self):
        for host in ("notteams.microsoft.com.evil", "evilteams.cloud.microsoft", "microsoft.com", ""):
            with self.subTest(host=host):
                self.assertFalse(self.teams.matches(host))


class AppsConfigTest(TempHome):
    def titles(self):
        return [app.title for app in self.catalog()]

    def test_built_in_apps(self):
        for title in ("Microsoft Teams", "Outlook", "Gmail", "Proton Mail"):
            self.assertIn(title, self.titles())

    def test_config_adds_an_app(self):
        self.write_config("[GitLab]\nname = gitlab\nhosts = gitlab.com\n")
        gitlab = next(app for app in self.catalog() if app.title == "GitLab")
        self.assertTrue(gitlab.matches("gitlab.com"))

    def test_config_replaces_a_built_in_app(self):
        self.write_config("[Gmail]\nname = courriel\nhosts = mail.example.org\n")
        gmail = next(app for app in self.catalog() if app.title == "Gmail")
        self.assertEqual(gmail.name, "courriel")
        self.assertFalse(gmail.matches("mail.google.com"))

    def test_incomplete_entry_ignored(self):
        self.write_config("[Broken]\nname = broken\n")
        self.assertNotIn("Broken", self.titles())

    def test_invalid_config_keeps_the_built_in_apps(self):
        self.write_config("this is not an ini file\n")
        self.assertIn("Gmail", self.titles())


class FindPwasTest(TempHome):
    def test_known_web_apps_found(self):
        self.add_pwa(TEAMS_BRAVE, "Microsoft Teams (PWA)")
        self.add_pwa(TEAMS_CHROME, "Microsoft Teams (PWA)")
        self.add_pwa(GMAIL_CHROME, "Gmail Home")
        pwas = self.known_pwas()
        self.assertEqual(set(pwas), {TEAMS_BRAVE, TEAMS_CHROME, GMAIL_CHROME})
        self.assertEqual(pwas[TEAMS_BRAVE].browser, "brave")
        self.assertEqual(pwas[GMAIL_CHROME].browser, "chrome")
        self.assertEqual(pwas[GMAIL_CHROME].installed.profile, "Profile_3")
        self.assertEqual(pwas[GMAIL_CHROME].app.title, "Gmail")

    def test_installed_pwa(self):
        self.add_pwa(TEAMS_BRAVE, "Microsoft Teams (PWA)")
        [pwa] = installed_pwas(self.paths.applications_dir)
        self.assertEqual(pwa.path, self.paths.applications_dir / TEAMS_BRAVE)
        self.assertEqual((pwa.desktop_id, pwa.stem, pwa.app_id, pwa.name),
                         (TEAMS_BRAVE, stem(TEAMS_BRAVE), "oiocllghmdadfpahmllbbhkgjfmaidmm", "Microsoft Teams (PWA)"))

    def test_window_ids(self):
        self.add_pwa(TEAMS_BRAVE, "Microsoft Teams (PWA)")
        pwa = self.known_pwas()[TEAMS_BRAVE]
        self.assertEqual(pwa.window_ids, {"crx_oiocllghmdadfpahmllbbhkgjfmaidmm",
                                          "brave-oiocllghmdadfpahmllbbhkgjfmaidmm-Default"})

    def test_unknown_web_app_ignored(self):
        self.add_pwa(BITWARDEN_BRAVE, "Bitwarden")
        self.assertEqual(self.known_pwas(), {})

    def test_other_desktop_files_ignored(self):
        applications = self.paths.applications_dir
        (applications / "teams-for-linux.desktop").write_text("[Desktop Entry]\nName=Teams for Linux\n")
        (applications / "chrome-notanappid-Default.desktop").write_text("[Desktop Entry]\nName=Teams\n")
        self.assertEqual(self.known_pwas(), {})

    def test_broken_desktop_file_ignored(self):
        (self.paths.applications_dir / TEAMS_BRAVE).write_bytes(b"\xff\xfe not utf-8 \x00")
        self.assertEqual(self.known_pwas(), {})

    def test_name_from_the_desktop_entry_section(self):
        # "New window" in [Desktop Action New] must not be taken as the name
        self.add_pwa(TEAMS_BRAVE, "Microsoft Teams (PWA)")
        self.assertEqual(self.desktop_keys(TEAMS_BRAVE)["Name"], "Microsoft Teams (PWA)")


class SetDesktopKeysTest(TempHome):
    def test_only_the_desktop_entry_section_changes(self):
        path = self.add_pwa(TEAMS_BRAVE, "Microsoft Teams (PWA)")
        self.assertTrue(set_desktop_entry_keys(path, {"Name": "Teams Work"}))
        text = path.read_text(encoding="utf-8")
        self.assertIn("Name=Teams Work\n", text)
        self.assertIn("Name=New window\n", text)
        self.assertNotIn("Microsoft Teams (PWA)", text)

    def test_mode_kept(self):
        path = self.add_pwa(TEAMS_BRAVE, "Microsoft Teams (PWA)")
        set_desktop_entry_keys(path, {"Name": "Teams Work"})
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

    def test_no_write_when_nothing_changes(self):
        path = self.add_pwa(TEAMS_BRAVE, "Microsoft Teams (PWA)")
        before = path.stat().st_mtime_ns
        self.assertFalse(set_desktop_entry_keys(path, {"Name": "Microsoft Teams (PWA)"}))
        self.assertEqual(path.stat().st_mtime_ns, before)

    def test_missing_key_added(self):
        path = self.paths.applications_dir / TEAMS_BRAVE
        path.write_text("[Desktop Entry]\nType=Application\nName=Teams\n", encoding="utf-8")
        self.assertTrue(set_desktop_entry_keys(path, {"Icon": "/tmp/icon.png"}))
        self.assertEqual(read_desktop_entry(path)["Icon"], "/tmp/icon.png")

    def test_no_temporary_file_left(self):
        path = self.add_pwa(TEAMS_BRAVE, "Microsoft Teams (PWA)")
        set_desktop_entry_keys(path, {"Name": "Teams Work"})
        self.assertEqual([p.name for p in self.paths.applications_dir.iterdir()], [TEAMS_BRAVE])


class CheckLabelTextTest(unittest.TestCase):
    def test_accepted(self):
        for value in ("Teams Work", "É", "Équipe Thalès 2", "#00783c", ""):
            with self.subTest(value=value):
                check_label_text(value, "--name")

    def test_control_characters_refused(self):
        for value in ("Gmail\nExec=other", "Gmail\rExec=x", "tab\there", "nul\x00", "zero​width",
                      "line separator", "para graph"):
            with self.subTest(value=value):
                with self.assertRaises(PwaBadgeError):
                    check_label_text(value, "--name")


@unittest.skipUnless(HAVE_PIL, "Pillow is not installed")
class IconTest(TempHome):
    def setUp(self):
        super().setUp()
        self.painter = LabelIconPainter(self.paths.icons_dir, self.paths.label_icons_dir)

    def paint(self, letter, color):
        return self.painter.paint(stem(TEAMS_BRAVE), stem(TEAMS_BRAVE), letter, color)

    def test_largest_hicolor_icon(self):
        self.add_icon(stem(TEAMS_BRAVE), 128)
        largest = self.add_icon(stem(TEAMS_BRAVE), 512)
        self.add_icon(stem(TEAMS_BRAVE), 32)
        self.assertEqual(resolve_icon(self.paths.icons_dir, stem(TEAMS_BRAVE)), largest)

    def test_absolute_icon(self):
        path = self.add_icon("other", 64)
        self.assertEqual(resolve_icon(self.paths.icons_dir, str(path)), path)
        self.assertIsNone(resolve_icon(self.paths.icons_dir, f"{path}.missing"))

    def test_icon_not_found(self):
        self.assertIsNone(resolve_icon(self.paths.icons_dir, "nothing-here"))
        self.assertIsNone(resolve_icon(self.paths.icons_dir, ""))

    def test_label_icon_made_once(self):
        self.add_icon(stem(TEAMS_BRAVE), 256)
        first = self.paint("W", "green")
        self.assertTrue(first.is_relative_to(self.paths.label_icons_dir))
        from PIL import Image
        with Image.open(first) as image:
            self.assertEqual(image.size, (512, 512))
            # the label background (under its white border, above the letter), and the icon
            self.assertEqual(image.getpixel((384, 282))[:3], (0, 128, 0))
            self.assertEqual(image.getpixel((10, 10))[:3], (80, 80, 200))
        before = first.stat().st_mtime_ns
        self.assertEqual(self.paint("W", "green"), first)
        self.assertEqual(first.stat().st_mtime_ns, before)

    def test_label_icon_per_letter_and_color(self):
        self.add_icon(stem(TEAMS_BRAVE), 64)
        self.assertNotEqual(self.paint("W", "green"), self.paint("P", "green"))
        self.assertNotEqual(self.paint("W", "green"), self.paint("W", "#ff0000"))

    def test_label_icon_bad_color(self):
        self.add_icon(stem(TEAMS_BRAVE), 64)
        self.assertIsNone(self.paint("W", "not-a-color"))


class LabelCommandTest(TempHome):
    def setUp(self):
        super().setUp()
        self.add_pwa(TEAMS_BRAVE, "Microsoft Teams (PWA)")
        self.add_pwa(TEAMS_CHROME, "Microsoft Teams (PWA)")
        self.add_pwa(GMAIL_CHROME, "Gmail Home")
        if HAVE_PIL:
            for desktop_id in (TEAMS_BRAVE, TEAMS_CHROME, GMAIL_CHROME):
                self.add_icon(stem(desktop_id), 128)

    def run_command(self, command, pwa, browser=None, **options):
        args = argparse.Namespace(pwa=pwa, browser=browser, letter=None, color=None, name=None)
        vars(args).update(options)
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            command(args, self.paths)
        return output.getvalue()

    def apply_labels(self):
        Labeller(self.paths).apply_all()

    def find_pwa(self, query):
        return find_installed_pwa(installed_pwas(self.paths.applications_dir), query)

    def test_ambiguous_name(self):
        with self.assertRaises(PwaBadgeError) as error:
            self.run_command(command_label, "teams", name="Teams Work")
        self.assertIn(TEAMS_BRAVE, str(error.exception))
        self.assertIn(TEAMS_CHROME, str(error.exception))

    def test_unknown_pwa(self):
        with self.assertRaises(PwaBadgeError):
            self.run_command(command_label, "slack", name="Slack")

    def test_pwa_by_desktop_file_or_app_id(self):
        self.assertEqual(self.find_pwa(TEAMS_CHROME).desktop_id, TEAMS_CHROME)
        self.assertEqual(self.find_pwa(stem(TEAMS_CHROME)).desktop_id, TEAMS_CHROME)
        self.assertEqual(self.find_pwa("ompifgpmddkgmclendfeacglnodjjndh").desktop_id, TEAMS_CHROME)

    def test_rename(self):
        self.run_command(command_label, "teams", browser="brave", name="Teams Work")
        self.assertEqual(self.desktop_keys(TEAMS_BRAVE)["Name"], "Teams Work")
        self.assertEqual(self.desktop_keys(TEAMS_CHROME)["Name"], "Microsoft Teams (PWA)")
        self.assertEqual(self.labels()[TEAMS_BRAVE]["original_name"], "Microsoft Teams (PWA)")

    def test_options_required(self):
        with self.assertRaises(PwaBadgeError):
            self.run_command(command_label, "gmail")

    def test_letter_length(self):
        with self.assertRaises(PwaBadgeError):
            self.run_command(command_label, "gmail", letter="ABC")

    def test_color_needs_a_letter(self):
        with self.assertRaises(PwaBadgeError):
            self.run_command(command_label, "gmail", color="blue")
        self.assertFalse(self.paths.labels_file.exists())

    def test_line_break_in_the_name_refused(self):
        with self.assertRaises(PwaBadgeError) as error:
            self.run_command(command_label, "gmail", name="Gmail\nExec=other-command")
        self.assertIn("control characters", str(error.exception))
        self.assertFalse(self.paths.labels_file.exists())
        self.assertNotIn("other-command", (self.paths.applications_dir / GMAIL_CHROME).read_text())

    def test_line_break_in_the_letter_refused(self):
        with self.assertRaises(PwaBadgeError):
            self.run_command(command_label, "gmail", letter="\n")

    def test_line_break_in_labels_ini_not_applied(self):
        # a labels.ini edited by hand: a continuation line puts a line break in the value
        self.paths.labels_file.write_text(f"[{GMAIL_CHROME}]\nname = Gmail\n  Exec=other-command\n",
                                          encoding="utf-8")
        self.apply_labels()
        text = (self.paths.applications_dir / GMAIL_CHROME).read_text()
        self.assertNotIn("other-command", text)
        self.assertIn("Name=Gmail Home", text)

    def test_warning_when_the_name_is_no_longer_known(self):
        output = self.run_command(command_label, "gmail", name="Personal mail")
        self.assertIn("no longer a known web app", output)
        self.assertNotIn("no longer a known web app",
                         self.run_command(command_label, "personal", name="Gmail personal"))

    def test_original_name_kept_when_relabelled(self):
        self.run_command(command_label, "gmail", name="Gmail one")
        self.run_command(command_label, "gmail one", name="Gmail two")
        self.assertEqual(self.labels()[GMAIL_CHROME]["original_name"], "Gmail Home")

    def test_unlabel_gives_back_the_name(self):
        self.run_command(command_label, "teams", browser="chrome", name="Teams Personal")
        self.run_command(command_unlabel, "teams personal")
        self.assertEqual(self.desktop_keys(TEAMS_CHROME)["Name"], "Microsoft Teams (PWA)")
        self.assertFalse(self.labels().has_section(TEAMS_CHROME))

    def test_unlabel_without_label(self):
        with self.assertRaises(PwaBadgeError):
            self.run_command(command_unlabel, "gmail")

    def test_label_applied_again_after_the_browser_rewrites_the_pwa(self):
        self.run_command(command_label, "teams", browser="brave", name="Teams Work")
        self.add_pwa(TEAMS_BRAVE, "Microsoft Teams (PWA)")  # what the browser writes on update
        self.apply_labels()
        self.assertEqual(self.desktop_keys(TEAMS_BRAVE)["Name"], "Teams Work")

    @unittest.skipUnless(HAVE_PIL, "Pillow is not installed")
    def test_letter_and_unlabel(self):
        self.run_command(command_label, "gmail", letter="G", color="blue")
        icon = Path(self.desktop_keys(GMAIL_CHROME)["Icon"])
        self.assertTrue(icon.is_relative_to(self.paths.label_icons_dir) and icon.is_file())
        self.assertEqual(self.desktop_keys(GMAIL_CHROME)["Name"], "Gmail Home")
        self.run_command(command_unlabel, "gmail")
        self.assertEqual(self.desktop_keys(GMAIL_CHROME)["Icon"], stem(GMAIL_CHROME))
        self.assertFalse(icon.exists())

    @unittest.skipUnless(HAVE_PIL, "Pillow is not installed")
    def test_letter_applied_again_after_the_browser_rewrites_the_pwa(self):
        self.run_command(command_label, "gmail", letter="G")
        icon = self.desktop_keys(GMAIL_CHROME)["Icon"]
        self.add_pwa(GMAIL_CHROME, "Gmail Home")
        self.apply_labels()
        self.assertEqual(self.desktop_keys(GMAIL_CHROME)["Icon"], icon)

    def test_list(self):
        self.run_command(command_label, "teams", browser="brave", name="Teams Work")
        output = self.run_command(command_list, None)
        self.assertIn("Teams Work", output)
        self.assertIn("Profile 3", output)
        self.assertIn("Microsoft Teams", output)


def notify_args(app_name, body, desktop_entry="", replaces_id=0, hints=None):
    """The arguments of a Notify call, as GLib.Variant.unpack() gives them."""
    all_hints = {"desktop-entry": desktop_entry} if desktop_entry else {}
    all_hints.update(hints or {})
    return app_name, replaces_id, "", "Summary", body, [], all_hints, -1


class FakeWindow:
    def __init__(self, instance, group=""):
        self.instance, self.group = instance, group

    def get_class_instance_name(self):
        return self.instance

    def get_class_group_name(self):
        return self.group


class FakeScreen:
    def __init__(self):
        self.active = None

    def get_active_window(self):
        return self.active


class FakeDock:
    """The dock replaced by a list of (desktop id, count)."""

    def __init__(self):
        self.sent = []

    def show_badge(self, pwa):
        self.sent.append((pwa.desktop_id, pwa.count))


class ServiceTest(TempHome):
    """The service without D-Bus nor Wnck: a fake screen and a fake dock."""

    def setUp(self):
        super().setUp()
        self.add_pwa(TEAMS_BRAVE, "Teams Work")
        self.add_pwa(TEAMS_CHROME, "Teams Personal")
        self.add_pwa(GMAIL_CHROME, "Gmail")
        self.make_service(FakeScreen())

    def make_service(self, screen):
        self.screen = screen
        self.dock = FakeDock()
        self.sent = self.dock.sent
        self.focus_bus = mock.Mock()
        self.list_bus = mock.Mock()
        self.focus = FocusTracker(self.focus_bus, screen, on_change=lambda: self.service.on_focus_changed())
        self.service = BadgeService(self.paths, self.dock, GnomeNotificationList(self.list_bus), self.focus)
        self.service.rescan()
        self.sent.clear()

    def notify(self, *args, sender="", serial=0, **kwargs):
        self.service.on_notify(Notification.from_notify_args(*notify_args(*args, **kwargs)), sender, serial)

    def notify_and_reply(self, notification_id, *args, sender=":1.80", serial=5, **kwargs):
        self.notify(*args, sender=sender, serial=serial, **kwargs)
        self.service.on_notify_reply(sender, serial, notification_id)

    def focus_window(self, window):
        self.screen.active = window
        self.focus.on_active_window_changed(None, None)

    def closed_ids(self):
        """The ids of the CloseNotification calls sent to GNOME Shell."""
        ids = []
        for call in self.list_bus.call.call_args_list:
            name, path, interface, method, parameters = call.args[:5]
            self.assertEqual((name, path, interface, method),
                             ("org.gnome.Shell", "/org/freedesktop/Notifications",
                              "org.freedesktop.Notifications", "CloseNotification"))
            ids.append(parameters.unpack()[0])
        return ids

    def count(self, desktop_id):
        return self.service.pwas[desktop_id].count

    def notification_ids(self, desktop_id):
        return self.service.pwas[desktop_id].notification_ids


class OnNotifyTest(ServiceTest):
    def test_brave_and_chrome_counted_apart(self):
        self.notify("Brave", "teams.microsoft.com.mcas.ms\n\nHi", "brave-browser")
        self.notify("Google Chrome", "teams.cloud.microsoft\n\nHi", "google-chrome")
        self.notify("Google Chrome", "teams.cloud.microsoft\n\nHi again", "google-chrome")
        self.assertEqual(self.count(TEAMS_BRAVE), 1)
        self.assertEqual(self.count(TEAMS_CHROME), 2)
        self.assertEqual(self.sent[-1], (TEAMS_CHROME, 2))

    def test_two_web_apps_of_one_browser(self):
        self.notify("Google Chrome", "mail.google.com\n\nNew mail", "google-chrome")
        self.assertEqual(self.count(GMAIL_CHROME), 1)
        self.assertEqual(self.count(TEAMS_CHROME), 0)

    def test_other_site_ignored(self):
        self.notify("Google Chrome", "github.com\n\nReview requested", "google-chrome")
        self.notify("Google Chrome", "notteams.microsoft.com.evil\n\nHi", "google-chrome")
        self.assertEqual(self.sent, [])

    def test_other_browser_ignored(self):
        self.notify("Firefox", "teams.cloud.microsoft\n\nHi", "firefox")
        self.notify("Microsoft Edge", "mail.google.com\n\nHi", "microsoft-edge")
        self.assertEqual(self.sent, [])

    def test_browser_from_the_desktop_entry_hint(self):
        self.notify("", "teams.cloud.microsoft\n\nHi", "google-chrome")
        self.assertEqual(self.count(TEAMS_CHROME), 1)

    def test_focused_pwa_not_counted(self):
        self.screen.active = FakeWindow("crx_ompifgpmddkgmclendfeacglnodjjndh", "Google-chrome")
        self.notify("Google Chrome", "teams.cloud.microsoft\n\nHi", "google-chrome")
        self.assertEqual(self.count(TEAMS_CHROME), 0)
        self.notify("Brave", "teams.microsoft.com\n\nHi", "brave-browser")
        self.assertEqual(self.count(TEAMS_BRAVE), 1)

    def test_focus_of_a_native_wayland_window(self):
        self.screen.active = FakeWindow("", "chrome-ompifgpmddkgmclendfeacglnodjjndh-Default")
        self.notify("Google Chrome", "teams.cloud.microsoft\n\nHi", "google-chrome")
        self.assertEqual(self.count(TEAMS_CHROME), 0)

    def test_no_screen(self):
        self.make_service(None)
        self.notify("Google Chrome", "teams.cloud.microsoft\n\nHi", "google-chrome")
        self.assertEqual(self.count(TEAMS_CHROME), 1)

    def test_replacing_notification_not_counted(self):
        self.notify("Google Chrome", "teams.cloud.microsoft\n\nHi", "google-chrome", replaces_id=7)
        self.assertEqual(self.count(TEAMS_CHROME), 0)

    def test_copy_sent_again_by_gnome_shell_ignored(self):
        self.notify("Google Chrome", "teams.cloud.microsoft\n\nHi", "google-chrome",
                    hints={"x-shell-sender": ":1.42", "x-shell-sender-pid": 1234})
        self.assertEqual(self.count(TEAMS_CHROME), 0)

    def test_focus_clears_the_badge(self):
        self.notify("Google Chrome", "teams.cloud.microsoft\n\nHi", "google-chrome")
        self.notify("Brave", "teams.microsoft.com\n\nHi", "brave-browser")
        self.focus_window(FakeWindow("crx_ompifgpmddkgmclendfeacglnodjjndh"))
        self.assertEqual(self.count(TEAMS_CHROME), 0)
        self.assertEqual(self.count(TEAMS_BRAVE), 1)
        self.assertEqual(self.sent[-1], (TEAMS_CHROME, 0))

    def test_resend_only_the_badges(self):
        self.notify("Brave", "teams.microsoft.com\n\nHi", "brave-browser")
        self.sent.clear()
        self.service.resend_badges()
        self.assertEqual(self.sent, [(TEAMS_BRAVE, 1)])

    def test_rescan_keeps_the_counts_and_clears_removed_pwas(self):
        self.notify("Brave", "teams.microsoft.com\n\nHi", "brave-browser")
        self.notify("Google Chrome", "mail.google.com\n\nHi", "google-chrome")
        (self.paths.applications_dir / GMAIL_CHROME).unlink()
        self.sent.clear()
        self.service.rescan()
        self.assertEqual(self.count(TEAMS_BRAVE), 1)
        self.assertNotIn(GMAIL_CHROME, self.service.pwas)
        self.assertIn((GMAIL_CHROME, 0), self.sent)


class CloseNotificationsTest(ServiceTest):
    """The notifications of a PWA are removed from the GNOME notification list when it gets the focus."""

    def focus_teams_chrome(self):
        self.focus_window(FakeWindow("crx_ompifgpmddkgmclendfeacglnodjjndh"))

    def test_focus_closes_the_notifications_of_the_pwa_only(self):
        self.notify_and_reply(41, "Google Chrome", "teams.cloud.microsoft\n\nHi", "google-chrome", serial=5)
        self.notify_and_reply(42, "Google Chrome", "teams.cloud.microsoft\n\nHi", "google-chrome", serial=6)
        self.notify_and_reply(43, "Brave", "teams.microsoft.com\n\nHi", "brave-browser", sender=":1.90", serial=5)
        self.focus_teams_chrome()
        self.assertEqual(self.closed_ids(), [41, 42])
        self.assertEqual(self.notification_ids(TEAMS_CHROME), set())
        self.assertEqual(self.notification_ids(TEAMS_BRAVE), {43})
        self.list_bus.call.reset_mock()
        self.focus.on_active_window_changed(None, None)
        self.assertEqual(self.closed_ids(), [])

    def test_notification_received_with_the_focus_closed_at_the_next_focus(self):
        self.screen.active = FakeWindow("crx_ompifgpmddkgmclendfeacglnodjjndh")
        self.notify_and_reply(41, "Google Chrome", "teams.cloud.microsoft\n\nHi", "google-chrome")
        self.assertEqual(self.count(TEAMS_CHROME), 0)
        self.focus_window(FakeWindow("gnome-terminal-server"))
        self.assertEqual(self.closed_ids(), [])
        self.focus_teams_chrome()
        self.assertEqual(self.closed_ids(), [41])

    def test_replacing_notification_keeps_its_id(self):
        self.notify_and_reply(41, "Google Chrome", "teams.cloud.microsoft\n\nHi", "google-chrome", serial=5)
        self.notify_and_reply(41, "Google Chrome", "teams.cloud.microsoft\n\nHi", "google-chrome", serial=6,
                              replaces_id=41)
        self.focus_teams_chrome()
        self.assertEqual(self.closed_ids(), [41])

    def test_other_answers_ignored(self):
        self.notify("Google Chrome", "github.com\n\nReview", "google-chrome", sender=":1.80", serial=5)
        self.assertEqual(len(self.service.pending), 0)
        self.service.on_notify_reply(":1.80", 5, 41)
        self.service.on_notify_reply(":1.80", 99, 42)
        self.focus_teams_chrome()
        self.assertEqual(self.closed_ids(), [])

    def test_keep_notifications(self):
        self.service.close_notifications = False
        self.notify_and_reply(41, "Google Chrome", "teams.cloud.microsoft\n\nHi", "google-chrome")
        self.focus_teams_chrome()
        self.assertEqual(self.closed_ids(), [])
        self.assertEqual(self.sent[-1], (TEAMS_CHROME, 0))
        self.assertEqual(self.notification_ids(TEAMS_CHROME), set())

    def test_pending_calls_bounded(self):
        for serial in range(MAX_PENDING + 10):
            self.notify("Google Chrome", "teams.cloud.microsoft\n\nHi", "google-chrome", sender=":1.80",
                        serial=serial)
        self.assertEqual(len(self.service.pending), MAX_PENDING)
        self.assertNotIn((":1.80", 0), self.service.pending)

    def test_rescan_keeps_the_ids(self):
        self.notify_and_reply(41, "Google Chrome", "teams.cloud.microsoft\n\nHi", "google-chrome")
        self.service.rescan()
        self.focus_teams_chrome()
        self.assertEqual(self.closed_ids(), [41])

    def test_gnome_shell_restart_forgets_the_ids(self):
        self.notify_and_reply(41, "Google Chrome", "teams.cloud.microsoft\n\nHi", "google-chrome")
        self.notify("Google Chrome", "teams.cloud.microsoft\n\nHi", "google-chrome", sender=":1.80", serial=6)
        self.service.on_shell_restarted()
        self.assertEqual(len(self.service.pending), 0)
        self.focus_teams_chrome()
        self.assertEqual(self.closed_ids(), [])

    def test_close_failure_only_logged(self):
        connection = mock.Mock()
        connection.call_finish.side_effect = GLib.Error("No such name")
        with mock.patch.object(notification_list_module, "log") as log:
            GnomeNotificationList.on_closed(connection, None)
        log.debug.assert_called_once()


class ClickTest(ServiceTest):
    """A click on a notification clears the badge of its PWA, whatever the focus says."""

    def test_click_clears_the_badge_and_closes_the_other_notifications(self):
        self.notify_and_reply(41, "Google Chrome", "teams.cloud.microsoft\n\nHi", "google-chrome", serial=5)
        self.notify_and_reply(42, "Google Chrome", "teams.cloud.microsoft\n\nHi", "google-chrome", serial=6)
        self.notify_and_reply(43, "Brave", "teams.microsoft.com\n\nHi", "brave-browser", sender=":1.90", serial=5)
        self.service.on_action_invoked(42)
        self.assertEqual(self.count(TEAMS_CHROME), 0)
        self.assertEqual(self.sent[-1], (TEAMS_CHROME, 0))
        # GNOME Shell removes the clicked notification itself
        self.assertEqual(self.closed_ids(), [41])
        self.assertEqual(self.count(TEAMS_BRAVE), 1)
        self.assertEqual(self.notification_ids(TEAMS_BRAVE), {43})

    def test_click_on_another_notification_ignored(self):
        self.notify_and_reply(41, "Google Chrome", "teams.cloud.microsoft\n\nHi", "google-chrome")
        self.sent.clear()
        self.service.on_action_invoked(99)
        self.assertEqual(self.count(TEAMS_CHROME), 1)
        self.assertEqual(self.sent, [])
        self.assertEqual(self.closed_ids(), [])

    def test_click_with_keep_notifications(self):
        self.service.close_notifications = False
        self.notify_and_reply(41, "Google Chrome", "teams.cloud.microsoft\n\nHi", "google-chrome", serial=5)
        self.notify_and_reply(42, "Google Chrome", "teams.cloud.microsoft\n\nHi", "google-chrome", serial=6)
        self.service.on_action_invoked(41)
        self.assertEqual(self.count(TEAMS_CHROME), 0)
        self.assertEqual(self.closed_ids(), [])

    def test_closed_notification_forgotten(self):
        self.notify_and_reply(41, "Google Chrome", "teams.cloud.microsoft\n\nHi", "google-chrome")
        self.service.on_notification_closed(41)
        self.assertEqual(self.notification_ids(TEAMS_CHROME), set())
        # its badge stays until the PWA is opened
        self.assertEqual(self.count(TEAMS_CHROME), 1)
        self.service.on_action_invoked(41)
        self.assertEqual(self.count(TEAMS_CHROME), 1)


class ShellFocusTest(ServiceTest):
    """The focus given by the GNOME Shell extension, in place of Wnck."""

    NATIVE_TEAMS_CHROME = ["chrome-ompifgpmddkgmclendfeacglnodjjndh-Default"]

    def focus_changed(self, ids):
        self.focus.on_shell_focus_changed(None, ":1.5", FOCUS_PATH, FOCUS_INTERFACE, "FocusChanged",
                                          GLib.Variant("(as)", (ids,)))

    def test_focus_of_a_native_wayland_window_clears_the_badge(self):
        self.notify("Google Chrome", "teams.cloud.microsoft\n\nHi", "google-chrome")
        self.focus_changed(self.NATIVE_TEAMS_CHROME)
        self.assertEqual(self.count(TEAMS_CHROME), 0)
        self.assertEqual(self.sent[-1], (TEAMS_CHROME, 0))

    def test_focused_pwa_not_counted(self):
        self.focus_changed(self.NATIVE_TEAMS_CHROME)
        self.notify("Google Chrome", "teams.cloud.microsoft\n\nHi", "google-chrome")
        self.assertEqual(self.count(TEAMS_CHROME), 0)
        self.focus_changed(["org.gnome.Terminal"])
        self.notify("Google Chrome", "teams.cloud.microsoft\n\nHi", "google-chrome")
        self.assertEqual(self.count(TEAMS_CHROME), 1)

    def test_wnck_ignored_once_the_extension_answers(self):
        self.notify("Google Chrome", "teams.cloud.microsoft\n\nHi", "google-chrome")
        self.focus_changed(["org.gnome.Terminal"])
        # the last XWayland window, still active for Wnck
        self.focus_window(FakeWindow("crx_ompifgpmddkgmclendfeacglnodjjndh"))
        self.assertEqual(self.count(TEAMS_CHROME), 1)

    def test_get_focus_answer(self):
        connection = mock.Mock()
        connection.call_finish.return_value = GLib.Variant("(as)", (self.NATIVE_TEAMS_CHROME,))
        self.focus.on_get_focus(connection, None)
        self.assertTrue(self.focus.uses_shell_extension)
        self.assertEqual(self.focus.focused_ids(), set(self.NATIVE_TEAMS_CHROME))

    def test_extension_missing_keeps_wnck(self):
        connection = mock.Mock()
        connection.call_finish.side_effect = GLib.Error("No such interface")
        with mock.patch.object(focus_module, "log") as log:
            self.focus.on_get_focus(connection, None)
        self.assertFalse(self.focus.uses_shell_extension)
        log.warning.assert_not_called()
        self.notify("Google Chrome", "teams.cloud.microsoft\n\nHi", "google-chrome")
        self.focus_window(FakeWindow("crx_ompifgpmddkgmclendfeacglnodjjndh"))
        self.assertEqual(self.count(TEAMS_CHROME), 0)

    def test_warning_without_extension_nor_x11(self):
        self.make_service(None)
        connection = mock.Mock()
        connection.call_finish.side_effect = GLib.Error("No such interface")
        with mock.patch.object(focus_module, "log") as log:
            self.focus.on_get_focus(connection, None)
        log.warning.assert_called_once()

    def test_shell_appeared_asks_the_focus(self):
        self.focus.ask_shell_focus()
        name, path, interface, method = self.focus_bus.call.call_args.args[:4]
        self.assertEqual((name, path, interface, method),
                         ("org.gnome.Shell", FOCUS_PATH, FOCUS_INTERFACE, "GetFocus"))

    def test_gnome_shell_restart_goes_back_to_wnck(self):
        self.focus_changed(self.NATIVE_TEAMS_CHROME)
        self.service.on_shell_restarted()
        self.assertFalse(self.focus.uses_shell_extension)
        self.screen.active = FakeWindow("crx_ompifgpmddkgmclendfeacglnodjjndh")
        self.notify("Google Chrome", "teams.cloud.microsoft\n\nHi", "google-chrome")
        self.assertEqual(self.count(TEAMS_CHROME), 0)


class OnFilterTest(ServiceTest):
    """The GDBus filter of the monitor connection, with real D-Bus messages."""

    def setUp(self):
        super().setUp()
        patcher = mock.patch.object(monitor_module.GLib, "idle_add")
        self.idle_add = patcher.start()
        self.addCleanup(patcher.stop)
        self.listener = mock.Mock()
        self.disconnected = mock.Mock()
        self.monitor = NotificationMonitor(self.listener, on_disconnected=self.disconnected)

    def run_main_loop(self):
        """Run the callbacks handed to the main loop."""
        for call in self.idle_add.call_args_list:
            callback, = call.args
            self.assertIs(callback(), GLib.SOURCE_REMOVE)

    @staticmethod
    def notify_message(*args, **kwargs):
        message = Gio.DBusMessage.new_method_call(
            "org.freedesktop.Notifications", "/org/freedesktop/Notifications", "org.freedesktop.Notifications",
            "Notify")
        app_name, replaces_id, icon, summary, body, actions, hints, timeout = notify_args(*args, **kwargs)
        hints = {key: GLib.Variant("s", value) if isinstance(value, str) else GLib.Variant("i", value)
                 for key, value in hints.items()}
        message.set_body(GLib.Variant(NOTIFY_SIGNATURE,
                                      (app_name, replaces_id, icon, summary, body, actions, hints, timeout)))
        return message

    def test_notify_handed_to_the_main_loop_and_dropped(self):
        monitor = NotificationMonitor(self.service, on_disconnected=self.disconnected)
        message = self.notify_message("Google Chrome", "teams.cloud.microsoft\n\nHi", "google-chrome")
        message.set_sender(":1.80")
        message.set_serial(5)
        self.assertIsNone(monitor.filter(None, message, True))
        self.assertEqual(self.count(TEAMS_CHROME), 0)
        self.run_main_loop()
        self.assertEqual(self.count(TEAMS_CHROME), 1)
        self.assertIn((":1.80", 5), self.service.pending)

    @staticmethod
    def reply(destination, reply_serial, body):
        call = Gio.DBusMessage.new_method_call("org.freedesktop.Notifications", "/org/freedesktop/Notifications",
                                               "org.freedesktop.Notifications", "Notify")
        call.set_serial(reply_serial)
        call.set_sender(destination)
        message = call.new_method_reply()
        message.set_body(body)
        return message

    def test_notify_answer_handed_to_the_main_loop_and_dropped(self):
        message = self.reply(":1.80", 5, GLib.Variant("(u)", (41,)))
        self.assertIsNone(self.monitor.filter(None, message, True))
        self.run_main_loop()
        self.listener.on_notify_reply.assert_called_once_with(":1.80", 5, 41)

    def test_other_answers_dropped_unread(self):
        message = self.reply(":1.80", 5, GLib.Variant("(as)", (["body"],)))
        self.assertIsNone(self.monitor.filter(None, message, True))
        self.idle_add.assert_not_called()

    def test_answers_to_the_own_calls_kept(self):
        connection = mock.Mock()
        connection.get_unique_name.return_value = ":1.99"
        message = self.reply(":1.99", 1, GLib.Variant("(u)", (3,)))
        self.assertIs(self.monitor.filter(connection, message, True), message)
        self.idle_add.assert_not_called()

    def test_other_method_calls_dropped_unread(self):
        message = Gio.DBusMessage.new_method_call(
            "org.freedesktop.Notifications", "/org/freedesktop/Notifications", "org.freedesktop.Notifications",
            "CloseNotification")
        message.set_body(GLib.Variant("(u)", (3,)))
        self.assertIsNone(self.monitor.filter(None, message, True))
        self.idle_add.assert_not_called()

    def test_notify_with_another_signature_dropped_unread(self):
        message = Gio.DBusMessage.new_method_call(
            "org.freedesktop.Notifications", "/org/freedesktop/Notifications", "org.freedesktop.Notifications",
            "Notify")
        message.set_body(GLib.Variant("(s)", ("bad",)))
        self.assertIsNone(self.monitor.filter(None, message, True))
        self.idle_add.assert_not_called()

    @staticmethod
    def notification_signal(member, body):
        message = Gio.DBusMessage.new_signal("/org/freedesktop/Notifications", "org.freedesktop.Notifications",
                                             member)
        message.set_body(body)
        return message

    def test_click_handed_to_the_main_loop_and_dropped(self):
        message = self.notification_signal("ActionInvoked", GLib.Variant("(us)", (41, "default")))
        self.assertIsNone(self.monitor.filter(None, message, True))
        self.run_main_loop()
        self.listener.on_action_invoked.assert_called_once_with(41)

    def test_notification_closed_handed_to_the_main_loop_and_dropped(self):
        message = self.notification_signal("NotificationClosed", GLib.Variant("(uu)", (41, 2)))
        self.assertIsNone(self.monitor.filter(None, message, True))
        self.run_main_loop()
        self.listener.on_notification_closed.assert_called_once_with(41)

    def test_other_notification_signals_dropped_unread(self):
        for message in (self.notification_signal("ActionInvoked", GLib.Variant("(s)", ("bad",))),
                        self.notification_signal("ActivationToken", GLib.Variant("(us)", (41, "token")))):
            self.assertIsNone(self.monitor.filter(None, message, True))
        self.idle_add.assert_not_called()

    def test_replies_and_signals_kept(self):
        signal = Gio.DBusMessage.new_signal("/org/freedesktop/DBus", "org.freedesktop.DBus", "NameAcquired")
        self.assertIs(self.monitor.filter(None, signal, True), signal)
        outgoing = self.notify_message("Google Chrome", "teams.cloud.microsoft\n\nHi", "google-chrome")
        self.assertIs(self.monitor.filter(None, outgoing, False), outgoing)
        self.idle_add.assert_not_called()

    def test_connection_closed_reported(self):
        self.monitor.on_closed(None, True, None)
        self.disconnected.assert_called_once_with("")
        self.monitor.on_closed(None, True, GLib.Error("Underlying GIOStream returned 0 bytes"))
        self.disconnected.assert_called_with("Underlying GIOStream returned 0 bytes")


class DockTest(TempHome):
    def test_launcher_entry_signal(self):
        self.add_pwa(GMAIL_CHROME, "Gmail")
        pwa = self.known_pwas()[GMAIL_CHROME]
        pwa.count = 3
        bus = mock.Mock()
        dock = Dock(bus)
        dock.show_badge(pwa)
        _destination, path, interface, signal, parameters = bus.emit_signal.call_args.args
        self.assertEqual(interface, "com.canonical.Unity.LauncherEntry")
        self.assertEqual(signal, "Update")
        self.assertRegex(path, r"^/com/canonical/unity/launcherentry/pwabadge_[A-Za-z0-9_]+$")
        self.assertEqual(parameters.unpack(), (f"application://{GMAIL_CHROME}",
                                               {"count": 3, "count-visible": True}))
        pwa.count = 0
        dock.show_badge(pwa)
        self.assertEqual(bus.emit_signal.call_args.args[4].unpack()[1], {"count": 0, "count-visible": False})


if __name__ == "__main__":
    unittest.main()
