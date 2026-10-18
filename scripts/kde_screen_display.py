"""KDE/KScreen backend for the native display bridge.

``native_display_config.DisplayTransaction`` and ``DisplayGuardian`` were written
against Mutter, but every compositor write they perform goes through four
backend methods: ``identity``, ``current``, ``configure`` and (optionally)
``validate_observed``.  This module supplies those four on top of KScreen, so
the rollback guardian, the per-output journals and the Win32 catalogue keep
working unchanged on Plasma.

Two things KScreen does differently from Mutter and that this module has to
absorb:

* There is no compositor serial.  ``kscreen-doctor -j`` is a snapshot with no
  revision counter, so the serial is derived from the snapshot content itself.
  Any external layout change therefore invalidates a pinned serial, which is
  exactly the guarantee ``DisplayTransaction`` relies on.
* ``kscreen-doctor`` writes configuration; it has no dry-run mode.  The
  ``verify_only`` pass therefore validates the target against the advertised
  mode list and the scale-mask rules instead of asking the compositor to
  rehearse the change.

Rotation and mirroring are refused rather than approximated: the builder emits
one unrotated, unmirrored rectangle per output, so accepting them here would
describe a desktop that does not exist.
"""
import json
import math
import subprocess
from pathlib import Path

from native_display_config import DisplayTransaction, MAX_REFRESH_HZ
from native_display_topology import planned_topology

KSCREEN = 'kscreen-doctor'
# Mirrors UURB_DISPLAY_MAX_MONITORS.
MAX_MONITORS = 8
# The C consumer stores gdi_name in char[16] and requires the "\\\\.\\DISPLAY"
# prefix, so only these names are reachable from Windows.
GDI_PREFIX = '\\\\.\\DISPLAY'
MIN_SCALE, MAX_SCALE = 0.5, 4.0
ROTATION_NONE = 1


class KScreenError(RuntimeError):
    """KScreen cannot serve the requested display operation."""


def _number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _millihz(refresh_hz):
    return int(round(float(refresh_hz) * 1000))


def _advertised_scales(scale):
    """Scales the native bridge can represent, restricted to the active one.

    ``UURB_DISPLAY_SCALE_COUNT`` is a fixed 12-entry table; anything else is
    dropped by the C consumer's mask.  KScreen reports one active scale per
    output and rejects scales the panel does not support, so advertising only
    that value is the honest answer -- a range we cannot apply would let UU
    request a scale that fails at apply time.
    """
    milli = int(round(float(scale) * 1000))
    if milli not in (1000, 1250, 1500, 1750, 2000, 2250, 2500, 3000, 3500, 4000, 4500, 5000):
        return None
    return [float(scale)]


def query_layout(environment=None):
    """Read one KScreen snapshot; raise rather than return a partial view."""
    try:
        result = subprocess.run([KSCREEN, '-j'], capture_output=True, text=True,
                                timeout=10, env=environment)
    except FileNotFoundError as error:
        raise KScreenError('找不到 kscreen-doctor') from error
    except subprocess.TimeoutExpired as error:
        raise KScreenError('kscreen-doctor -j 超时') from error
    if result.returncode != 0:
        raise KScreenError(f'{KSCREEN} -j 失败（退出码 {result.returncode}）')
    try:
        data = json.loads(result.stdout)
    except ValueError as error:
        raise KScreenError(f'{KSCREEN} -j 输出无法解析：{error}') from error
    outputs = data.get('outputs') if isinstance(data, dict) else None
    if not isinstance(outputs, list):
        raise KScreenError('KScreen 布局缺少 outputs 列表')
    return outputs


def decode_outputs(outputs):
    """Validate the snapshot and return ``(active, physical)``.

    ``active`` lists the enabled outputs as unrotated logical rectangles in the
    order Windows will enumerate them; ``physical`` maps every connected
    connector to its full advertised mode list, including disabled outputs.
    """
    physical, active = {}, []
    for output in outputs:
        if not isinstance(output, dict) or output.get('connected') is not True:
            continue
        name = output.get('name')
        if not isinstance(name, str) or not name or len(name) > 64 or name in physical:
            raise KScreenError('KScreen 报告了无效或重复的输出名')
        modes = output.get('modes')
        if not isinstance(modes, list) or not 1 <= len(modes) <= 256:
            raise KScreenError(f'{name} 的模式列表超出原生桥范围')
        if output.get('rotation') != ROTATION_NONE:
            raise KScreenError(f'{name} 已旋转，原生桥暂不支持')
        if output.get('replicationSource'):
            raise KScreenError(f'{name} 处于镜像模式，原生桥暂不支持')

        scale = output.get('scale')
        if not _number(scale) or not MIN_SCALE <= float(scale) <= MAX_SCALE:
            raise KScreenError(f'{name} 的缩放不受支持')
        scales = _advertised_scales(scale)
        if scales is None:
            raise KScreenError(f'{name} 的缩放 {scale} 不是原生桥可表示的值')

        entries, seen, over_rate = [], set(), {}
        for mode in modes:
            size = mode.get('size') if isinstance(mode, dict) else None
            milli = _millihz(mode.get('refreshRate') or 0) if isinstance(mode, dict) else 0
            width = size.get('width') if isinstance(size, dict) else None
            height = size.get('height') if isinstance(size, dict) else None
            if (type(width) is not int or type(height) is not int or not 2 <= width <= 4096 or
                    not 2 <= height <= 4096 or width % 2 or height % 2):
                continue
            hertz = round(milli / 1000)
            if not 1 <= hertz <= MAX_REFRESH_HZ:
                over_rate[str(mode.get('id'))] = f'{width}x{height}@{hertz}'
                continue
            identifier = str(mode.get('id'))
            if not identifier or identifier in seen:
                continue
            seen.add(identifier)
            entries.append(dict(id=identifier, width=width, height=height,
                                refresh=round(milli / 1000), scales=scales))
        if not entries:
            raise KScreenError(f'{name} 没有原生桥可用的模式')
        current_id = str(output.get('currentModeId'))
        current = next((item for item in entries if item['id'] == current_id), None)
        if current is None and current_id in over_rate:
            # Do not silently drop a fast panel out of the catalogue: making UU
            # see every output is the whole point of this backend. Say which
            # mode is at fault so the user can pick a lower refresh instead of
            # debugging a bridge that quietly fell back to one screen.
            raise KScreenError(
                f'{name} 的当前模式 {over_rate[current_id]} 超过原生桥上限 {MAX_REFRESH_HZ} Hz，'
                f'请在系统设置里为它选一个不高于 {MAX_REFRESH_HZ} Hz 的模式')
        physical[name] = dict(modes=entries, current=current,
                              enabled=output.get('enabled') is True,
                              priority=output.get('priority'))

        if output.get('enabled') is not True:
            # A disabled output has no rectangle on the desktop, so it cannot
            # be enumerated as a monitor; it is retained only for identity.
            continue
        if current is None:
            raise KScreenError(f'{name} 的当前模式不属于原生桥可用集合')
        size, position = output.get('size'), output.get('pos')
        if not isinstance(size, dict) or not isinstance(position, dict):
            raise KScreenError(f'{name} 缺少尺寸或位置')
        x, y = position.get('x'), position.get('y')
        if any(type(value) is not int or abs(value) > 32767 for value in (x, y)):
            raise KScreenError(f'{name} 的桌面位置超出原生桥范围')
        # The reported size is the mode, not the desktop rectangle: the logical
        # rectangle is the mode divided by the scale (KWin's layout-mode 2).
        # The native bridge carries mode geometry, and Windows derives each
        # monitor's rectangle from the position plus the mode, so both numbers
        # have to come from the same mode the compositor calls current.
        expected = (round(current['width'] / float(scale)), round(current['height'] / float(scale)))
        if (size.get('width'), size.get('height')) != (current['width'], current['height']):
            raise KScreenError(f'{name} 的桌面尺寸与当前模式不符')

        active.append(dict(connector=name, x=x, y=y, width=current['width'], height=current['height'],
                           logical=(expected[0], expected[1]), scale=float(scale), mode=current['id'],
                           refresh=current['refresh'], primary=output.get('priority') == 1))

    if not active:
        raise KScreenError('没有已启用且已连接的输出')
    if len(active) > MAX_MONITORS:
        raise KScreenError(f'启用的输出数超过原生桥上限 {MAX_MONITORS}')
    if sum(item['primary'] for item in active) > 1:
        # Windows requires exactly one primary device.
        raise KScreenError('KScreen 报告了多个主输出')
    return active, physical


def order_layout(active):
    """Put the primary origin output first, matching the Mutter enumeration.

    ``\\\\.\\DISPLAY1`` must be the desktop origin so UU's default screen and the
    primary flag agree with what the user sees.
    """
    origin = [item for item in active if item['primary'] and not item['x'] and not item['y']]
    origin += [item for item in active if not item['x'] and not item['y'] and item not in origin]
    if origin:
        return [origin[0]] + sorted((item for item in active if item is not origin[0]),
                                    key=lambda item: (item['y'], item['x'], item['connector']))
    return sorted(active, key=lambda item: (item['y'], item['x'], item['connector']))


def layout_serial(active, physical):
    """Derive a change-detecting serial from the snapshot.

    KScreen has no configuration revision, so a pinned serial has to come from
    the content.  Everything an external change can move is included, which is
    the property ``DisplayTransaction`` needs: a stale serial must not be able
    to authorise a write against a layout that has since changed.
    """
    import zlib
    payload = json.dumps([{key: item[key] for key in
                           ('connector', 'x', 'y', 'width', 'height', 'scale', 'mode', 'primary')}
                          for item in sorted(active, key=lambda item: item['connector'])],
                         sort_keys=True, separators=(',', ':'), allow_nan=False).encode()
    # Never 0: the wire treats an absent/zero serial as "unpinned".
    return (zlib.crc32(payload) & 0x7fffffff) or 1


def topology_of(active):
    """Mutter-shaped layout description, reused so the planner is unchanged.

    ``native_display_topology.planned_topology`` keeps neighbouring screens
    attached when one of them resizes, and that rule is not Mutter-specific.
    Expressing the KScreen layout in the same shape means the KDE backend gets
    that behaviour from the reviewed code instead of a second copy of it.
    """
    return dict(connected=sorted(item['connector'] for item in active),
                logical=[dict(x=item['x'], y=item['y'], scale=item['scale'], transform=0,
                              size=[item['logical'][0], item['logical'][1]],
                              primary=item['primary'],
                              monitors=[dict(connector=item['connector'], mode=item['mode'])])
                         for item in order_layout(active)],
                global_scale_required=False)


def layout_command(topology):
    """One atomic ``kscreen-doctor`` invocation for a whole planned layout.

    KScreen applies every setting in a single command, which is what makes a
    complete-layout rewrite possible here: the Mutter backend cannot rewrite
    another output's mode, but it does have to correct the other outputs'
    positions, and KScreen will reject a layout with a gap or an overlap.  So
    every output is described on each write.
    """
    if topology['logical'][0]['x'] or topology['logical'][0]['y']:
        raise KScreenError('主输出必须位于原点')
    rectangles = []
    for logical in topology['logical']:
        if len(logical['monitors']) != 1:
            raise KScreenError('无法单独修改镜像输出的一个成员')
        rectangles.append((logical['monitors'][0]['connector'],
                           (logical['x'], logical['y'],
                            logical['x'] + logical['size'][0], logical['y'] + logical['size'][1])))
    identifiers = [item[0] for item in rectangles]
    if len(set(identifiers)) != len(identifiers):
        raise KScreenError('规划后的布局包含重复输出')
    for index, (name, rect) in enumerate(rectangles):
        if rect[2] <= rect[0] or rect[3] <= rect[1]:
            raise KScreenError(f'{name} 的规划矩形为空')
        for other, target in rectangles[index + 1:]:
            if rect[0] < target[2] and target[0] < rect[2] and rect[1] < target[3] and target[1] < rect[3]:
                raise KScreenError(f'{name} 与 {other} 的规划矩形重叠')
    # KScreen lays outputs out by tracing adjacency from the origin.  Adding a
    # mode to a screen that is not attached to the origin screen can leave it
    # unreachable, so require the planned layout to stay connected.
    attached, pending = {rectangles[0][0]}, list(rectangles[1:])
    while pending:
        found = False
        for entry in list(pending):
            for name, rect in rectangles:
                if name not in attached:
                    continue
                if (_adjacent(rect, entry[1]) or _adjacent(entry[1], rect)):
                    attached.add(entry[0]); pending.remove(entry); found = True
                    break
            if found:
                break
        if not found:
            raise KScreenError(f'{pending[0][0]} 与主输出不相邻，KScreen 会拒绝该布局')

    arguments = []
    for logical in sorted(topology['logical'], key=lambda item: item['monitors'][0]['connector']):
        name = logical['monitors'][0]['connector']
        mode = logical['monitors'][0]['mode']
        if not isinstance(mode, str) or not mode:
            raise KScreenError(f'{name} 的规划模式无效')
        arguments.append('output.%s.mode.%s' % (name, mode))
        arguments.append('output.%s.scale.%s' % (name, logical['scale']))
        arguments.append('output.%s.position.%d,%d' % (name, logical['x'], logical['y']))
    return [KSCREEN, *arguments]


def _adjacent(rect, other):
    """True when two layout rectangles touch along an edge with shared span."""
    if rect[0] == other[2] or rect[2] == other[0]:
        return rect[1] < other[3] and other[1] < rect[3]
    if rect[1] == other[3] or rect[3] == other[1]:
        return rect[0] < other[2] and other[0] < rect[2]
    return False


class KdeScreenDisplay:
    """One output of a KScreen layout, with the Mutter backend's interface."""

    def __init__(self, connector, environment=None):
        if not isinstance(connector, str) or not connector or len(connector) > 64:
            raise ValueError('An explicit bounded output connector is required')
        self.connector = connector
        self.environment = environment
        # DisplayRouter assigns this before use; it is the Windows index.
        self.output_index = 0

    def _layout(self):
        active, physical = decode_outputs(query_layout(self.environment))
        return active, physical, order_layout(active)

    def identity(self):
        try:
            boot = Path('/proc/sys/kernel/random/boot_id').read_text().strip()
        except OSError:
            boot = 'unknown'
        return [boot, 'kde-kscreen-v1', self.connector]

    def _selected(self, active, physical, ordered):
        item = next((entry for entry in active if entry['connector'] == self.connector), None)
        if item is None:
            raise KScreenError(f'输出 {self.connector} 当前未启用')
        entry = physical[self.connector]
        return dict(serial=layout_serial(active, physical), connector=self.connector,
                    mode=item['mode'], scale=item['scale'], refresh=item['refresh'],
                    width=item['width'], height=item['height'], modes=entry['modes'],
                    # KScreen reports logical coordinates, which is Mutter's
                    # layout mode 2; the planner divides the mode by the scale
                    # for exactly this reason.
                    layout_mode=2, can_change_layout=False, underscanning=False,
                    supports_underscanning=False, multi_output=len(active) != 1,
                    topology=[{key: value for key, value in sorted(place.items())}
                              for place in ordered])

    def layout(self, state):
        """``state`` with ``topology`` in the Mutter shape the planner expects.

        ``decode_state`` keeps the whole layout readable for the same reason:
        the planner has to correct the other outputs' positions after the
        selected one changes size, and it cannot do that blind.
        """
        return dict(state, topology=topology_of(
            [dict(connector=place['connector'], x=place['x'], y=place['y'],
                  width=place['width'], height=place['height'], scale=place['scale'],
                  mode=place['mode'], refresh=place['refresh'],
                  primary=place['primary'], logical=tuple(place['logical']))
             for place in state['topology']]))

    def current(self):
        active, physical, ordered = self._layout()
        return self._selected(active, physical, ordered)

    def monitors(self):
        active, physical, ordered = self._layout()
        result = []
        for index, item in enumerate(ordered):
            entry = physical[item['connector']]
            friendly = '{} (UUWay)'.format(item['connector'])
            result.append(dict(index=index, connector=item['connector'],
                               gdi_name='%s%d' % (GDI_PREFIX, index + 1),
                               # The C consumer uses ``strlen(json) < bufsize``.
                               friendly=friendly[:127],
                               virtual=False, x=item['x'], y=item['y'],
                               width=item['width'], height=item['height'],
                               refresh=item['refresh'], scale=item['scale'],
                               primary=item['primary'], mode=item['mode'],
                               device_path='\\\\?\\DISPLAY#UURB#%s#%d' % (item['connector'], index),
                               modes=[{key: mode[key] for key in ('width', 'height', 'refresh', 'scales')}
                                      for mode in entry['modes']]))
        return result

    def _target_mode(self, state, target):
        if isinstance(target.get('mode'), str):
            mode = next((item for item in state['modes'] if item['id'] == target['mode']), None)
            if mode is None:
                raise KScreenError('请求的模式已不在当前模式列表中')
            return mode
        width, height = target.get('width'), target.get('height')
        refresh = target.get('refresh', 0)
        candidates = [item for item in state['modes'] if item['width'] == width and item['height'] == height and
                      (refresh in (0, 1) or abs(item['refresh'] - refresh) < 0.75)]
        if not candidates:
            raise KScreenError('请求的分辨率或刷新率不在当前模式列表中')
        return max(candidates, key=lambda item: item['refresh'])

    def configure(self, state, target, verify_only):
        if state['connector'] != self.connector:
            raise KScreenError('显示事务属于另一个输出')
        mode = self._target_mode(state, target)
        scale = float(target['scale'])
        if not MIN_SCALE <= scale <= MAX_SCALE:
            raise KScreenError('请求的缩放不受支持')
        if _advertised_scales(scale) is None:
            raise KScreenError('请求的缩放不是原生桥可表示的值')
        # ``planned_topology`` raises on a stale/missing mode or an identity
        # that is no longer unique, so both passes are validated fully.
        planned = planned_topology(self.layout(state), dict(mode=mode['id'], scale=scale))
        command = layout_command(planned)
        if verify_only:
            # kscreen-doctor has no rehearsal mode, so verification is the
            # planning pass above: it rejects the same targets the compositor
            # would. The apply pass rebuilds and re-validates the command, so a
            # rejected target can never reach the compositor.
            return
        report = subprocess.run(command, capture_output=True, text=True, timeout=15,
                                env=self.environment)
        if report.returncode != 0:
            raise KScreenError('kscreen-doctor 拒绝该显示配置（退出码 %d）' % report.returncode)

    def restore_layout(self, state):
        """KDE has no virtual-display layout to recover; refuse rather than guess."""
        raise KScreenError('KDE 后端不支持虚拟屏布局恢复')


def transaction(connector, environment=None):
    """A display transaction pinned to one KScreen output."""
    backend = KdeScreenDisplay(connector, environment)
    return backend, DisplayTransaction(backend)

