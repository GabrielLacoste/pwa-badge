"""The D-Bus names of the notification server and of the pwa-badge GNOME Shell extension."""

NOTIFICATIONS_PATH = "/org/freedesktop/Notifications"
NOTIFICATIONS_INTERFACE = "org.freedesktop.Notifications"
NOTIFY_SIGNATURE = "(susssasa{sv}i)"

# GNOME Shell itself, behind the org.freedesktop.Notifications relay. The relay only lets
# the sender of a notification close it; GNOME Shell lets the user's session close any.
SHELL_NAME = "org.gnome.Shell"

# The pwa-badge GNOME Shell extension (extension/): the class and app id of the focused window
FOCUS_PATH = "/io/github/pwabadge/Focus"
FOCUS_INTERFACE = "io.github.pwabadge.Focus"
