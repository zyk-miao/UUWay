#!/bin/sh
set -eu
[ "$(id -u)" != 0 ] || { printf '%s\n' 'Run as the desktop user, without sudo.' >&2; exit 1; }
units="$HOME/.config/systemd/user"
systemctl --user disable --now uuyc-kde-bridge.service uuyc-kde-clipboard.service
rm -f "$units/uuyc-gui.service.d/kde-bridge.conf" \
    "$units/uuyc-kde-bridge.service" "$units/uuyc-kde-clipboard.service"
systemctl --user daemon-reload
sudo rm -f /etc/systemd/system/uuyc.service.d/80-kde-bus.conf
sudo systemctl daemon-reload
sudo systemctl restart uuyc.service
systemctl --user restart uuyc-gui.service
printf '%s\n' 'Adapter disabled. Official account data and private Portal authorization state retained.'
