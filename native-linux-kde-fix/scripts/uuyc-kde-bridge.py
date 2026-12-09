#!/usr/bin/python3
"""Translate the native UU Linux Mutter API subset to KDE's public Portal.

Run in the logged-in Plasma Wayland session. The portal owns the permission
dialog and its revocation; no compositor security settings are changed.
"""
import argparse
import array
import fcntl
import hashlib
import importlib.util
import json
import math
import os
from pathlib import Path
import secrets
import signal
import socket
import struct
import threading
import time

from gi.repository import Gio, GLib, GLibUnix

from desktop_backend import plasma_state, plasma_wayland

RD = 'org.gnome.Mutter.RemoteDesktop'
SC = 'org.gnome.Mutter.ScreenCast'
DC = 'org.gnome.Mutter.DisplayConfig'
PORTAL = 'org.freedesktop.portal.Desktop'
PORTAL_PATH = '/org/freedesktop/portal/desktop'
REMOTE = 'org.freedesktop.portal.RemoteDesktop'
CAST = 'org.freedesktop.portal.ScreenCast'
STATE_SIGNATURE = '(ua((ssss)a(siiddada{sv})a{sv})a(iiduba(ssss)a{sv})a{sv})'


class WaylandProxy:
    """Keep the adapter's Wayland and D-Bus peer identities consistent.

    Forward opaque protocol bytes and file descriptors to the actual KWin
    socket. Portal permission is still required for capture and input.
    """
    def __init__(self):
        runtime = Path(os.environ['XDG_RUNTIME_DIR'])
        self.path = runtime / 'uuyc-kde-wayland'
        original = Path(os.environ['WAYLAND_DISPLAY'])
        self.upstream = str(original if original.is_absolute() else runtime / original)
        if self.upstream == str(self.path):
            raise RuntimeError('Wayland proxy must connect directly to KWin')
        self.lock = open(str(self.path) + '.lock', 'a')
        fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.path.unlink(missing_ok=True)
        self.listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.listener.bind(str(self.path))
        os.chmod(self.path, 0o600)
        self.listener.listen(16)
        self.clients = set()
        self.guard = threading.Lock()
        self.closed = False
        threading.Thread(target=self.accept, daemon=True).start()

    def accept(self):
        while not self.closed:
            try:
                client, _ = self.listener.accept()
                _, uid, _ = struct.unpack('3i', client.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
                if uid not in (0, os.getuid()):
                    client.close()
                    continue
                server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                try:
                    server.connect(self.upstream)
                except OSError:
                    server.close()
                    client.close()
                    continue
                with self.guard:
                    if self.closed:
                        client.close()
                        server.close()
                        return
                    self.clients.update((client, server))
                threading.Thread(target=self.forward, args=(client, server), daemon=True).start()
                threading.Thread(target=self.forward, args=(server, client), daemon=True).start()
            except OSError:
                return

    def forward(self, source, destination):
        try:
            while True:
                data, controls, flags, _ = source.recvmsg(65536, socket.CMSG_SPACE(256 * 4), socket.MSG_CMSG_CLOEXEC)
                descriptors = []
                try:
                    for level, kind, payload in controls:
                        if level == socket.SOL_SOCKET and kind == socket.SCM_RIGHTS:
                            descriptors.extend(array.array('i', payload))
                    if flags & socket.MSG_CTRUNC:
                        raise RuntimeError('Truncated Wayland descriptors')
                    if not data:
                        break
                    sent = destination.sendmsg([data], controls)
                    if sent < len(data):
                        destination.sendall(data[sent:])
                finally:
                    for descriptor in descriptors:
                        os.close(descriptor)
        except (OSError, RuntimeError):
            pass
        finally:
            for endpoint in (source, destination):
                try:
                    endpoint.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
            # Each forwarding thread owns its source socket only.
            with self.guard:
                self.clients.discard(source)
                source.close()

    def close(self):
        self.closed = True
        self.listener.close()
        with self.guard:
            for endpoint in self.clients:
                try:
                    endpoint.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
        self.path.unlink(missing_ok=True)
        self.lock.close()

spec = importlib.util.spec_from_file_location('uuyc_portal_state', Path(__file__).with_name('probe-wayland-portal.py'))
restore = importlib.util.module_from_spec(spec)
spec.loader.exec_module(restore)


def log(event, **fields):
    print(json.dumps(dict(event=event, **fields)), flush=True)


def method(name, inputs='', outputs=''):
    def arguments(types, direction):
        # Each supplied entry is one complete D-Bus type, including containers.
        return ''.join(f'<arg type="{item}" direction="{direction}"/>' for item in types.split('|') if item)
    return f'<method name="{name}">{arguments(inputs, "in")}{arguments(outputs, "out")}</method>'


def interface(name, members):
    return Gio.DBusNodeInfo.new_for_xml(f'<node><interface name="{name}">{members}</interface></node>').interfaces[0]


INTERFACES = {
    RD: interface(RD, method('CreateSession', outputs='o') +
                  '<property name="Version" type="i" access="read"/>' +
                  '<property name="SupportedDeviceTypes" type="u" access="read"/>'),
    SC: interface(SC, method('CreateSession', 'a{sv}', 'o') +
                  '<property name="Version" type="i" access="read"/>'),
    DC: interface(DC, method('GetCurrentState', outputs='u|a((ssss)a(siiddada{sv})a{sv})|a(iiduba(ssss)a{sv})|a{sv}') +
                  '<signal name="MonitorsChanged"/>'),
    RD + '.Session': interface(RD + '.Session', method('Start') + method('Stop') +
        method('NotifyKeyboardKeycode', 'u|b') + method('NotifyKeyboardKeysym', 'u|b') +
        method('NotifyPointerButton', 'i|b') + method('NotifyPointerMotionAbsolute', 's|d|d') +
        method('NotifyPointerMotionRelative', 'd|d') + method('NotifyPointerAxis', 'd|d|u') +
        method('NotifyPointerAxisDiscrete', 'u|i') + '<signal name="Closed"/>' +
        '<property name="SessionId" type="s" access="read"/>' +
        '<property name="CapsLockState" type="b" access="read"/>' +
        '<property name="NumLockState" type="b" access="read"/>'),
    SC + '.Session': interface(SC + '.Session', method('Start') + method('Stop') +
        method('RecordMonitor', 's|a{sv}', 'o') + '<signal name="Closed"/>'),
    SC + '.Stream': interface(SC + '.Stream', method('Start') + method('Stop') +
        '<signal name="PipeWireStreamAdded"><arg type="u"/></signal>' +
        '<property name="Parameters" type="a{sv}" access="read"/>'),
}


def display_state(layout):
    monitors, logical = [], []
    for monitor in layout['monitors']:
        identity = (monitor['connector'], 'KDE', monitor['friendly'], '')
        mode = (str(monitor['mode']), monitor['width'], monitor['height'], float(monitor['refresh']),
                float(monitor['scale']), [float(monitor['scale'])],
                {'is-current': GLib.Variant('b', True), 'is-preferred': GLib.Variant('b', True)})
        monitors.append((identity, [mode], {'display-name': GLib.Variant('s', monitor['friendly']),
                        'is-builtin': GLib.Variant('b', monitor['connector'].startswith('eDP'))}))
        # The portal and Mutter both use compositor logical coordinates.
        logical.append((monitor['logical_x'], monitor['logical_y'], float(monitor['scale']),
                        monitor['transform'], monitor['primary'], [identity], {}))
    return GLib.Variant(STATE_SIGNATURE, (layout['serial'], monitors, logical,
                        {'layout-mode': GLib.Variant('u', 1)}))


def layout_state():
    raw = plasma_state()
    monitors = []
    for output in raw['outputs']:
        if not output.get('enabled') or not output.get('connected') or output.get('replicationSource', 0):
            continue
        mode = next(m for m in output['modes'] if m['id'] == output['currentModeId'])
        scale = output['scale']
        if not math.isfinite(scale) or scale <= 0:
            raise ValueError('Invalid KDE output scale')
        monitors.append(dict(connector=output['name'], friendly=output['name'], mode=mode['id'],
            width=mode['size']['width'], height=mode['size']['height'], refresh=mode['refreshRate'],
            logical_x=output['pos']['x'], logical_y=output['pos']['y'], scale=scale,
            transform={1: 0, 2: 1, 4: 2, 8: 3}[output['rotation']], priority=output.get('priority', 0)))
    if not monitors:
        raise RuntimeError('No enabled KDE monitor')
    primary = min(monitors, key=lambda m: (m['priority'] or 999, m['logical_y'], m['logical_x']))
    for monitor in monitors:
        monitor['primary'] = monitor is primary
    serial = int.from_bytes(hashlib.sha256(json.dumps(monitors, sort_keys=True).encode()).digest()[:4], 'big')
    return dict(serial=serial, monitors=monitors)


class Portal:
    def __init__(self, bus, state_file, closed):
        self.bus, self.state_file, self.on_closed = bus, state_file, closed
        self.session = None
        self.streams = []
        self.subscription = None
        self.busy = False
        # The portal registry accepts one application id per D-Bus connection.
        # Registering again after a revoked session fails with "Connection
        # already associated with an application ID", so remember the success.
        self.registered = False

    def call(self, iface, name, signature=None, values=(), path=PORTAL_PATH):
        return self.bus.call_sync(PORTAL, path, iface, name,
            GLib.Variant(signature, values) if signature else None, None,
            Gio.DBusCallFlags.NONE, 10000, None)

    def request(self, iface, name, signature, values, options):
        token = 'uuyc_kde_' + secrets.token_hex(12)
        sender = self.bus.get_unique_name()[1:].replace('.', '_')
        path = f'{PORTAL_PATH}/request/{sender}/{token}'
        replies = []
        subscription = self.bus.signal_subscribe(PORTAL, 'org.freedesktop.portal.Request',
            'Response', path, None, Gio.DBusSignalFlags.NONE,
            lambda *args: replies.append(args[5].unpack()))
        try:
            handle = self.call(iface, name, signature,
                (*values, dict(options, handle_token=GLib.Variant('s', token)))).unpack()[0]
            if handle != path:
                raise RuntimeError('Unexpected portal request handle')
            context = GLib.MainContext.default()
            deadline = time.monotonic() + 120
            while not replies and time.monotonic() < deadline:
                for _ in range(32):
                    if not context.pending():
                        break
                    context.iteration(False)
                if not replies:
                    time.sleep(0.005)
            if not replies or replies[0][0] != 0:
                raise RuntimeError('Portal permission denied, cancelled or timed out')
            return replies[0][1]
        finally:
            self.bus.signal_unsubscribe(subscription)
            if not replies:
                try:
                    self.call('org.freedesktop.portal.Request', 'Close', path=path)
                except GLib.Error:
                    pass

    def start(self):
        if self.session and self.streams:
            return
        if self.busy:
            raise RuntimeError('Portal authorization is already in progress')
        self.busy = True
        try:
            if not self.registered:
                self.bus.call_sync(PORTAL, PORTAL_PATH, 'org.freedesktop.host.portal.Registry', 'Register',
                    GLib.Variant('(sa{sv})', ('uuyc', {})), None, Gio.DBusCallFlags.NONE, 10000, None)
                self.registered = True
            self.session = self.request(REMOTE, 'CreateSession', '(a{sv})', (),
                {'session_handle_token': GLib.Variant('s', 'uuyc_kde_' + secrets.token_hex(12))})['session_handle']
            self.subscription = self.bus.signal_subscribe(PORTAL, 'org.freedesktop.portal.Session',
                'Closed', self.session, None, Gio.DBusSignalFlags.NONE, self._closed)
            options = {'types': GLib.Variant('u', 3), 'persist_mode': GLib.Variant('u', 2)}
            token = restore.load_restore_token(self.state_file)
            if token:
                options['restore_token'] = GLib.Variant('s', token)
            self.request(REMOTE, 'SelectDevices', '(oa{sv})', (self.session,), options)
            self.request(CAST, 'SelectSources', '(oa{sv})', (self.session,),
                {'types': GLib.Variant('u', 1), 'multiple': GLib.Variant('b', True),
                 'cursor_mode': GLib.Variant('u', 4)})
            log('portal_authorization_requested')
            result = self.request(REMOTE, 'Start', '(osa{sv})', (self.session, ''), {})
            if result.get('restore_token'):
                restore.save_restore_token(self.state_file, result['restore_token'])
            if result.get('devices', 0) & 3 != 3 or not result.get('streams'):
                raise RuntimeError('Screen, keyboard and pointer permissions are required')
            self.streams = result['streams']
            log('portal_ready', streams=len(self.streams), devices=result['devices'],
                nodes=[node for node, _ in self.streams])
        except Exception:
            self.close()
            raise
        finally:
            self.busy = False

    def _closed(self, *args):
        self.session = None
        self.streams = []
        self.on_closed()

    def close(self):
        if self.subscription:
            self.bus.signal_unsubscribe(self.subscription)
            self.subscription = None
        if self.session:
            try:
                self.call('org.freedesktop.portal.Session', 'Close', path=self.session)
            except (GLib.Error, RuntimeError):
                pass
        self.session = None
        self.streams = []

    def stream(self, monitor):
        self.start()
        matches = [(node, props) for node, props in self.streams
                   if tuple(props.get('position', ())) == (monitor['logical_x'], monitor['logical_y'])]
        if len(matches) != 1:
            raise RuntimeError('Requested monitor was not selected in the KDE sharing dialog')
        return matches[0]

    def notify(self, name, signature, values):
        if not self.session or not self.streams:
            raise RuntimeError('Portal permission is no longer active')
        self.call(REMOTE, name, '(oa{sv}' + signature + ')', (self.session, {}, *values))


class Bridge:
    def __init__(self, state_file):
        self.bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        self.portal = Portal(self.bus, state_file, self.revoked)
        self.objects, self.names = {}, []
        self.layout = layout_state()
        self.serial = 0
        self.allowed = {}
        self.display_clients = set()
        self.loop = GLib.MainLoop()
        self.reauth_source = None
        self.reauth_failures = 0
        self.stopping = False
        for name in (RD, SC, DC):
            reply = self.bus.call_sync('org.freedesktop.DBus', '/org/freedesktop/DBus',
                'org.freedesktop.DBus', 'RequestName', GLib.Variant('(su)', (name, 4)),
                None, Gio.DBusCallFlags.NONE, 5000, None).unpack()[0]
            if reply != 1:
                self.close()
                raise RuntimeError('Mutter service already exists; refusing to replace it')
            self.names.append(name)
            self.register('/' + name.replace('.', '/'), name)
        self.subscription = self.bus.signal_subscribe('org.freedesktop.DBus', 'org.freedesktop.DBus',
            'NameOwnerChanged', '/org/freedesktop/DBus', None, Gio.DBusSignalFlags.NONE, self.owner_changed)
        self.timer = GLib.timeout_add_seconds(3, self.refresh)

    def register(self, path, iface, **values):
        item = dict(interface=iface, path=path, **values)
        item['registration'] = self.bus.register_object(path, INTERFACES[iface], self.dispatch, self.property, None)
        self.objects[path] = item
        return item

    def new(self, iface, owner, **values):
        self.serial += 1
        return self.register('/' + iface.rsplit('.', 1)[0].replace('.', '/') + '/uuyc_kde_' + str(self.serial),
                             iface, owner=owner, started=False, **values)

    def authorize_caller(self, sender):
        if sender in self.allowed:
            return
        credentials = self.bus.call_sync('org.freedesktop.DBus', '/org/freedesktop/DBus',
            'org.freedesktop.DBus', 'GetConnectionCredentials', GLib.Variant('(s)', (sender,)),
            None, Gio.DBusCallFlags.NONE, 3000, None).unpack()[0]
        uid, pid = credentials.get('UnixUserID'), credentials.get('ProcessID')
        if uid == 0:
            self.allowed[sender] = True
            return
        if uid == os.getuid() and pid:
            try:
                executable = os.readlink(f'/proc/{pid}/exe')
            except OSError:
                executable = ''
                # The native root backend authenticates its desktop-bus
                # connection as this user, then restores root credentials.
                # It remains within the root callers already trusted above.
                try:
                    status = Path(f'/proc/{pid}/status').read_text()
                    if any(line.split()[1:2] == ['0'] for line in status.splitlines()
                           if line.startswith('Uid:')):
                        self.allowed[sender] = True
                        return
                except OSError:
                    pass
            if executable in ('/opt/uuyc/bin/uuyc', '/opt/uuyc/bin/uuyc_server',
                              '/opt/uuyc/bin/StreamerCodecDetector'):
                self.allowed[sender] = True
                return
        raise PermissionError('This compatibility service accepts only the installed native UU client')

    def dispatch(self, connection, sender, path, iface, name, params, invocation):
        try:
            if iface == DC:
                if sender not in self.display_clients:
                    self.display_clients.add(sender)
                    log('native_display_query', client=sender)
                invocation.return_value(display_state(self.layout))
                return
            self.authorize_caller(sender)
            item = self.objects[path]
            if item.get('owner', sender) != sender:
                raise PermissionError('Session belongs to another client')
            args = params.unpack()
            result = self.call(item, sender, name, args)
            invocation.return_value(result)
        except Exception as error:
            log('dbus_call_failed', interface=iface, method=name, reason=str(error))
            invocation.return_dbus_error('org.freedesktop.DBus.Error.Failed', str(error))

    def call(self, item, sender, name, args):
        iface, path = item['interface'], item['path']
        if iface == RD and name == 'CreateSession':
            session = self.new(RD + '.Session', sender, session_id=secrets.token_hex(12), keys=set(), buttons=set())
            log('remote_session_created')
            return GLib.Variant('(o)', (session['path'],))
        if iface == SC and name == 'CreateSession':
            parent = args[0].get('remote-desktop-session-id')
            if parent and not any(o.get('owner') == sender and o.get('session_id') == parent
                                  for o in self.objects.values()):
                raise PermissionError('Unknown remote desktop session')
            session = self.new(SC + '.Session', sender, parent=parent)
            log('capture_session_created', linked=bool(parent))
            return GLib.Variant('(o)', (session['path'],))
        if iface == SC + '.Session' and name == 'RecordMonitor':
            connector, properties = args
            if properties.get('cursor-mode', 0) not in (0, 1, 2):
                raise ValueError('Unsupported cursor mode')
            monitor = next((m for m in self.layout['monitors'] if m['connector'] == connector), None)
            if monitor is None:
                raise ValueError('Requested monitor is unavailable')
            # KDE metadata mode supplies clean video and cursor shape separately,
            # as required by the native client's dedicated cursor reader.
            stream = self.new(SC + '.Stream', sender, parent=path, monitor=monitor)
            return GLib.Variant('(o)', (stream['path'],))
        if name == 'Stop':
            self.stop(item)
            return None
        if name == 'Start':
            self.portal.start()
            item['started'] = True
            if iface == RD + '.Session':
                sessions = [o for o in self.objects.values() if o.get('parent') == item['session_id']]
            else:
                sessions = [item]
            for session in sessions:
                streams = [o for o in self.objects.values() if o.get('parent') == session['path']]
                if session['interface'] == SC + '.Stream':
                    streams = [session]
                for stream in streams:
                    node, _ = self.portal.stream(stream['monitor'])
                    stream['started'] = True
                    GLib.idle_add(self.announce, stream['path'], node)
            return None
        if iface == RD + '.Session' and name.startswith('Notify'):
            if not item['started']:
                raise RuntimeError('Remote session has not started')
            self.input(item, name, args)
            return None
        raise ValueError('Unsupported Mutter method')

    def input(self, item, name, args):
        if name in ('NotifyKeyboardKeycode', 'NotifyKeyboardKeysym'):
            code, down = args
            self.portal.notify(name, 'iu', (code, int(down)))
            key = (name, code)
            item['keys'].add(key) if down else item['keys'].discard(key)
        elif name == 'NotifyPointerButton':
            code, down = args
            self.portal.notify(name, 'iu', (code, int(down)))
            item['buttons'].add(code) if down else item['buttons'].discard(code)
        elif name == 'NotifyPointerMotionRelative':
            self.portal.notify('NotifyPointerMotion', 'dd', args)
        elif name == 'NotifyPointerMotionAbsolute':
            stream = self.objects.get(args[0])
            if not stream or stream.get('owner') != item['owner'] or not stream.get('started'):
                raise ValueError('Unknown or inactive capture stream')
            node, _ = self.portal.stream(stream['monitor'])
            # UU addresses the stream in the physical buffer size it receives,
            # while Mutter and KDE's Portal take absolute pointer positions in
            # the compositor's logical space. Without this the pointer lands
            # `scale` times too far right and down on fractional scaling.
            scale = float(stream['monitor']['scale'])
            x, y = args[1], args[2]
            if scale != 1.0:
                x, y = x / scale, y / scale
            self.portal.notify(name, 'udd', (node, x, y))
        elif name == 'NotifyPointerAxis':
            dx, dy, flags = args
            # UU's wheel events need their direction reversed on KDE's
            # Portal input path. Leave finger/continuous sources unchanged.
            if flags & 2:
                dx, dy = -dx, -dy
            self.portal.notify(name, 'dd', (dx, dy))
        elif name == 'NotifyPointerAxisDiscrete':
            axis, steps = args
            self.portal.notify(name, 'ui', (axis, -steps))

    def announce(self, path, node):
        if path in self.objects and self.objects[path].get('started'):
            self.bus.emit_signal(self.objects[path]['owner'], path, SC + '.Stream',
                                 'PipeWireStreamAdded', GLib.Variant('(u)', (node,)))
            log('pipewire_stream_announced', node=node)
        return False

    def property(self, connection, sender, path, iface, name):
        item = self.objects[path]
        if name == 'Version':
            return GLib.Variant('i', 3 if iface == SC else 1)
        if name == 'SupportedDeviceTypes':
            return GLib.Variant('u', 3)
        if name == 'SessionId':
            return GLib.Variant('s', item['session_id'])
        if name in ('CapsLockState', 'NumLockState'):
            suffix = 'capslock' if name == 'CapsLockState' else 'numlock'
            active = any(p.read_text().strip() == '1' for p in Path('/sys/class/leds').glob(f'*::{suffix}/brightness'))
            return GLib.Variant('b', active)
        if name == 'Parameters':
            m = item['monitor']
            width, height = m['width'], m['height']
            if m['transform'] in (1, 3):
                width, height = height, width
            return GLib.Variant('a{sv}', {'position': GLib.Variant('(ii)', (m['logical_x'], m['logical_y'])),
                'size': GLib.Variant('(ii)', (round(width / m['scale']), round(height / m['scale']))),
                'output-name': GLib.Variant('s', m['connector'])})
        return None

    def stop(self, item):
        path = item['path']
        for child in list(self.objects.values()):
            if child.get('parent') in (path, item.get('session_id', path)):
                self.stop(child)
        for name, code in item.get('keys', ()):
            try:
                self.portal.notify(name, 'iu', (code, 0))
            except (GLib.Error, RuntimeError):
                pass
        for code in item.get('buttons', ()):
            try:
                self.portal.notify('NotifyPointerButton', 'iu', (code, 0))
            except (GLib.Error, RuntimeError):
                pass
        if item['interface'].endswith('.Session'):
            self.bus.emit_signal(item['owner'], path, item['interface'], 'Closed', None)
        self.bus.unregister_object(item['registration'])
        self.objects.pop(path, None)

    def owner_changed(self, *args):
        name, old, new = args[5].unpack()
        if not new:
            self.allowed.pop(name, None)
            self.display_clients.discard(name)
            for item in list(self.objects.values()):
                if item.get('owner') == name and item['path'] in self.objects:
                    self.stop(item)

    def revoked(self):
        log('portal_revoked')
        for item in list(self.objects.values()):
            if item.get('owner') and item['path'] in self.objects:
                self.stop(item)
        # A monitor plug or mode change closes the portal session. Without a
        # new one the bridge keeps advertising capture streams that can never
        # start, and the controller shows a frozen or missing picture until
        # the service is restarted by hand.
        self.schedule_reauth()

    def schedule_reauth(self):
        """Re-acquire a portal session after a layout change or an external revoke.

        Runs from a timer rather than the caller so the portal wait cannot
        re-enter the refresh timer. Failures back off and stop after a few
        attempts instead of spinning on a machine that will not grant again.
        """
        if self.stopping or self.reauth_source is not None:
            return
        delay = min(1500 << min(self.reauth_failures, 4), 30000)

        def attempt():
            self.reauth_source = None
            if self.stopping:
                return False
            if self.portal.busy:
                # An authorization is already running; try again shortly
                # instead of dropping the request.
                self.schedule_reauth()
                return False
            try:
                self.portal.start()
            except Exception as error:
                self.reauth_failures += 1
                log('portal_reauth_failed', reason=str(error), failures=self.reauth_failures)
                if self.reauth_failures < 5:
                    self.schedule_reauth()
            else:
                self.reauth_failures = 0
                log('portal_reauth_ready', streams=len(self.portal.streams))
            return False

        self.reauth_source = GLib.timeout_add(delay, attempt)

    def refresh(self):
        if self.portal.busy:
            # An authorization is iterating the main context; closing or
            # relaying out now would tear down the session it is building.
            return True
        try:
            layout = layout_state()
            if layout['serial'] != self.layout['serial']:
                self.revoked()
                self.portal.close()
                self.layout = layout
                self.bus.emit_signal(None, '/org/gnome/Mutter/DisplayConfig', DC, 'MonitorsChanged', None)
                log('display_layout_changed')
        except Exception as error:
            log('display_query_failed', reason=str(error))
        return True

    def close(self):
        self.stopping = True
        if self.reauth_source is not None:
            GLib.source_remove(self.reauth_source)
            self.reauth_source = None
        self.revoked()
        self.portal.close()
        for name in self.names:
            self.bus.call_sync('org.freedesktop.DBus', '/org/freedesktop/DBus', 'org.freedesktop.DBus',
                'ReleaseName', GLib.Variant('(s)', (name,)), None, Gio.DBusCallFlags.NONE, 3000, None)
        self.names.clear()
        self.loop.quit()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--authorize', action='store_true', help='Obtain screen and input permission at startup')
    parser.add_argument('--state-file', type=Path, default=Path.home() / '.local/state/uuyc-kde/portal.json')
    args = parser.parse_args()
    if not plasma_wayland():
        parser.error('An active Plasma Wayland desktop is required')
    args.state_file.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    bridge = Bridge(args.state_file)
    wayland = WaylandProxy()
    for sig in (signal.SIGINT, signal.SIGTERM):
        GLibUnix.signal_add(GLib.PRIORITY_DEFAULT, sig, lambda: (bridge.close(), False)[1])
    try:
        log('bridge_ready', monitors=len(bridge.layout['monitors']))
        if args.authorize:
            try:
                bridge.portal.start()
            except (GLib.Error, RuntimeError) as error:
                log('portal_authorization_failed', reason=str(error))
        endpoint = os.environ.get('NOTIFY_SOCKET')
        if endpoint:
            with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM | socket.SOCK_CLOEXEC) as notifier:
                notifier.connect('\0' + endpoint[1:] if endpoint.startswith('@') else endpoint)
                notifier.sendall(b'READY=1\nSTATUS=KDE compatibility interfaces ready')
        bridge.loop.run()
    finally:
        bridge.close()
        wayland.close()


if __name__ == '__main__':
    main()
