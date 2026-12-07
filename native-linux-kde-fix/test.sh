#!/bin/sh
set -eu
root=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
cd "$root"
sh ./build.sh
/usr/bin/python3 -m unittest tests.test_uuyc_kde_bridge tests.test_clipboard_bridge tests.test_clipboard_wayland
systemd-analyze --user verify systemd/uuyc-kde-bridge.service systemd/uuyc-kde-clipboard.service
cc -O2 -Wall -Wextra -Werror tests/uuyc_kde_bus_probe.c \
    -o build/helpers/bus-probe $(pkg-config --cflags --libs dbus-1) -pthread
printf '%s\n' 'Optional desktop bus check (no clipboard/screen read):' \
    'LD_PRELOAD="$PWD/build/helpers/bus.so" build/helpers/bus-probe "$(id -u)"'
