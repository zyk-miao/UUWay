#!/bin/sh
# Install the native streamer's desktop-bus identity adapter.
set -eu
[ "$(id -u)" = 0 ] || {
    printf '%s\n' 'Run this system component installer with sudo.' >&2
    exit 1
}
[ -x /opt/uuyc/bin/uuyc_server ]
repo_dir=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd)
temporary_dir=$(mktemp -d /tmp/uuyc-kde-bus.XXXXXXXX)
trap 'rm -rf -- "$temporary_dir"' 0
trap 'exit 130' INT
trap 'exit 143' TERM
cc -shared -fPIC -O2 -Wall -Wextra -Werror \
    $(pkg-config --cflags dbus-1) "$repo_dir/src/uuyc_kde_bus.c" \
    -o "$temporary_dir/bus.so" -Wl,--no-as-needed $(pkg-config --libs dbus-1) \
    -Wl,--as-needed -ldl -pthread
install -d -m 0755 /usr/local/lib/uuyc-kde /etc/systemd/system/uuyc.service.d
install -m 0644 "$temporary_dir/bus.so" /usr/local/lib/uuyc-kde/bus-new.so
mv /usr/local/lib/uuyc-kde/bus-new.so /usr/local/lib/uuyc-kde/bus.so
install -m 0644 "$repo_dir/systemd/uuyc-kde-bus.conf" \
    /etc/systemd/system/uuyc.service.d/80-kde-bus.conf
systemctl daemon-reload
systemctl restart uuyc.service
printf '%s\n' 'Native UU desktop-bus adapter installed; the system service has been restarted.'
