#!/usr/bin/env bash
set -Eeuo pipefail
repo_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
stage="$repo_dir/build/native-presenter"
mkdir -p "$stage"
wine_headers="${UURB_WINE_HEADERS:-$repo_dir/build/gpu-relay/wine-dev/usr/include/wine}"
# Distros disagree on where the Wine headers land: Debian/Ubuntu packages put
# them under <base>/wine/windows, while Arch's wine package ships
# /usr/include/wine/windows directly. Accept either spelling of the base --
# with or without the trailing ``windows`` -- and normalise to the directory
# that contains it, so an explicit UURB_WINE_HEADERS is honoured as given
# rather than silently replaced by the Debian default.
if [[ "${wine_headers##*/}" == windows ]]; then
    wine_headers="${wine_headers%/windows}"
fi
if [[ ! -d "$wine_headers/windows" ]]; then
    wine_headers=/usr/include/wine
fi
[[ -d "$wine_headers/windows" ]] || { echo 'Missing Wine development headers' >&2; exit 1; }
json_cflags_text="$(pkg-config --cflags json-c)"
json_libs_text="$(pkg-config --libs json-c)"
read -r -a json_cflags <<< "$json_cflags_text"
read -r -a json_libs <<< "$json_libs_text"
cc -std=c11 -O2 -Wall -Wextra -Werror -fPIC "${json_cflags[@]}" \
  -c "$repo_dir/src/native_display_client.c" -o "$stage/native_display_client.o"
"${UURB_WINE_BIN:-/opt/wine-stable/bin}/winegcc" -m64 -shared -std=c11 -O2 -Wall -Wextra -Werror \
  -I "$wine_headers" \
  -I "$wine_headers/wine/windows" \
  -o "$stage/uurb-native-display.dll" "$repo_dir/src/uu_native_display.spec" \
  "$repo_dir/src/uu_native_display.c" "$stage/native_display_client.o" "${json_libs[@]}"
x86_64-w64-mingw32-gcc -std=c11 -O2 -Wall -Wextra -Werror -shared \
  -o "$stage/uurb-native-display-loader.dll" "$repo_dir/src/uu_native_display_loader.c"
