"""KDE display catalogue for the native display bridge.

The native bridge already understands multiple monitors: it asks a private
``display.sock`` for a catalogue and synthesises the Win32 view from it
(``src/uu_native_display_multi_win.h``).  On GNOME that catalogue comes from
Mutter's D-Bus transaction API.  KDE has no such API, so this module builds the
same catalogue from the KScreen layout that ``kscreen-doctor -j`` reports.

The field constraints below are not cosmetic: the C consumer
(``src/native_display_client.c``) rejects the whole catalogue when any field
falls outside them, and a rejected catalogue degrades *silently* back to a
single output.  Two are easy to get wrong:

* ``friendly`` must be strictly shorter than its 128-byte buffer — the C side
  compares ``strlen(json) < bufsize``, so exactly 128 bytes fails.
* ``gdi_name`` must start with ``\\\\.\\DISPLAY`` and be unique per monitor.

Refusing loudly here is better than letting the bridge fall back quietly.
"""
import json
from pathlib import Path
import subprocess

KSCREEN = 'kscreen-doctor'

# Mirrors UURB_DISPLAY_MAX_MONITORS (src/native_display_api.h:24).
MAX_MONITORS = 8
# Mirrors UURB_DISPLAY_MAX_MONITOR_MODES (src/native_display_api.h:25).
MAX_MONITOR_MODES = 64
# C buffers: char friendly[128] / char device_path[192]; strlen must stay below.
FRIENDLY_BYTES = 127
DEVICE_PATH_BYTES = 191
GDI_NAME_BYTES = 15
# native_display_client.c:268 bounds the origin to int16.
POSITION_LIMIT = 32767
MIN_SIZE, MAX_SIZE = 2, 4096
MIN_REFRESH_HZ, MAX_REFRESH_HZ = 1, 144
MIN_SCALE, MAX_SCALE = 0.5, 4.0
# Rotation is reported as a KWin enum: 1 = none.  Anything else cannot be
# mapped to the bridge's unrotated frame yet.
ROTATION_NONE = 1


class CatalogueError(RuntimeError):
    """The KScreen layout cannot be expressed as a monitor catalogue."""


def _clip(text, limit):
    """Truncate to a byte budget without splitting a UTF-8 sequence."""
    encoded = str(text).encode('utf-8')
    if len(encoded) <= limit:
        return str(text)
    return encoded[:limit].decode('utf-8', 'ignore')


def _millihz(refresh_hz):
    return int(round(float(refresh_hz) * 1000))


def _scale_milli(scale):
    return int(round(float(scale) * 1000))


def query_outputs(environment=None):
    """Read the KScreen layout; raise rather than return a partial view."""
    result = subprocess.run([KSCREEN, '-j'], capture_output=True, text=True,
                            timeout=10, env=environment)
    if result.returncode != 0:
        raise CatalogueError(f'{KSCREEN} -j 失败（退出码 {result.returncode}）')
    try:
        data = json.loads(result.stdout)
    except ValueError as error:
        raise CatalogueError(f'{KSCREEN} -j 输出无法解析：{error}') from error
    outputs = data.get('outputs') if isinstance(data, dict) else None
    if not isinstance(outputs, list):
        raise CatalogueError('KScreen 布局缺少 outputs 列表')
    return outputs


def _modes_for(output, size, refresh_millihz, scale_milli):
    """One ``modes`` entry per KScreen mode, current one first.

    The C consumer requires the entry matching the monitor's current geometry,
    and that entry must carry a contiguous zero-based ``scales`` mask.
    """
    entries = []
    seen = set()

    def entry(width, height, milli, is_current):
        # C requires even dimensions in 2..4096 and a refresh in 1..144 Hz.
        if not (MIN_SIZE <= width <= MAX_SIZE and MIN_SIZE <= height <= MAX_SIZE):
            return None
        if width % 2 or height % 2:
            return None
        hertz = round(milli / 1000)
        if not MIN_REFRESH_HZ <= hertz <= MAX_REFRESH_HZ:
            return None
        key = (width, height, milli)
        if key in seen:
            return None
        seen.add(key)
        # ``scales`` is a flat list of representable scale-millis; the C side
        # turns it into a mask and requires the current mode's scale to be in
        # range. KScreen reports one active scale per output, and advertising a
        # range we cannot set would be a lie.
        item = dict(width=width, height=height, refresh=hertz,
                    scales=[scale_milli])
        if is_current:
            # Only the mode matching the monitor's geometry carries ``scale``.
            item['scale'] = scale_milli / 1000
        return item

    entries.append(entry(size['width'], size['height'], refresh_millihz, True))
    for mode in output.get('modes') or []:
        if not isinstance(mode, dict):
            continue
        mode_size = mode.get('size')
        if not isinstance(mode_size, dict):
            continue
        milli = _millihz(mode.get('refreshRate') or 0) or refresh_millihz
        entries.append(entry(mode_size.get('width'), mode_size.get('height'), milli, False))

    usable = [item for item in entries if item]
    if not usable:
        raise CatalogueError(f"{output.get('name')} 的当前模式不受原生桥支持")
    if len(usable) > MAX_MONITOR_MODES:
        usable = usable[:MAX_MONITOR_MODES]
    return usable


def _monitor(index, output, friendly, device_path):
    size, position = output.get('size'), output.get('pos')
    if not isinstance(size, dict) or not isinstance(position, dict):
        raise CatalogueError(f"{output.get('name')} 缺少尺寸或位置")
    name = output.get('name')
    if not isinstance(name, str) or not name:
        raise CatalogueError(f'输出 #{index} 缺少名称')
    for axis in ('x', 'y'):
        value = position.get(axis)
        if not isinstance(value, int) or abs(value) > POSITION_LIMIT:
            raise CatalogueError(f'{name} 的 {axis} 坐标超出原生桥范围')
    scale = output.get('scale')
    if not isinstance(scale, (int, float)) or not MIN_SCALE <= float(scale) <= MAX_SCALE:
        raise CatalogueError(f'{name} 的缩放不受支持')
    if output.get('rotation') != ROTATION_NONE:
        raise CatalogueError(f'{name} 已旋转，原生桥暂不支持')
    if output.get('replicationSource'):
        raise CatalogueError(f'{name} 处于镜像模式，原生桥暂不支持')

    # KScreen's priority is 1 for the primary output; 0 means "not set".
    primary = output.get('priority') == 1
    refresh_millihz = _millihz(output.get('refreshRate') or 0)
    if not refresh_millihz:
        raise CatalogueError(f'{name} 缺少刷新率')
    modes = _modes_for(output, size, refresh_millihz, _scale_milli(scale))

    gdi_name = _clip(f'\\.\\DISPLAY{index + 1}', GDI_NAME_BYTES)
    return dict(index=index, x=position['x'], y=position['y'],
                width=size['width'], height=size['height'],
                refresh=round(refresh_millihz / 1000),
                scale=float(scale), primary=primary, virtual=False,
                gdi_name=gdi_name, friendly=_clip(friendly, FRIENDLY_BYTES),
                device_path=_clip(device_path, DEVICE_PATH_BYTES), modes=modes)


def build_catalogue(outputs=None, friendly_names=None):
    """Turn a KScreen layout into the monitor catalogue the bridge consumes.

    Only enabled, connected outputs are reported: an output that is off has no
    Windows desktop to place, and reporting it would create a monitor the user
    cannot reach.  Output order follows KScreen, and ``gdi_name`` is derived
    from the position in this list so it stays unique.
    """
    if outputs is None:
        outputs = query_outputs()
    usable = [item for item in outputs
              if isinstance(item, dict) and item.get('enabled') is True
              and item.get('connected') is True]
    if not usable:
        raise CatalogueError('没有已启用且已连接的输出')
    if len(usable) > MAX_MONITORS:
        raise CatalogueError(f'输出数超过原生桥上限 {MAX_MONITORS}')

    monitors = []
    for index, output in enumerate(usable):
        name = output.get('name') or f'output{index}'
        friendly = (friendly_names or {}).get(name) or f'{name} (UUWay)'
        monitors.append(_monitor(index, output, friendly, f'\\\\?\\{name}'))

    if not any(item['primary'] for item in monitors):
        # The bridge expects one primary; KScreen may report priority 0 when the
        # user never chose one, and the first output is the origin by convention.
        monitors[0]['primary'] = True
    return dict(version=1, serial=1, monitors=monitors)
