#!/usr/bin/env python3
"""Launcher of pwa-badge: notification badges on the dock icons of Chromium-based PWAs.

The code is in the pwa_badge package: next to this file in the source tree, or in
~/.local/lib/pwa-badge once installed (this file is then ~/.local/bin/pwa-badge).
"""

import sys
from pathlib import Path

# GTK, loaded by Wnck, removes its own options (--name, --class, --display) from sys.argv
ARGV = sys.argv[1:]

HERE = Path(__file__).resolve().parent
for directory in (HERE, HERE.parent / "lib" / "pwa-badge"):
    if (directory / "pwa_badge" / "__init__.py").is_file():
        sys.path.insert(0, str(directory))
        break

from pwa_badge.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main(ARGV))
