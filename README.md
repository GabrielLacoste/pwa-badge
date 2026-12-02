# pwa-badge

Notification badges on the dock icons of web apps (PWAs) installed with Chrome, Brave,
Edge, Chromium or Vivaldi on Linux.

On Windows and macOS, an installed web app such as Microsoft Teams, Outlook or Gmail shows
its unread count on its taskbar or dock icon. On Linux, Chromium-based browsers support the
Badging API but do not show the badge, so the dock icon never tells you that something new
arrived. pwa-badge fills that gap from the notifications the web apps already send.

![pwa-badge on the Ubuntu Dock: badges 2 and 1 on two PWAs, and letters on the icons of PWAs of the same site](docs/dock-badges.png)

## How it works

1. It listens to the desktop notifications on the D-Bus session bus
   (`org.freedesktop.Notifications.Notify`), and to the clicks on them and their closing
   (the `ActionInvoked` and `NotificationClosed` signals), as a monitor: it only reads
   them, the notifications are shown as usual.
2. The first line of a web notification is the host of the site that sent it, for example
   `teams.cloud.microsoft`. The notification is matched to the installed PWA of that site,
   in the browser that sent it: a Teams PWA in Chrome and another one in Brave each get
   their own badge.
3. It sets the badge on the dock icon of that PWA with the Unity LauncherEntry D-Bus API,
   which the Ubuntu Dock, Dash to Dock and the KDE Plasma task manager read.
4. The badge counts the notifications received since the window of the PWA last had the
   focus. It is cleared when that window gets the focus, or when you click one of its
   notifications.
5. When the window of the PWA gets the focus, or one of its notifications is clicked, its
   notifications are also removed from the GNOME notification list, as if you had clicked
   them: the Ubuntu Dock and Dash to Dock count them on the icon too (see
   [The badge stays](#troubleshooting)). Run `pwa-badge run --keep-notifications` in the
   service to keep them.

The badge is a count of notifications, not the site's real unread count, which the
browser does not expose.

### Privacy

As a D-Bus monitor, pwa-badge receives every desktop notification of your session, from
every application, with its text. It only keeps the first line of web notifications (the
host of the site), the sender and the id of the notification, in memory, to count them and
to close them. It also receives the clicks on the notifications and their closing, with
only the id of the notification. It never stores nor logs the
text of a notification, and it makes no network access. With the debug log, it logs the
sender and the host of each notification it ignores. Any program of your session can
listen to the notifications the same way: pwa-badge needs no more rights than your user.

## Requirements

- A Chromium-based browser (Chrome, Brave, Edge, Chromium, Vivaldi) with the web app
  installed as an app (".desktop" file in `~/.local/share/applications`).
- Notifications allowed for the site in the browser, and sent as system notifications
  (the default in Chrome on Linux).
- A dock that reads the Unity LauncherEntry API: the Ubuntu Dock, Dash to Dock, or the
  KDE Plasma task manager.
- For the focus: the pwa-badge GNOME Shell extension (GNOME 45 to 49, X11 and Wayland,
  installed by `install.sh`), or an X11 session (see [Wayland](#wayland)).
- Python 3.9 or later with PyGObject and libwnck 3:
  - Debian/Ubuntu: `sudo apt install python3-gi gir1.2-wnck-3.0`
  - Fedora: `sudo dnf install python3-gobject libwnck3`
- Optional, for the letters of [labels](#labels-tell-two-pwas-of-the-same-site-apart): Pillow
  (`python3-pil` on Debian/Ubuntu, `python3-pillow` on Fedora).

## Install

```sh
./install.sh
```

It installs `~/.local/bin/pwa-badge` (its code, the `pwa_badge` package, in
`~/.local/lib/pwa-badge`) and a systemd user service that starts with the
graphical session, then starts it. On GNOME, it also installs and enables the pwa-badge
GNOME Shell extension (see [Wayland](#wayland)). GNOME Shell loads a new extension only when
it starts: after the first install, log out and in once (on X11, Alt+F2, `r`, Enter is
enough). The log:

```sh
journalctl --user -u pwa-badge -f
```

For more detail, add `Environment=PWA_BADGE_LOG=DEBUG` to the service
(`systemctl --user edit pwa-badge`) and restart it.

To remove it, with the GNOME Shell extension: `./uninstall.sh` (your `~/.config/pwa-badge`
is kept).

## Web apps

Built in: Microsoft Teams, Outlook, Gmail, Google Chat, Google Calendar, Slack, Discord,
WhatsApp, Messenger, Telegram, Proton Mail, Element.

Add others, or change a built-in entry, in `~/.config/pwa-badge/apps.ini`:

```ini
[GitLab]
name = gitlab
hosts = gitlab.com
```

- `name`: words contained in the name of the PWA, as shown in the app menu (case-insensitive).
- `hosts`: hosts of the sites whose notifications go to that PWA. A subdomain, or the host
  behind a proxy suffix (`teams.microsoft.com.mcas.ms` for Microsoft Defender for Cloud
  Apps), also matches.

The file and the installed PWAs are read again when they change: a PWA installed later
gets its badge without a restart.

## Labels: tell two PWAs of the same site apart

Two Teams PWAs (one per account, in two browsers or profiles) have the same name and icon.
`pwa-badge label` renames a PWA and/or puts a letter in the bottom-right corner of its icon
(the notification badge is in the top-right corner):

```sh
pwa-badge list
pwa-badge label teams --browser brave  --letter W --color "#00783c" --name "Teams Work"
pwa-badge label teams --browser chrome --letter P --color orange   --name "Teams Personal"
pwa-badge unlabel teams --browser chrome     # back to the browser's name and icon
```

A letter alone, on a PWA whose name is unique, keeps its name:

```sh
pwa-badge label proton --letter G --color blue
```

- The PWA is named by its name (or part of it), its `.desktop` file or its app id, as shown
  by `pwa-badge list`. Add `--browser` when the name matches several PWAs.
- Each option changes only that part of the label: run `label` again with `--letter`,
  `--color` or `--name` to change it.
- `--letter`: 1 or 2 characters. `--color`: a color name or `#rrggbb`. The letter needs
  Pillow (`python3-pil` on Debian/Ubuntu, `python3-pillow` on Fedora).
- Keep the words of the web app in the new name ("Teams Work" is still Microsoft Teams),
  or add the new name to `~/.config/pwa-badge/apps.ini`: `label` warns you otherwise.
- The labels are kept in `~/.config/pwa-badge/labels.ini`. The browser rewrites the
  `.desktop` file of a PWA when it updates it: the service puts the label back.
- If the dock still shows the old icon, close the PWA and open it again.

## Troubleshooting

**The site shows a banner such as "Proton Mail needs your permission to enable desktop
notifications".** The site cannot send notifications yet, so there is nothing to count.
Click the banner, then answer **Allow** when the browser asks "Show notifications?".

**The browser does not ask, or the permission was refused before.** The browser does not
ask again. Allow it by hand: in the PWA, menu ⋮ → **App info** (or **Site settings**) →
**Notifications** → **Allow**. You can also check the list in
`chrome://settings/content/notifications` (`brave://settings/content/notifications` in
Brave, `edge://settings/content/notifications` in Edge). A site behind a proxy has its own
entry (for example `https://teams.microsoft.com.mcas.ms`).

**The site has its own notification setting.** Some web apps send no notification until it
is turned on in the site itself, even with the browser permission allowed. Gmail: ⚙ → **See
all settings** → **General** → **Desktop notifications** → **New mail notifications on**,
then **Save Changes** at the bottom of the page. Gmail does not notify the mails that go to
Promotions, Social or Spam.

**Notifications are shown inside the browser window, not as desktop notifications.**
pwa-badge only sees the desktop notifications. Chrome and Brave use them by default on
Linux. In older versions, enable `chrome://flags/#enable-system-notifications`
(`brave://flags/...` in Brave).

**The PWA is not listed.** The log lists the PWAs found at start and whenever they change
(`journalctl --user -u pwa-badge`, line `PWAs: ...`). If yours is missing, its name does
not contain the `name` of a known web app: add an entry to `~/.config/pwa-badge/apps.ini`.

**A notification arrives but no badge appears.** Turn on the debug log and look at the
`Notification ignored` lines: they show the sender and the host of each notification.

```sh
systemctl --user edit pwa-badge     # add: [Service] Environment=PWA_BADGE_LOG=DEBUG
systemctl --user restart pwa-badge
journalctl --user -u pwa-badge -f
```

- The host is not in the `hosts` of the web app: add it to `~/.config/pwa-badge/apps.ini`.
- The sender is not the browser of the PWA (for example the site is open in another browser).
- No `Notification` line at all: the notification did not reach the desktop (see above).

**pwa-badge counts, but the dock shows nothing.** On Ubuntu and Dash to Dock, the counters
must be on:

```sh
gsettings get org.gnome.shell.extensions.dash-to-dock show-icons-notifications-counter
gsettings set org.gnome.shell.extensions.dash-to-dock show-icons-notifications-counter true
```

**A badge stays, or a badge is on the icon of the browser.** The Ubuntu Dock and Dash to
Dock add their own count: the notifications of that app still in the GNOME notification
list (click the clock, or Super+V, to see it). Clear the list to remove that badge. While
the pwa-badge count is above 0, the dock shows only that count
(`application-counter-overrides-notifications`, on by default).

- pwa-badge removes the notifications of a PWA from the list when the PWA gets the focus
  or one of its notifications is clicked. It only knows the notifications received while
  it runs: after a restart of pwa-badge, clear the older ones by hand.
- A site open in a browser tab (Outlook in a Brave tab, for example) notifies as the
  browser: its notifications are counted on the icon of the browser, and pwa-badge does
  not remove them, since it cannot tell which tab you look at. Install the site as an app
  (menu ⋮ → **Install page as app**, or **Cast, save and share** → **Install page as app**
  in Chrome) to get its own icon and badge.
- The browser can tell GNOME that a notification of a PWA comes from the browser itself
  (seen just after a PWA was installed). It is then listed and counted under the browser,
  and pwa-badge still removes it when the PWA gets the focus.

**The window of a new PWA is grouped under the browser icon, not under its own icon.**
When you install a web app, the browser opens its window at the same time as it writes its
`.desktop` file. The dock can see the window first and group it under the browser for as
long as it stays open. The badge goes to the icon of the PWA, so it is not visible there.
Close the window and open the web app again from the app menu: it gets its own icon. Pin
that icon to the dock (right-click → **Pin to Dash**): the icon of a closed web app is in
the dock only when it is pinned. If the window is still grouped under the browser, log out
and in.

## Limitations

- **Count, not unread:** messages read on another device do not lower the count. Opening
  the PWA, or clicking one of its notifications, clears it.
- **Site open in a browser tab:** its notifications also count on the PWA of that site,
  but opening the tab does not clear the badge. Open the PWA, or click one of the
  notifications, to clear it.
- **Restart:** the counts are kept in memory only. Restarting pwa-badge, or the session,
  sets them back to 0. The dock then shows its own count of the notifications still in the
  GNOME notification list, if any (see [Troubleshooting](#troubleshooting)).
- **Several browser profiles:** the notification does not say which profile sent it. If the
  same web app is installed in two profiles of the same browser, the first one gets the badge.
- **Notifications that a site does not send** (muted chat, "do not disturb" in the site)
  do not count. Gmail only notifies while its page runs: nothing arrives while the PWA is
  closed, and notifications may not arrive while your session is in the background (another
  session opened with "Switch user").
- **Removing notifications from the list** needs GNOME Shell: it calls its
  `CloseNotification` directly, since the `org.freedesktop.Notifications` relay of GNOME
  only lets the sender of a notification close it. On other desktops, the notifications
  stay in their list.

## Wayland

On Wayland, the focus of other windows is not available to a regular program: only GNOME
Shell knows it. The pwa-badge GNOME Shell extension (`extension/`, installed by
`install.sh`) gives it to pwa-badge: it exports `io.github.pwabadge.Focus` on
`/io/github/pwabadge/Focus` of `org.gnome.Shell` on the session bus, with the `GetFocus`
method and the `FocusChanged` signal. They give the class and app ids of the focused window
(as in the `StartupWMClass` of a `.desktop` file), never its title. Any program of your
session can read them.

While the extension answers, pwa-badge uses it, on X11 too. The log then says
`Focus given by the pwa-badge GNOME Shell extension`. Check it with:

```sh
gnome-extensions info pwa-badge@pwa-badge
gdbus call --session -d org.gnome.Shell -o /io/github/pwabadge/Focus -m io.github.pwabadge.Focus.GetFocus
```

If the extension is not `ACTIVE`, check that the user extensions are allowed
(`gsettings get org.gnome.shell disable-user-extensions` gives `false`) and that your
version of GNOME Shell is in the `shell-version` list of `extension/metadata.json`.

When GNOME Shell restarts, pwa-badge goes back to Wnck until the extension answers again.
If you disable the extension while GNOME Shell runs, restart pwa-badge
(`systemctl --user restart pwa-badge`): it would otherwise keep the last focus the extension
gave.

Without the extension, pwa-badge reads the focus with Wnck, which only sees the X11 and
XWayland windows: when the browser runs natively on Wayland, opening the PWA does not
clear its badge. A click on one of its notifications still clears it. The notifications
and the badges themselves work on Wayland.

## Tests

```sh
python3 -m unittest -v
```

The unit tests need neither a desktop session nor a dock: D-Bus, the dock and the window
focus are replaced by fakes, and every file is written in a temporary directory, never in
your own `~/.local/share/applications` or `~/.config/pwa-badge`. The tests of the letters on
the icons are skipped when Pillow is not installed.

## License

MIT, see [LICENSE](LICENSE).
