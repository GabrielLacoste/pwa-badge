"""Unit tests of pwa-badge. Run: python3 -m unittest -v

The session bus, the dock and the window focus are replaced by fakes: the tests need
neither a desktop session nor a dock. They use temporary directories, never your own
~/.local/share/applications or ~/.config/pwa-badge.
"""

import argparse
import contextlib
import importlib.machinery
import importlib.util
import io
import logging
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from gi.repository import Gio, GLib

HERE = Path(__file__).resolve().parent
_loader = importlib.machinery.SourceFileLoader("pwa_badge", str(HERE / "pwa-badge.py"))
_spec = importlib.util.spec_from_loader("pwa_badge", _loader)
pb = importlib.util.module_from_spec(_spec)
sys.modules["pwa_badge"] = pb  # dataclasses look up their module
_loader.exec_module(pb)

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
    browser, app_id, profile = pb.DESKTOP_RE.match(desktop_id).groups()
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
    """Points every path of pwa-badge to a temporary directory."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        paths = {
            "APPLICATIONS_DIR": root / "applications",
            "ICONS_DIR": root / "icons",
            "CONFIG_DIR": root / "config",
            "CONFIG_FILE": root / "config" / "apps.ini",
            "LABELS_FILE": root / "config" / "labels.ini",
            "LABEL_ICONS_DIR": root / "icons" / "pwa-badge",
        }
        for name, value in paths.items():
            patcher = mock.patch.object(pb, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        pb.APPLICATIONS_DIR.mkdir()
        pb.CONFIG_DIR.mkdir()
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)

    def add_pwa(self, desktop_id, name, icon=None):
        path = pb.APPLICATIONS_DIR / desktop_id
        path.write_text(desktop_text(desktop_id, name, icon), encoding="utf-8")
        path.chmod(0o600)
        return path

    def add_icon(self, name, size):
        from PIL import Image
        directory = pb.ICONS_DIR / "hicolor" / f"{size}x{size}" / "apps"
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f"{name}.png"
        Image.new("RGBA", (size, size), (80, 80, 200, 255)).save(path)
        return path

    def write_config(self, text):
        pb.CONFIG_FILE.write_text(text, encoding="utf-8")

    def desktop_keys(self, desktop_id):
        return pb.read_desktop(pb.APPLICATIONS_DIR / desktop_id)


class NotificationHostTest(unittest.TestCase):
    def test_host_alone(self):
        self.assertEqual(pb.notification_host("teams.cloud.microsoft\n\nNew message"), "teams.cloud.microsoft")

    def test_scheme_path_and_port_removed(self):
        self.assertEqual(pb.notification_host("https://mail.google.com/mail/u/0\nHi"), "mail.google.com")
        self.assertEqual(pb.notification_host("http://localhost:8080/app\nHi"), "localhost")

    def test_case_and_spaces(self):
        self.assertEqual(pb.notification_host("  Teams.Cloud.Microsoft  \nx"), "teams.cloud.microsoft")

    def test_empty_body(self):
        self.assertEqual(pb.notification_host(""), "")


class AppMatchesTest(unittest.TestCase):
    def setUp(self):
        self.teams = pb.App.from_config("Microsoft Teams", "Teams", "teams.cloud.microsoft Teams.Microsoft.com")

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
    def test_built_in_apps(self):
        titles = [app.title for app in pb.load_apps()]
        for title in ("Microsoft Teams", "Outlook", "Gmail", "Proton Mail"):
            self.assertIn(title, titles)

    def test_config_adds_an_app(self):
        self.write_config("[GitLab]\nname = gitlab\nhosts = gitlab.com\n")
        gitlab = next(app for app in pb.load_apps() if app.title == "GitLab")
        self.assertTrue(gitlab.matches("gitlab.com"))

    def test_config_replaces_a_built_in_app(self):
        self.write_config("[Gmail]\nname = courriel\nhosts = mail.example.org\n")
        gmail = next(app for app in pb.load_apps() if app.title == "Gmail")
        self.assertEqual(gmail.name, "courriel")
        self.assertFalse(gmail.matches("mail.google.com"))

    def test_incomplete_entry_ignored(self):
        self.write_config("[Broken]\nname = broken\n")
        self.assertNotIn("Broken", [app.title for app in pb.load_apps()])

    def test_invalid_config_keeps_the_built_in_apps(self):
        self.write_config("this is not an ini file\n")
        self.assertIn("Gmail", [app.title for app in pb.load_apps()])


class FindPwasTest(TempHome):
    def test_known_web_apps_found(self):
        self.add_pwa(TEAMS_BRAVE, "Microsoft Teams (PWA)")
        self.add_pwa(TEAMS_CHROME, "Microsoft Teams (PWA)")
        self.add_pwa(GMAIL_CHROME, "Gmail Home")
        pwas = pb.find_pwas(pb.load_apps())
        self.assertEqual(set(pwas), {TEAMS_BRAVE, TEAMS_CHROME, GMAIL_CHROME})
        self.assertEqual(pwas[TEAMS_BRAVE].browser, "brave")
        self.assertEqual(pwas[GMAIL_CHROME].browser, "chrome")
        self.assertEqual(pwas[GMAIL_CHROME].installed.profile, "Profile_3")
        self.assertEqual(pwas[GMAIL_CHROME].app.title, "Gmail")

    def test_installed_pwa(self):
        self.add_pwa(TEAMS_BRAVE, "Microsoft Teams (PWA)")
        [pwa] = pb.installed_pwas()
        self.assertEqual(pwa.path, pb.APPLICATIONS_DIR / TEAMS_BRAVE)
        self.assertEqual((pwa.desktop_id, pwa.stem, pwa.app_id, pwa.name),
                         (TEAMS_BRAVE, stem(TEAMS_BRAVE), "oiocllghmdadfpahmllbbhkgjfmaidmm", "Microsoft Teams (PWA)"))

    def test_window_ids(self):
        self.add_pwa(TEAMS_BRAVE, "Microsoft Teams (PWA)")
        pwa = pb.find_pwas(pb.load_apps())[TEAMS_BRAVE]
        self.assertEqual(pwa.window_ids, {"crx_oiocllghmdadfpahmllbbhkgjfmaidmm",
                                          "brave-oiocllghmdadfpahmllbbhkgjfmaidmm-Default"})

    def test_unknown_web_app_ignored(self):
        self.add_pwa(BITWARDEN_BRAVE, "Bitwarden")
        self.assertEqual(pb.find_pwas(pb.load_apps()), {})

    def test_other_desktop_files_ignored(self):
        (pb.APPLICATIONS_DIR / "teams-for-linux.desktop").write_text("[Desktop Entry]\nName=Teams for Linux\n")
        (pb.APPLICATIONS_DIR / "chrome-notanappid-Default.desktop").write_text("[Desktop Entry]\nName=Teams\n")
        self.assertEqual(pb.find_pwas(pb.load_apps()), {})

    def test_broken_desktop_file_ignored(self):
        (pb.APPLICATIONS_DIR / TEAMS_BRAVE).write_bytes(b"\xff\xfe not utf-8 \x00")
        self.assertEqual(pb.find_pwas(pb.load_apps()), {})

    def test_name_from_the_desktop_entry_section(self):
        # "New window" in [Desktop Action New] must not be taken as the name
        self.add_pwa(TEAMS_BRAVE, "Microsoft Teams (PWA)")
        self.assertEqual(self.desktop_keys(TEAMS_BRAVE)["Name"], "Microsoft Teams (PWA)")


class SetDesktopKeysTest(TempHome):
    def test_only_the_desktop_entry_section_changes(self):
        path = self.add_pwa(TEAMS_BRAVE, "Microsoft Teams (PWA)")
        self.assertTrue(pb.set_desktop_keys(path, {"Name": "Teams Work"}))
        text = path.read_text(encoding="utf-8")
        self.assertIn("Name=Teams Work\n", text)
        self.assertIn("Name=New window\n", text)
        self.assertNotIn("Microsoft Teams (PWA)", text)

    def test_mode_kept(self):
        path = self.add_pwa(TEAMS_BRAVE, "Microsoft Teams (PWA)")
        pb.set_desktop_keys(path, {"Name": "Teams Work"})
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

    def test_no_write_when_nothing_changes(self):
        path = self.add_pwa(TEAMS_BRAVE, "Microsoft Teams (PWA)")
        before = path.stat().st_mtime_ns
        self.assertFalse(pb.set_desktop_keys(path, {"Name": "Microsoft Teams (PWA)"}))
        self.assertEqual(path.stat().st_mtime_ns, before)

    def test_missing_key_added(self):
        path = pb.APPLICATIONS_DIR / TEAMS_BRAVE
        path.write_text("[Desktop Entry]\nType=Application\nName=Teams\n", encoding="utf-8")
        self.assertTrue(pb.set_desktop_keys(path, {"Icon": "/tmp/icon.png"}))
        self.assertEqual(pb.read_desktop(path)["Icon"], "/tmp/icon.png")

    def test_no_temporary_file_left(self):
        path = self.add_pwa(TEAMS_BRAVE, "Microsoft Teams (PWA)")
        pb.set_desktop_keys(path, {"Name": "Teams Work"})
        self.assertEqual([p.name for p in pb.APPLICATIONS_DIR.iterdir()], [TEAMS_BRAVE])


class CheckLabelTextTest(unittest.TestCase):
    def test_accepted(self):
        for value in ("Teams Work", "É", "Équipe Thalès 2", "#00783c", ""):
            with self.subTest(value=value):
                pb.check_label_text(value, "--name")

    def test_control_characters_refused(self):
        for value in ("Gmail\nExec=other", "Gmail\rExec=x", "tab\there", "nul\x00", "zero​width",
                      "line separator", "para graph"):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    pb.check_label_text(value, "--name")


@unittest.skipUnless(HAVE_PIL, "Pillow is not installed")
class IconTest(TempHome):
    def test_largest_hicolor_icon(self):
        self.add_icon(stem(TEAMS_BRAVE), 128)
        largest = self.add_icon(stem(TEAMS_BRAVE), 512)
        self.add_icon(stem(TEAMS_BRAVE), 32)
        self.assertEqual(pb.resolve_icon(stem(TEAMS_BRAVE)), largest)

    def test_absolute_icon(self):
        path = self.add_icon("other", 64)
        self.assertEqual(pb.resolve_icon(str(path)), path)
        self.assertIsNone(pb.resolve_icon(f"{path}.missing"))

    def test_icon_not_found(self):
        self.assertIsNone(pb.resolve_icon("nothing-here"))
        self.assertIsNone(pb.resolve_icon(""))

    def test_label_icon_made_once(self):
        self.add_icon(stem(TEAMS_BRAVE), 256)
        first = pb.label_icon(stem(TEAMS_BRAVE), stem(TEAMS_BRAVE), "W", "green")
        self.assertTrue(first.is_relative_to(pb.LABEL_ICONS_DIR))
        from PIL import Image
        with Image.open(first) as image:
            self.assertEqual(image.size, (512, 512))
            # the label background (under its white border, above the letter), and the icon
            self.assertEqual(image.getpixel((384, 282))[:3], (0, 128, 0))
            self.assertEqual(image.getpixel((10, 10))[:3], (80, 80, 200))
        before = first.stat().st_mtime_ns
        self.assertEqual(pb.label_icon(stem(TEAMS_BRAVE), stem(TEAMS_BRAVE), "W", "green"), first)
        self.assertEqual(first.stat().st_mtime_ns, before)

    def test_label_icon_per_letter_and_color(self):
        self.add_icon(stem(TEAMS_BRAVE), 64)

        def icon(letter, color):
            return pb.label_icon(stem(TEAMS_BRAVE), stem(TEAMS_BRAVE), letter, color)

        self.assertNotEqual(icon("W", "green"), icon("P", "green"))
        self.assertNotEqual(icon("W", "green"), icon("W", "#ff0000"))

    def test_label_icon_bad_color(self):
        self.add_icon(stem(TEAMS_BRAVE), 64)
        self.assertIsNone(pb.label_icon(stem(TEAMS_BRAVE), stem(TEAMS_BRAVE), "W", "not-a-color"))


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
            command(args)
        return output.getvalue()

    def test_ambiguous_name(self):
        with self.assertRaises(SystemExit) as error:
            self.run_command(pb.command_label, "teams", name="Teams Work")
        self.assertIn(TEAMS_BRAVE, str(error.exception.code))
        self.assertIn(TEAMS_CHROME, str(error.exception.code))

    def test_unknown_pwa(self):
        with self.assertRaises(SystemExit):
            self.run_command(pb.command_label, "slack", name="Slack")

    def test_pwa_by_desktop_file_or_app_id(self):
        self.assertEqual(pb.find_pwa(TEAMS_CHROME, None).desktop_id, TEAMS_CHROME)
        self.assertEqual(pb.find_pwa(stem(TEAMS_CHROME), None).desktop_id, TEAMS_CHROME)
        self.assertEqual(pb.find_pwa("ompifgpmddkgmclendfeacglnodjjndh", None).desktop_id, TEAMS_CHROME)

    def test_rename(self):
        self.run_command(pb.command_label, "teams", browser="brave", name="Teams Work")
        self.assertEqual(self.desktop_keys(TEAMS_BRAVE)["Name"], "Teams Work")
        self.assertEqual(self.desktop_keys(TEAMS_CHROME)["Name"], "Microsoft Teams (PWA)")
        self.assertEqual(pb.read_labels()[TEAMS_BRAVE]["original_name"], "Microsoft Teams (PWA)")

    def test_options_required(self):
        with self.assertRaises(SystemExit):
            self.run_command(pb.command_label, "gmail")

    def test_letter_length(self):
        with self.assertRaises(SystemExit):
            self.run_command(pb.command_label, "gmail", letter="ABC")

    def test_color_needs_a_letter(self):
        with self.assertRaises(SystemExit):
            self.run_command(pb.command_label, "gmail", color="blue")
        self.assertFalse(pb.LABELS_FILE.exists())

    def test_line_break_in_the_name_refused(self):
        with self.assertRaises(SystemExit) as error:
            self.run_command(pb.command_label, "gmail", name="Gmail\nExec=other-command")
        self.assertIn("control characters", str(error.exception.code))
        self.assertFalse(pb.LABELS_FILE.exists())
        self.assertNotIn("other-command", (pb.APPLICATIONS_DIR / GMAIL_CHROME).read_text())

    def test_line_break_in_the_letter_refused(self):
        with self.assertRaises(SystemExit):
            self.run_command(pb.command_label, "gmail", letter="\n")

    def test_line_break_in_labels_ini_not_applied(self):
        # a labels.ini edited by hand: a continuation line puts a line break in the value
        pb.LABELS_FILE.write_text(f"[{GMAIL_CHROME}]\nname = Gmail\n  Exec=other-command\n", encoding="utf-8")
        pb.apply_labels()
        text = (pb.APPLICATIONS_DIR / GMAIL_CHROME).read_text()
        self.assertNotIn("other-command", text)
        self.assertIn("Name=Gmail Home", text)

    def test_warning_when_the_name_is_no_longer_known(self):
        output = self.run_command(pb.command_label, "gmail", name="Personal mail")
        self.assertIn("no longer a known web app", output)
        self.assertNotIn("no longer a known web app",
                         self.run_command(pb.command_label, "personal", name="Gmail personal"))

    def test_original_name_kept_when_relabelled(self):
        self.run_command(pb.command_label, "gmail", name="Gmail one")
        self.run_command(pb.command_label, "gmail one", name="Gmail two")
        self.assertEqual(pb.read_labels()[GMAIL_CHROME]["original_name"], "Gmail Home")

    def test_unlabel_gives_back_the_name(self):
        self.run_command(pb.command_label, "teams", browser="chrome", name="Teams Personal")
        self.run_command(pb.command_unlabel, "teams personal")
        self.assertEqual(self.desktop_keys(TEAMS_CHROME)["Name"], "Microsoft Teams (PWA)")
        self.assertFalse(pb.read_labels().has_section(TEAMS_CHROME))

    def test_unlabel_without_label(self):
        with self.assertRaises(SystemExit):
            self.run_command(pb.command_unlabel, "gmail")

    def test_label_applied_again_after_the_browser_rewrites_the_pwa(self):
        self.run_command(pb.command_label, "teams", browser="brave", name="Teams Work")
        self.add_pwa(TEAMS_BRAVE, "Microsoft Teams (PWA)")  # what the browser writes on update
        pb.apply_labels()
        self.assertEqual(self.desktop_keys(TEAMS_BRAVE)["Name"], "Teams Work")

    @unittest.skipUnless(HAVE_PIL, "Pillow is not installed")
    def test_letter_and_unlabel(self):
        self.run_command(pb.command_label, "gmail", letter="G", color="blue")
        icon = Path(self.desktop_keys(GMAIL_CHROME)["Icon"])
        self.assertTrue(icon.is_relative_to(pb.LABEL_ICONS_DIR) and icon.is_file())
        self.assertEqual(self.desktop_keys(GMAIL_CHROME)["Name"], "Gmail Home")
        self.run_command(pb.command_unlabel, "gmail")
        self.assertEqual(self.desktop_keys(GMAIL_CHROME)["Icon"], stem(GMAIL_CHROME))
        self.assertFalse(icon.exists())

    @unittest.skipUnless(HAVE_PIL, "Pillow is not installed")
    def test_letter_applied_again_after_the_browser_rewrites_the_pwa(self):
        self.run_command(pb.command_label, "gmail", letter="G")
        icon = self.desktop_keys(GMAIL_CHROME)["Icon"]
        self.add_pwa(GMAIL_CHROME, "Gmail Home")
        pb.apply_labels()
        self.assertEqual(self.desktop_keys(GMAIL_CHROME)["Icon"], icon)

    def test_list(self):
        self.run_command(pb.command_label, "teams", browser="brave", name="Teams Work")
        output = self.run_command(pb.command_list, None)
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


class ServiceTest(TempHome):
    """The service without D-Bus nor Wnck: a fake screen, and the dock replaced by a list."""

    def setUp(self):
        super().setUp()
        self.add_pwa(TEAMS_BRAVE, "Teams Work")
        self.add_pwa(TEAMS_CHROME, "Teams Personal")
        self.add_pwa(GMAIL_CHROME, "Gmail")
        self.badge = pb.PwaBadge.__new__(pb.PwaBadge)
        self.badge.pwas = pb.find_pwas(pb.load_apps())
        self.badge.screen = FakeScreen()
        self.badge.shell_focus = None
        self.badge.close_notifications = True
        self.badge.pending = {}
        self.badge.bus = mock.Mock()
        self.sent = []
        self.badge.send = lambda pwa: self.sent.append((pwa.desktop_id, pwa.count))

    def notify(self, *args, sender="", serial=0, **kwargs):
        self.assertIs(self.badge.on_notify(*notify_args(*args, **kwargs), sender, serial), GLib.SOURCE_REMOVE)

    def notify_and_reply(self, notification_id, *args, sender=":1.80", serial=5, **kwargs):
        self.notify(*args, sender=sender, serial=serial, **kwargs)
        self.assertIs(self.badge.on_notify_reply(sender, serial, notification_id), GLib.SOURCE_REMOVE)

    def closed_ids(self):
        """The ids of the CloseNotification calls sent to GNOME Shell."""
        ids = []
        for call in self.badge.bus.call.call_args_list:
            name, path, interface, method, parameters = call.args[:5]
            self.assertEqual((name, path, interface, method),
                             ("org.gnome.Shell", "/org/freedesktop/Notifications",
                              "org.freedesktop.Notifications", "CloseNotification"))
            ids.append(parameters.unpack()[0])
        return ids

    def count(self, desktop_id):
        return self.badge.pwas[desktop_id].count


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
        self.badge.screen.active = FakeWindow("crx_ompifgpmddkgmclendfeacglnodjjndh", "Google-chrome")
        self.notify("Google Chrome", "teams.cloud.microsoft\n\nHi", "google-chrome")
        self.assertEqual(self.count(TEAMS_CHROME), 0)
        self.notify("Brave", "teams.microsoft.com\n\nHi", "brave-browser")
        self.assertEqual(self.count(TEAMS_BRAVE), 1)

    def test_focus_of_a_native_wayland_window(self):
        self.badge.screen.active = FakeWindow("", "chrome-ompifgpmddkgmclendfeacglnodjjndh-Default")
        self.notify("Google Chrome", "teams.cloud.microsoft\n\nHi", "google-chrome")
        self.assertEqual(self.count(TEAMS_CHROME), 0)

    def test_no_screen(self):
        self.badge.screen = None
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
        self.badge.screen.active = FakeWindow("crx_ompifgpmddkgmclendfeacglnodjjndh")
        self.badge.on_active_window_changed(None, None)
        self.assertEqual(self.count(TEAMS_CHROME), 0)
        self.assertEqual(self.count(TEAMS_BRAVE), 1)
        self.assertEqual(self.sent[-1], (TEAMS_CHROME, 0))

    def test_resend_only_the_badges(self):
        self.notify("Brave", "teams.microsoft.com\n\nHi", "brave-browser")
        self.sent.clear()
        self.assertIs(self.badge.resend(), GLib.SOURCE_CONTINUE)
        self.assertEqual(self.sent, [(TEAMS_BRAVE, 1)])

    def test_rescan_keeps_the_counts_and_clears_removed_pwas(self):
        self.badge.rescan_pending = True
        self.notify("Brave", "teams.microsoft.com\n\nHi", "brave-browser")
        self.notify("Google Chrome", "mail.google.com\n\nHi", "google-chrome")
        (pb.APPLICATIONS_DIR / GMAIL_CHROME).unlink()
        self.sent.clear()
        self.assertIs(self.badge.rescan(), GLib.SOURCE_REMOVE)
        self.assertFalse(self.badge.rescan_pending)
        self.assertEqual(self.count(TEAMS_BRAVE), 1)
        self.assertNotIn(GMAIL_CHROME, self.badge.pwas)
        self.assertIn((GMAIL_CHROME, 0), self.sent)


class CloseNotificationsTest(ServiceTest):
    """The notifications of a PWA are removed from the GNOME notification list when it gets the focus."""

    def focus_teams_chrome(self):
        self.badge.screen.active = FakeWindow("crx_ompifgpmddkgmclendfeacglnodjjndh")
        self.badge.on_active_window_changed(None, None)

    def test_focus_closes_the_notifications_of_the_pwa_only(self):
        self.notify_and_reply(41, "Google Chrome", "teams.cloud.microsoft\n\nHi", "google-chrome", serial=5)
        self.notify_and_reply(42, "Google Chrome", "teams.cloud.microsoft\n\nHi", "google-chrome", serial=6)
        self.notify_and_reply(43, "Brave", "teams.microsoft.com\n\nHi", "brave-browser", sender=":1.90", serial=5)
        self.focus_teams_chrome()
        self.assertEqual(self.closed_ids(), [41, 42])
        self.assertEqual(self.badge.pwas[TEAMS_CHROME].notification_ids, set())
        self.assertEqual(self.badge.pwas[TEAMS_BRAVE].notification_ids, {43})
        self.badge.bus.call.reset_mock()
        self.badge.on_active_window_changed(None, None)
        self.assertEqual(self.closed_ids(), [])

    def test_notification_received_with_the_focus_closed_at_the_next_focus(self):
        self.badge.screen.active = FakeWindow("crx_ompifgpmddkgmclendfeacglnodjjndh")
        self.notify_and_reply(41, "Google Chrome", "teams.cloud.microsoft\n\nHi", "google-chrome")
        self.assertEqual(self.count(TEAMS_CHROME), 0)
        self.badge.screen.active = FakeWindow("gnome-terminal-server")
        self.badge.on_active_window_changed(None, None)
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
        self.assertEqual(self.badge.pending, {})
        self.badge.on_notify_reply(":1.80", 5, 41)
        self.badge.on_notify_reply(":1.80", 99, 42)
        self.focus_teams_chrome()
        self.assertEqual(self.closed_ids(), [])

    def test_keep_notifications(self):
        self.badge.close_notifications = False
        self.notify_and_reply(41, "Google Chrome", "teams.cloud.microsoft\n\nHi", "google-chrome")
        self.focus_teams_chrome()
        self.assertEqual(self.closed_ids(), [])
        self.assertEqual(self.sent[-1], (TEAMS_CHROME, 0))
        self.assertEqual(self.badge.pwas[TEAMS_CHROME].notification_ids, set())

    def test_pending_calls_bounded(self):
        for serial in range(pb.MAX_PENDING + 10):
            self.notify("Google Chrome", "teams.cloud.microsoft\n\nHi", "google-chrome", sender=":1.80",
                        serial=serial)
        self.assertEqual(len(self.badge.pending), pb.MAX_PENDING)
        self.assertNotIn((":1.80", 0), self.badge.pending)

    def test_rescan_keeps_the_ids(self):
        self.badge.rescan_pending = False
        self.notify_and_reply(41, "Google Chrome", "teams.cloud.microsoft\n\nHi", "google-chrome")
        self.badge.rescan()
        self.focus_teams_chrome()
        self.assertEqual(self.closed_ids(), [41])

    def test_gnome_shell_restart_forgets_the_ids(self):
        self.notify_and_reply(41, "Google Chrome", "teams.cloud.microsoft\n\nHi", "google-chrome")
        self.notify("Google Chrome", "teams.cloud.microsoft\n\nHi", "google-chrome", sender=":1.80", serial=6)
        self.badge.on_shell_vanished(None, "org.gnome.Shell")
        self.assertEqual(self.badge.pending, {})
        self.focus_teams_chrome()
        self.assertEqual(self.closed_ids(), [])

    def test_close_failure_only_logged(self):
        connection = mock.Mock()
        connection.call_finish.side_effect = GLib.Error("No such name")
        with mock.patch.object(pb, "log") as log:
            pb.PwaBadge.on_closed(connection, None)
        log.debug.assert_called_once()


class ClickTest(ServiceTest):
    """A click on a notification clears the badge of its PWA, whatever the focus says."""

    def test_click_clears_the_badge_and_closes_the_other_notifications(self):
        self.notify_and_reply(41, "Google Chrome", "teams.cloud.microsoft\n\nHi", "google-chrome", serial=5)
        self.notify_and_reply(42, "Google Chrome", "teams.cloud.microsoft\n\nHi", "google-chrome", serial=6)
        self.notify_and_reply(43, "Brave", "teams.microsoft.com\n\nHi", "brave-browser", sender=":1.90", serial=5)
        self.assertIs(self.badge.on_action_invoked(42), GLib.SOURCE_REMOVE)
        self.assertEqual(self.count(TEAMS_CHROME), 0)
        self.assertEqual(self.sent[-1], (TEAMS_CHROME, 0))
        # GNOME Shell removes the clicked notification itself
        self.assertEqual(self.closed_ids(), [41])
        self.assertEqual(self.count(TEAMS_BRAVE), 1)
        self.assertEqual(self.badge.pwas[TEAMS_BRAVE].notification_ids, {43})

    def test_click_on_another_notification_ignored(self):
        self.notify_and_reply(41, "Google Chrome", "teams.cloud.microsoft\n\nHi", "google-chrome")
        self.sent.clear()
        self.badge.on_action_invoked(99)
        self.assertEqual(self.count(TEAMS_CHROME), 1)
        self.assertEqual(self.sent, [])
        self.assertEqual(self.closed_ids(), [])

    def test_click_with_keep_notifications(self):
        self.badge.close_notifications = False
        self.notify_and_reply(41, "Google Chrome", "teams.cloud.microsoft\n\nHi", "google-chrome", serial=5)
        self.notify_and_reply(42, "Google Chrome", "teams.cloud.microsoft\n\nHi", "google-chrome", serial=6)
        self.badge.on_action_invoked(41)
        self.assertEqual(self.count(TEAMS_CHROME), 0)
        self.assertEqual(self.closed_ids(), [])

    def test_closed_notification_forgotten(self):
        self.notify_and_reply(41, "Google Chrome", "teams.cloud.microsoft\n\nHi", "google-chrome")
        self.assertIs(self.badge.on_notification_closed(41), GLib.SOURCE_REMOVE)
        self.assertEqual(self.badge.pwas[TEAMS_CHROME].notification_ids, set())
        # its badge stays until the PWA is opened
        self.assertEqual(self.count(TEAMS_CHROME), 1)
        self.badge.on_action_invoked(41)
        self.assertEqual(self.count(TEAMS_CHROME), 1)


class ShellFocusTest(ServiceTest):
    """The focus given by the GNOME Shell extension, in place of Wnck."""

    NATIVE_TEAMS_CHROME = ["chrome-ompifgpmddkgmclendfeacglnodjjndh-Default"]

    def focus_changed(self, ids):
        self.badge.on_shell_focus_changed(None, ":1.5", pb.FOCUS_PATH, pb.FOCUS_INTERFACE, "FocusChanged",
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
        self.badge.screen.active = FakeWindow("crx_ompifgpmddkgmclendfeacglnodjjndh")
        self.badge.on_active_window_changed(None, None)
        self.assertEqual(self.count(TEAMS_CHROME), 1)

    def test_get_focus_answer(self):
        connection = mock.Mock()
        connection.call_finish.return_value = GLib.Variant("(as)", (self.NATIVE_TEAMS_CHROME,))
        self.badge.on_get_focus(connection, None)
        self.assertEqual(self.badge.shell_focus, set(self.NATIVE_TEAMS_CHROME))

    def test_extension_missing_keeps_wnck(self):
        connection = mock.Mock()
        connection.call_finish.side_effect = GLib.Error("No such interface")
        with mock.patch.object(pb, "log") as log:
            self.badge.on_get_focus(connection, None)
        self.assertIsNone(self.badge.shell_focus)
        log.warning.assert_not_called()
        self.notify("Google Chrome", "teams.cloud.microsoft\n\nHi", "google-chrome")
        self.badge.screen.active = FakeWindow("crx_ompifgpmddkgmclendfeacglnodjjndh")
        self.badge.on_active_window_changed(None, None)
        self.assertEqual(self.count(TEAMS_CHROME), 0)

    def test_warning_without_extension_nor_x11(self):
        self.badge.screen = None
        connection = mock.Mock()
        connection.call_finish.side_effect = GLib.Error("No such interface")
        with mock.patch.object(pb, "log") as log:
            self.badge.on_get_focus(connection, None)
        log.warning.assert_called_once()

    def test_shell_appeared_asks_the_focus(self):
        self.badge.on_shell_appeared(None, "org.gnome.Shell", ":1.5")
        name, path, interface, method = self.badge.bus.call.call_args.args[:4]
        self.assertEqual((name, path, interface, method),
                         ("org.gnome.Shell", pb.FOCUS_PATH, pb.FOCUS_INTERFACE, "GetFocus"))

    def test_gnome_shell_restart_goes_back_to_wnck(self):
        self.focus_changed(self.NATIVE_TEAMS_CHROME)
        self.badge.on_shell_vanished(None, "org.gnome.Shell")
        self.assertIsNone(self.badge.shell_focus)
        self.badge.screen.active = FakeWindow("crx_ompifgpmddkgmclendfeacglnodjjndh")
        self.notify("Google Chrome", "teams.cloud.microsoft\n\nHi", "google-chrome")
        self.assertEqual(self.count(TEAMS_CHROME), 0)


class OnFilterTest(ServiceTest):
    """The GDBus filter of the monitor connection, with real D-Bus messages."""

    def setUp(self):
        super().setUp()
        patcher = mock.patch.object(pb.GLib, "idle_add")
        self.idle_add = patcher.start()
        self.addCleanup(patcher.stop)

    @staticmethod
    def notify_message(*args, **kwargs):
        message = Gio.DBusMessage.new_method_call(
            "org.freedesktop.Notifications", "/org/freedesktop/Notifications", "org.freedesktop.Notifications",
            "Notify")
        app_name, replaces_id, icon, summary, body, actions, hints, timeout = notify_args(*args, **kwargs)
        hints = {key: GLib.Variant("s", value) if isinstance(value, str) else GLib.Variant("i", value)
                 for key, value in hints.items()}
        message.set_body(GLib.Variant(pb.NOTIFY_SIGNATURE,
                                      (app_name, replaces_id, icon, summary, body, actions, hints, timeout)))
        return message

    def test_notify_handed_to_the_main_loop_and_dropped(self):
        message = self.notify_message("Google Chrome", "teams.cloud.microsoft\n\nHi", "google-chrome")
        message.set_sender(":1.80")
        message.set_serial(5)
        self.assertIsNone(self.badge.on_filter(None, message, True))
        callback, *args = self.idle_add.call_args.args
        self.assertEqual(callback, self.badge.on_notify)
        self.assertEqual(args[-2:], [":1.80", 5])
        callback(*args)
        self.assertEqual(self.count(TEAMS_CHROME), 1)
        self.assertEqual(self.badge.pending, {(":1.80", 5): TEAMS_CHROME})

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
        self.assertIsNone(self.badge.on_filter(None, message, True))
        self.idle_add.assert_called_once_with(self.badge.on_notify_reply, ":1.80", 5, 41)

    def test_other_answers_dropped_unread(self):
        message = self.reply(":1.80", 5, GLib.Variant("(as)", (["body"],)))
        self.assertIsNone(self.badge.on_filter(None, message, True))
        self.idle_add.assert_not_called()

    def test_answers_to_the_own_calls_kept(self):
        connection = mock.Mock()
        connection.get_unique_name.return_value = ":1.99"
        message = self.reply(":1.99", 1, GLib.Variant("(u)", (3,)))
        self.assertIs(self.badge.on_filter(connection, message, True), message)
        self.idle_add.assert_not_called()

    def test_other_method_calls_dropped_unread(self):
        message = Gio.DBusMessage.new_method_call(
            "org.freedesktop.Notifications", "/org/freedesktop/Notifications", "org.freedesktop.Notifications",
            "CloseNotification")
        message.set_body(GLib.Variant("(u)", (3,)))
        self.assertIsNone(self.badge.on_filter(None, message, True))
        self.idle_add.assert_not_called()

    def test_notify_with_another_signature_dropped_unread(self):
        message = Gio.DBusMessage.new_method_call(
            "org.freedesktop.Notifications", "/org/freedesktop/Notifications", "org.freedesktop.Notifications",
            "Notify")
        message.set_body(GLib.Variant("(s)", ("bad",)))
        self.assertIsNone(self.badge.on_filter(None, message, True))
        self.idle_add.assert_not_called()

    @staticmethod
    def notification_signal(member, body):
        message = Gio.DBusMessage.new_signal("/org/freedesktop/Notifications", "org.freedesktop.Notifications",
                                             member)
        message.set_body(body)
        return message

    def test_click_handed_to_the_main_loop_and_dropped(self):
        message = self.notification_signal("ActionInvoked", GLib.Variant("(us)", (41, "default")))
        self.assertIsNone(self.badge.on_filter(None, message, True))
        self.idle_add.assert_called_once_with(self.badge.on_action_invoked, 41)

    def test_notification_closed_handed_to_the_main_loop_and_dropped(self):
        message = self.notification_signal("NotificationClosed", GLib.Variant("(uu)", (41, 2)))
        self.assertIsNone(self.badge.on_filter(None, message, True))
        self.idle_add.assert_called_once_with(self.badge.on_notification_closed, 41)

    def test_other_notification_signals_dropped_unread(self):
        for message in (self.notification_signal("ActionInvoked", GLib.Variant("(s)", ("bad",))),
                        self.notification_signal("ActivationToken", GLib.Variant("(us)", (41, "token")))):
            self.assertIsNone(self.badge.on_filter(None, message, True))
        self.idle_add.assert_not_called()

    def test_replies_and_signals_kept(self):
        signal = Gio.DBusMessage.new_signal("/org/freedesktop/DBus", "org.freedesktop.DBus", "NameAcquired")
        self.assertIs(self.badge.on_filter(None, signal, True), signal)
        outgoing = self.notify_message("Google Chrome", "teams.cloud.microsoft\n\nHi", "google-chrome")
        self.assertIs(self.badge.on_filter(None, outgoing, False), outgoing)
        self.idle_add.assert_not_called()

    def test_monitor_closed_stops_with_an_error(self):
        self.badge.loop = mock.Mock()
        self.badge.exit_code = 0
        self.badge.on_monitor_closed(None, True, None)
        self.assertEqual(self.badge.exit_code, 1)
        self.badge.loop.quit.assert_called_once()


class SendTest(TempHome):
    def test_launcher_entry_signal(self):
        self.add_pwa(GMAIL_CHROME, "Gmail")
        pwa = pb.find_pwas(pb.load_apps())[GMAIL_CHROME]
        pwa.count = 3
        badge = pb.PwaBadge.__new__(pb.PwaBadge)
        badge.bus = mock.Mock()
        badge.send(pwa)
        _destination, path, interface, signal, parameters = badge.bus.emit_signal.call_args.args
        self.assertEqual(interface, "com.canonical.Unity.LauncherEntry")
        self.assertEqual(signal, "Update")
        self.assertRegex(path, r"^/com/canonical/unity/launcherentry/pwabadge_[A-Za-z0-9_]+$")
        self.assertEqual(parameters.unpack(), (f"application://{GMAIL_CHROME}",
                                               {"count": 3, "count-visible": True}))
        pwa.count = 0
        badge.send(pwa)
        self.assertEqual(badge.bus.emit_signal.call_args.args[4].unpack()[1], {"count": 0, "count-visible": False})


if __name__ == "__main__":
    unittest.main()
