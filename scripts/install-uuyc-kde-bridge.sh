#!/bin/sh
# Install only the native Linux client's optional KDE adapter, as the desktop user.
set -eu

if [ "$(id -u)" = 0 ]; then
    printf '%s\n' 'Run this installer as the logged-in KDE desktop user, without sudo.' >&2
    exit 1
fi
case ":${XDG_CURRENT_DESKTOP:-}:" in
    *:KDE:*) ;;
    *) printf '%s\n' 'An active KDE desktop is required.' >&2; exit 1 ;;
esac
[ "${XDG_SESSION_TYPE:-}" = wayland ] || {
    printf '%s\n' 'A Wayland session is required.' >&2
    exit 1
}
[ -x /opt/uuyc/bin/uuyc_server ] || {
    printf '%s\n' 'Install the official native Linux UU client first (uuyc-bin on AUR).' >&2
    exit 1
}
/usr/bin/python3 -c 'from gi.repository import Gio, GLib, GLibUnix'
command -v kscreen-doctor >/dev/null

repo_dir=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd)
destination="$HOME/.local/lib/uuway/uuyc-kde"
unit_dir="$HOME/.config/systemd/user"
install -d -m 0755 "$destination" "$unit_dir"
for source in uuyc-kde-bridge.py desktop_backend.py probe-wayland-portal.py; do
    install -m 0644 "$repo_dir/scripts/$source" "$destination/$source"
done
install -m 0644 "$repo_dir/systemd/uuyc-kde-bridge.service" "$unit_dir/uuyc-kde-bridge.service"
bash "$repo_dir/scripts/build-clipboard-bridge.sh" "$destination"
install -m 0644 "$repo_dir/systemd/uuyc-kde-clipboard.service" "$unit_dir/uuyc-kde-clipboard.service"
install -d -m 0755 "$unit_dir/uuyc-gui.service.d"
install -m 0644 "$repo_dir/systemd/uuyc-kde-gui.conf" "$unit_dir/uuyc-gui.service.d/kde-bridge.conf"
systemctl --user import-environment DISPLAY WAYLAND_DISPLAY XDG_SESSION_TYPE XDG_CURRENT_DESKTOP XDG_RUNTIME_DIR DBUS_SESSION_BUS_ADDRESS
systemctl --user daemon-reload
systemctl --user enable uuyc-kde-bridge.service
systemctl --user enable --now uuyc-kde-clipboard.service
systemctl --user restart uuyc-kde-bridge.service
sudo sh "$repo_dir/scripts/install-uuyc-kde-bus.sh"
systemctl --user restart uuyc-gui.service
printf '%s\n' 'KDE adapter started. Allow screen, keyboard and pointer access in the KDE dialog.' \
    'Official system service and GUI restarted. Reconnect from the controller to test video/input.' \
    'Diagnostics: journalctl --user -u uuyc-kde-bridge.service -n 40 --no-pager'
