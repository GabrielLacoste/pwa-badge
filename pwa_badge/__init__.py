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

Modules:
    paths         where the files are (XDG directories)
    apps          the known web apps and the hosts of their notifications
    desktop_file  reading and changing .desktop files
    pwas          the PWAs installed by the browsers
    notifications a web notification, as sent with Notify
    labels        the labels of the PWAs (labels.ini) and their icons (label_icon)
    focus         the window that has the focus
    dock          the badges on the dock icons
    notification_list  the GNOME notification list
    monitor       the Notify calls and the signals seen on the session bus
    service       the badge counts: what happens on each event
    daemon        the main loop that wires everything together
    cli           the command line
"""

import os

import gi

# Wnck only works on X11: on Wayland it sees the XWayland windows. Set before GTK is loaded.
os.environ.setdefault("GDK_BACKEND", "x11")

gi.require_version("Gio", "2.0")
gi.require_version("Wnck", "3.0")
