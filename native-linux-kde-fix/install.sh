#!/bin/sh
set -eu
[ "$(id -u)" != 0 ] || { printf '%s\n' 'Run as the logged-in KDE user, without sudo; the system step uses sudo.' >&2; exit 1; }
case ":${XDG_CURRENT_DESKTOP:-}:" in
    *:KDE:*) ;;
    *) printf '%s\n' 'Run in a KDE desktop session.' >&2; exit 1 ;;
esac
[ "${XDG_SESSION_TYPE:-}" = wayland ] || { printf '%s\n' 'Wayland is required.' >&2; exit 1; }
[ -n "${DISPLAY:-}" ] && [ -n "${WAYLAND_DISPLAY:-}" ]
for executable in /opt/uuyc/bin/uuyc_server /opt/uuyc/bin/uuyc; do
    [ -x "$executable" ] || { printf '%s\n' 'Install the official native Linux UU client (uuyc-bin) first.' >&2; exit 1; }
done
for tool in kscreen-doctor sudo systemctl; do command -v "$tool" >/dev/null; done
/usr/bin/python3 -c 'from gi.repository import Gio, GLib, GLibUnix; assert Gio.DesktopAppInfo.new("uuyc.desktop"), "Missing native uuyc.desktop identity"'
systemctl --user cat uuyc-gui.service >/dev/null
root=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
sh "$root/build.sh"
destination="$HOME/.local/lib/uuway/uuyc-kde"
units="$HOME/.config/systemd/user"
install -d -m 0755 "$destination" "$units/uuyc-gui.service.d"
for source in uuyc-kde-bridge.py desktop_backend.py probe-wayland-portal.py; do
    install -m 0644 "$root/scripts/$source" "$destination/$source"
done
install -m 0755 "$root/build/helpers/uu-clipboard-bridge" "$destination/uu-clipboard-bridge.new"
mv "$destination/uu-clipboard-bridge.new" "$destination/uu-clipboard-bridge"
for unit in uuyc-kde-bridge.service uuyc-kde-clipboard.service; do
    install -m 0644 "$root/systemd/$unit" "$units/$unit"
done
install -m 0644 "$root/systemd/uuyc-kde-gui.conf" "$units/uuyc-gui.service.d/kde-bridge.conf"
systemctl --user import-environment DISPLAY WAYLAND_DISPLAY XDG_SESSION_TYPE XDG_CURRENT_DESKTOP XDG_RUNTIME_DIR DBUS_SESSION_BUS_ADDRESS
if [ -n "${XAUTHORITY:-}" ]; then systemctl --user import-environment XAUTHORITY; fi
systemctl --user daemon-reload
systemctl --user enable uuyc-kde-bridge.service uuyc-kde-clipboard.service
printf '%s\n' 'Allow screen, keyboard and pointer access in the KDE sharing dialog.'
systemctl --user restart uuyc-kde-bridge.service uuyc-kde-clipboard.service
# Start the endpoint before restarting the backend that selects it at launch.
test -S "$XDG_RUNTIME_DIR/uuyc-kde-wayland"
sudo sh "$root/install-system.sh"
systemctl --user restart uuyc-gui.service
printf '%s\n' 'Installed. Official backend and GUI restarted. Reconnect from the controller.' \
    'Diagnostics: journalctl --user -u uuyc-kde-bridge -u uuyc-kde-clipboard -n 40 --no-pager'
