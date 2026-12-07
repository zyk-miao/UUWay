#!/bin/sh
# Invoked by install.sh after the desktop user has built both helpers.
set -eu
[ "$(id -u)" = 0 ] || { printf '%s\n' 'This step requires sudo.' >&2; exit 1; }
root=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
[ -f "$root/build/helpers/bus.so" ]
[ -x /opt/uuyc/bin/uuyc_server ]
install -d -m 0755 /usr/local/lib/uuyc-kde /etc/systemd/system/uuyc.service.d
install -m 0644 "$root/build/helpers/bus.so" /usr/local/lib/uuyc-kde/bus-new.so
mv /usr/local/lib/uuyc-kde/bus-new.so /usr/local/lib/uuyc-kde/bus.so
install -m 0644 "$root/systemd/uuyc-kde-bus.conf" /etc/systemd/system/uuyc.service.d/80-kde-bus.conf
systemctl daemon-reload
systemctl restart uuyc.service
systemctl is-active --quiet uuyc.service
