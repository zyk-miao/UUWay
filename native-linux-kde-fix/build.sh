#!/bin/sh
set -eu
root=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
[ "$(uname -s)" = Linux ] || { printf '%s\n' 'Linux is required.' >&2; exit 1; }
for tool in cc pkg-config wayland-scanner bash; do
    command -v "$tool" >/dev/null || { printf 'Missing build tool: %s\n' "$tool" >&2; exit 1; }
done
pkg-config --exists dbus-1 wayland-client x11 xfixes
mkdir -p "$root/build/helpers"
cc -shared -fPIC -O2 -Wall -Wextra -Werror \
    $(pkg-config --cflags dbus-1) "$root/src/uuyc_kde_bus.c" \
    -o "$root/build/helpers/bus.so" \
    -Wl,--no-as-needed $(pkg-config --libs dbus-1) -Wl,--as-needed -ldl -pthread
bash "$root/scripts/build-clipboard-bridge.sh" "$root/build/helpers"
printf '%s\n' 'Built build/helpers/bus.so and build/helpers/uu-clipboard-bridge.'
