"""The command line: run (the service), list, label and unlabel."""

from __future__ import annotations

import argparse
import logging
import os
import sys

from .apps import AppCatalog
from .errors import PwaBadgeError
from .labels import DEFAULT_LABEL_COLOR, LabelRequest, Labeller
from .paths import Paths
from .pwas import BROWSERS, find_installed_pwa, installed_pwas


def command_run(args: argparse.Namespace, paths: Paths) -> int:
    from .daemon import Daemon  # loads GTK through Wnck: only for the service

    return Daemon(paths, close_notifications=not getattr(args, "keep_notifications", False)).run()


def command_list(_args: argparse.Namespace, paths: Paths) -> int:
    labeller, catalog = Labeller(paths), AppCatalog.load(paths.apps_file)
    rows = []
    for pwa in installed_pwas(paths.applications_dir):
        app = catalog.find_by_pwa_name(pwa.name)
        rows.append((pwa.name, pwa.browser, pwa.profile_name, app.title if app else "-",
                     labeller.letter_of(pwa.desktop_id), pwa.desktop_id))
    if not rows:
        print(f"No PWA in {paths.applications_dir}")
        return 0
    _print_table(("NAME", "BROWSER", "PROFILE", "WEB APP", "LETTER", "DESKTOP FILE"), rows)
    return 0


def _print_table(header: tuple[str, ...], rows: list[tuple[str, ...]]) -> None:
    widths = [max(len(row[column]) for row in [header, *rows]) for column in range(len(header))]
    for row in [header, *rows]:
        print("  ".join(cell.ljust(width) for cell, width in zip(row, widths)).rstrip())


def command_label(args: argparse.Namespace, paths: Paths) -> int:
    request = LabelRequest(name=args.name, letter=args.letter, color=args.color)
    request.validate()
    pwa = find_installed_pwa(installed_pwas(paths.applications_dir), args.pwa, args.browser)
    label = Labeller(paths).label(pwa, request)
    name = label.get("name") or pwa.name
    letter = f", letter {label['letter']!r} ({label.get('color', DEFAULT_LABEL_COLOR)})" if "letter" in label else ""
    print(f"{pwa.desktop_id}: name {name!r}{letter}")
    catalog = AppCatalog.load(paths.apps_file)
    if catalog.find_by_pwa_name(label["original_name"]) and not catalog.find_by_pwa_name(name):
        print(f"Warning: {name!r} is no longer a known web app, pwa-badge will not count its notifications.\n"
              f"Keep the words of its web app in the name, or add it to {paths.apps_file}")
    print("If the dock still shows the old icon, close the PWA and open it again.")
    return 0


def command_unlabel(args: argparse.Namespace, paths: Paths) -> int:
    pwa = find_installed_pwa(installed_pwas(paths.applications_dir), args.pwa, args.browser)
    name = Labeller(paths).unlabel(pwa)
    print(f"{pwa.desktop_id}: name {name!r} and icon of the browser given back")
    return 0


COMMANDS = {"run": command_run, "list": command_list, "label": command_label, "unlabel": command_unlabel}


def build_parser(paths: Paths) -> argparse.ArgumentParser:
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
                    f"Kept in {paths.labels_file} and applied again when the browser rewrites the PWA.")
    unlabel = commands.add_parser("unlabel", help="give a PWA back its name and icon")
    for command in (label, unlabel):
        command.add_argument("pwa", help="name (or part of it), .desktop file or app id of the PWA (see list)")
        command.add_argument("--browser", choices=sorted(BROWSERS), help="only the PWAs of this browser")
    label.add_argument("--letter", help="1 or 2 characters in the bottom-right corner of the icon")
    label.add_argument("--color", help=f"background of the letter: name or #rrggbb (default {DEFAULT_LABEL_COLOR})")
    label.add_argument("--name", help="new name of the PWA in the dock and the app menu")
    return parser


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=os.environ.get("PWA_BADGE_LOG", "INFO"), format="%(levelname)s %(message)s")
    paths = Paths.from_environment()
    args = build_parser(paths).parse_args(sys.argv[1:] if argv is None else argv)
    command = COMMANDS.get(args.command, command_run)
    try:
        return command(args, paths)
    except PwaBadgeError as error:
        sys.exit(str(error))
