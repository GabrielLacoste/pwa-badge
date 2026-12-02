#!/usr/bin/env bash
# Stop and remove pwa-badge. Keeps ~/.config/pwa-badge.
set -euo pipefail
systemctl --user disable --now pwa-badge.service 2>/dev/null || true
rm -f "${HOME}/.local/bin/pwa-badge" "${HOME}/.config/systemd/user/pwa-badge.service"
rm -rf "${HOME}/.local/lib/pwa-badge"
systemctl --user daemon-reload
uuid="pwa-badge@pwa-badge"
if command -v gnome-extensions >/dev/null; then
  gnome-extensions disable "${uuid}" 2>/dev/null || true
  # still listed when GNOME Shell never loaded it
  enabled=$(gsettings get org.gnome.shell enabled-extensions)
  if [[ "${enabled}" == *"'${uuid}'"* ]]; then
    enabled="${enabled//, \'${uuid}\'/}"
    enabled="${enabled//\'${uuid}\', /}"
    enabled="${enabled//\'${uuid}\'/}"
    gsettings set org.gnome.shell enabled-extensions "${enabled}"
  fi
fi
rm -rf "${HOME}/.local/share/gnome-shell/extensions/${uuid}"
echo "pwa-badge removed. Your web app list is kept in ~/.config/pwa-badge."
