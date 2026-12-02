#!/usr/bin/env bash
# Install pwa-badge for the current user and start it.
set -euo pipefail
cd "$(dirname "$0")"

missing=()
python3 -c 'import gi' 2>/dev/null || missing+=(python3-gi)
python3 -c 'import gi; gi.require_version("Wnck", "3.0")' 2>/dev/null || missing+=(gir1.2-wnck-3.0)
if ((${#missing[@]})); then
  echo "Missing packages: ${missing[*]}"
  echo "Debian/Ubuntu: sudo apt install ${missing[*]}"
  echo "Fedora: sudo dnf install python3-gobject libwnck3"
  exit 1
fi

if ! python3 -c 'import PIL' 2>/dev/null; then
  echo "Optional: python3-pil (Fedora: python3-pillow) for the letters of 'pwa-badge label --letter'"
fi

# The pwa_badge package, copied again from scratch: no module left from an older version
lib_dir="${HOME}/.local/lib/pwa-badge"
rm -rf "${lib_dir}"
install -Dm644 -t "${lib_dir}/pwa_badge" pwa_badge/*.py
install -Dm755 pwa-badge.py "${HOME}/.local/bin/pwa-badge"
install -Dm644 pwa-badge.service "${HOME}/.config/systemd/user/pwa-badge.service"
if [[ ! -e "${HOME}/.config/pwa-badge/apps.ini" ]]; then
  install -Dm644 apps.ini.example "${HOME}/.config/pwa-badge/apps.ini"
fi
systemctl --user daemon-reload
systemctl --user enable pwa-badge.service
systemctl --user restart pwa-badge.service
echo "pwa-badge installed and started. Log: journalctl --user -u pwa-badge"

# GNOME Shell extension: the focus of the windows on Wayland
uuid="pwa-badge@pwa-badge"
if command -v gnome-extensions >/dev/null; then
  extension_dir="${HOME}/.local/share/gnome-shell/extensions/${uuid}"
  install -Dm644 extension/metadata.json "${extension_dir}/metadata.json"
  install -Dm644 extension/extension.js "${extension_dir}/extension.js"
  if gnome-extensions enable "${uuid}" 2>/dev/null; then
    echo "GNOME Shell extension ${uuid} installed and enabled."
  else
    # GNOME Shell only knows the extensions found when it starts: enable it for the next start
    enabled=$(gsettings get org.gnome.shell enabled-extensions)
    if [[ "${enabled}" != *"'${uuid}'"* ]]; then
      if [[ "${enabled}" == "@as []" ]]; then
        enabled="['${uuid}']"
      else
        enabled="${enabled%]}, '${uuid}']"
      fi
      gsettings set org.gnome.shell enabled-extensions "${enabled}"
    fi
    echo "GNOME Shell extension ${uuid} installed. GNOME Shell loads it at its next start:"
    echo "log out and in (on X11, Alt+F2, r, Enter is enough)."
  fi
fi
