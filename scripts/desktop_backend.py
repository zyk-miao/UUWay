"""Desktop-specific, read-only topology for the native input/capture worker."""
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess


def _packaged_wine_directory():
    """The AUR package ships its own hash-verified WineHQ 11.0 here.

    Kept as a seam so tests do not depend on whether this host has uuway-git
    installed.
    """
    return Path('/opt/uuway/wine-11.0/bin')


def wine_bin_directory(system=Path('/opt/wine-stable/bin'), local=None):
    local = local if local is not None else Path.home() / '.local/opt/uuway/wine-11.0/bin'
    packaged = _packaged_wine_directory()
    if (packaged / 'wine').is_file():
        return packaged
    return local if not (system / 'wine').is_file() and (local / 'wine').is_file() else system


def plasma_wayland(environ=None):
    environ = os.environ if environ is None else environ
    return (environ.get('XDG_SESSION_TYPE') == 'wayland' and
            'KDE' in environ.get('XDG_CURRENT_DESKTOP', '').split(':'))


def plasma_workspace_size(connector):
    """Bounding box of the enabled outputs, plus the connector's own rectangle.

    The pointer confinement needs the workspace span: the compositor maps an
    absolute device's range across the whole workspace, so being able to reach
    only one output means covering that output's share of this rectangle.
    Returns ``None`` when the layout cannot be read or the connector is not an
    enabled output.
    """
    environment = dict(os.environ, QT_LINUX_ACCESSIBILITY_ALWAYS_ON='0',
                       QT_ACCESSIBILITY='0', NO_AT_BRIDGE='1')
    try:
        result = subprocess.run(['kscreen-doctor', '-j'], capture_output=True, text=True,
                                timeout=5, check=True, env=environment)
        outputs = json.loads(result.stdout).get('outputs')
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    if not isinstance(outputs, list):
        return None
    return plasma_workspace_size_from(outputs, connector)


def plasma_workspace_size_from(outputs, connector):
    """The part of :func:`plasma_workspace_size` that does not read the desktop."""
    boxes, selected = [], None
    for output in outputs:
        if not isinstance(output, dict) or output.get('enabled') is not True:
            continue
        size, position = output.get('size'), output.get('pos')
        if not isinstance(size, dict) or not isinstance(position, dict):
            continue
        width, height = size.get('width'), size.get('height')
        x, y = position.get('x'), position.get('y')
        if any(type(value) is not int for value in (width, height, x, y)) or width < 2 or height < 2:
            continue
        boxes.append((x, y, x + width, y + height))
        # KScreen reports the mode size, which is what the compositor's
        # proportional mapping is expressed in.
        if output.get('name') == connector and output.get('rotation') == 1:
            selected = dict(x=x, y=y, width=width, height=height)
    if not boxes or selected is None:
        return None
    left = min(box[0] for box in boxes)
    top = min(box[1] for box in boxes)
    right = max(box[2] for box in boxes)
    bottom = max(box[3] for box in boxes)
    return dict(output=selected, workspace=dict(left=left, top=top,
                                                width=right - left, height=bottom - top))


def plasma_topology(data):
    """Pick one usable output out of a possibly multi-output KDE layout.

    The native input layer maps absolute coordinates onto a single captured
    output, so exactly one output has to be chosen.  What upstream does for
    Mutter by selecting the primary/origin layout is done here for KScreen:
    every enabled, connected, unmirrored, unrotated output sitting at the
    origin is a candidate, and the primary one wins.

    This deliberately replaces the earlier "exactly one enabled output" rule,
    which made a second monitor a hard startup failure instead of a choice.
    """
    outputs = data.get('outputs') if isinstance(data, dict) else None
    if not isinstance(outputs, list) or not 1 <= len(outputs) <= 16:
        raise RuntimeError('Invalid KDE output list')

    def usable(output):
        if not isinstance(output, dict) or output.get('enabled') is not True:
            return False
        if output.get('connected') is not True or not isinstance(output.get('name'), str):
            return False
        if not 0 < len(output['name']) <= 128:
            return False
        if output.get('rotation') != 1 or output.get('replicationSource', 0) != 0:
            return False
        position, size = output.get('pos'), output.get('size')
        if not isinstance(position, dict) or position.get('x') != 0 or position.get('y') != 0:
            return False
        if not isinstance(size, dict) or not all(
                type(size.get(key)) is int and 2 <= size[key] <= 4096 and size[key] % 2 == 0
                for key in ('width', 'height')):
            return False
        scale = output.get('scale')
        if type(scale) not in (int, float) or not math.isfinite(scale) or not 0.5 <= scale <= 4:
            return False
        modes = output.get('modes')
        if not isinstance(modes, list) or not 1 <= len(modes) <= 256:
            return False
        current = [mode for mode in modes
                   if isinstance(mode, dict) and mode.get('id') == output.get('currentModeId')]
        if len(current) != 1 or current[0].get('size') != size:
            return False
        return True

    enabled = [output for output in outputs if isinstance(output, dict) and output.get('enabled')]
    candidates = [output for output in enabled if usable(output)]
    if not candidates:
        if len(enabled) != 1:
            raise RuntimeError('KDE 没有位于原点的可用输出；请把要串流的显示器设为主屏且保持未镜像、未旋转')
        # Exactly one output is on but its layout is unsupported: keep the
        # precise message the single-output case has always produced.
        raise RuntimeError('Unsupported KDE output layout')
    # KScreen reports which output is primary; fall back to the first candidate.
    output = next((item for item in candidates if item.get('priority') == 1), candidates[0])

    size, scale = output['size'], output['scale']
    # KScreen does not expose Mutter's serial. A stable state fingerprint lets
    # the existing worker detect changes without reporting EDID or monitor IDs.
    state = [output['name'], output['currentModeId'], size, scale, output['rotation']]
    generation = int.from_bytes(hashlib.sha256(json.dumps(state, sort_keys=True).encode()).digest()[:4], 'big')
    return dict(generation=generation, connectors=[output['name']],
                layout=[dict(x=0, y=0, scale=float(scale), transform=0, outputs=1)],
                modes=[dict(width=size['width'], height=size['height'])])


def current_plasma_topology():
    # Screen geometry queries do not need AT-SPI. Avoid registering a new
    # short-lived accessible application on every topology poll.
    environment = dict(os.environ, QT_LINUX_ACCESSIBILITY_ALWAYS_ON='0',
                       QT_ACCESSIBILITY='0', NO_AT_BRIDGE='1')
    result = subprocess.run(['kscreen-doctor', '-j'], capture_output=True, text=True,
                            timeout=5, check=True, env=environment)
    return plasma_topology(json.loads(result.stdout))
