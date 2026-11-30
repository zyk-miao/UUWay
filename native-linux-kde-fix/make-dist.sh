#!/bin/sh
set -eu
root=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
mkdir -p "$root/build"
archive="$root/build/uuyc-native-kde-fix-20261130.tar.gz"
tar -C "$root" --exclude=__pycache__ --exclude='*.pyc' -czf "$archive" \
    README.md LICENSE .gitignore build.sh install.sh install-system.sh uninstall.sh test.sh make-dist.sh \
    scripts src systemd protocols tests
cd "$root/build"
sha256sum "${archive##*/}" > "$archive.sha256"
printf '%s\n' "$archive" "$archive.sha256"
