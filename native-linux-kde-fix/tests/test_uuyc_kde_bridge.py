"""Native client's Mutter contract and Portal permission/lifetime boundaries."""
import importlib.util
import array
import os
from pathlib import Path
import subprocess
import socket
import struct
import tempfile
import sys
import threading
import time
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
spec = importlib.util.spec_from_file_location('uuyc_kde_bridge',
    Path(__file__).resolve().parents[1] / 'scripts/uuyc-kde-bridge.py')
bridge = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bridge)


def monitor():
    return dict(connector='eDP-1', friendly='Panel', mode='1', width=1920, height=1080,
                scale=1.25, refresh=60, logical_x=100, logical_y=20, primary=True, transform=0)


class BridgeTests(unittest.TestCase):
    def test_uu_wheel_direction_is_corrected_for_kde_on_both_axes(self):
        worker = bridge.Bridge.__new__(bridge.Bridge)
        worker.portal = Mock()
        for dx, dy in ((0., 10.), (0., -10.), (10., 0.), (-10., 0.), (0., 0.)):
            with self.subTest(dx=dx, dy=dy):
                worker.input({}, 'NotifyPointerAxis', (dx, dy, 3))
                worker.portal.notify.assert_called_with('NotifyPointerAxis', 'dd', (-dx, -dy))
        for axis in (0, 1):
            for steps in (-1, 0, 1):
                worker.input({}, 'NotifyPointerAxisDiscrete', (axis, steps))
                worker.portal.notify.assert_called_with('NotifyPointerAxisDiscrete', 'ui', (axis, -steps))

    def test_finger_and_continuous_scrolling_keep_their_direction(self):
        worker = bridge.Bridge.__new__(bridge.Bridge)
        worker.portal = Mock()
        for flags in (0, 1, 4, 5, 8, 9):
            worker.input({}, 'NotifyPointerAxis', (2.5, -3., flags))
            worker.portal.notify.assert_called_with('NotifyPointerAxis', 'dd', (2.5, -3.))

    def test_wayland_proxy_preserves_bytes_descriptors_and_peer_identity(self):
        with tempfile.TemporaryDirectory() as directory:
            upstream = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            upstream.bind(directory + '/wayland-test')
            upstream.listen(1)
            upstream.settimeout(3)
            with patch.dict(os.environ, XDG_RUNTIME_DIR=directory, WAYLAND_DISPLAY='wayland-test'):
                proxy = bridge.WaylandProxy()
            client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            server = None
            try:
                client.settimeout(3)
                client.connect(str(proxy.path))
                pid, uid, _ = struct.unpack('3i', client.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
                self.assertEqual((pid, uid), (os.getpid(), os.getuid()))
                server, _ = upstream.accept()
                server.settimeout(3)
                for source, destination in ((client, server), (server, client)):
                    read_fd, write_fd = os.pipe()
                    try:
                        os.write(write_fd, b'Wayland descriptor payload')
                        source.sendmsg([b'protocol bytes'], [(socket.SOL_SOCKET, socket.SCM_RIGHTS,
                                                           array.array('i', [read_fd]))])
                        data, controls, flags, _ = destination.recvmsg(4096, socket.CMSG_SPACE(4), socket.MSG_CMSG_CLOEXEC)
                        self.assertEqual(data, b'protocol bytes')
                        self.assertFalse(flags & socket.MSG_CTRUNC)
                        descriptors = array.array('i', controls[0][2])
                        try:
                            self.assertEqual(len(descriptors), 1)
                            self.assertFalse(os.get_inheritable(descriptors[0]))
                            self.assertEqual(os.read(descriptors[0], 100), b'Wayland descriptor payload')
                        finally:
                            for descriptor in descriptors:
                                os.close(descriptor)
                    finally:
                        os.close(read_fd)
                        os.close(write_fd)
                proxy.close()
                self.assertFalse(proxy.path.exists())
                self.assertEqual(client.recv(1), b'')
            finally:
                if not proxy.closed:
                    proxy.close()
                client.close()
                if server:
                    server.close()
                upstream.close()

    def test_display_state_preserves_native_mutter_wire_types_and_logical_coordinates(self):
        state = bridge.display_state(dict(serial=7, monitors=[monitor()]))
        self.assertEqual(state.get_type_string(), bridge.STATE_SIGNATURE)
        serial, physical, logical, properties = state.unpack()
        self.assertEqual(serial, 7)
        self.assertEqual(physical[0][1][0][1:3], (1920, 1080))
        self.assertEqual(logical[0][:3], (100, 20, 1.25))
        self.assertEqual(properties['layout-mode'], 1)

    def test_native_layout_retains_165_hz_and_rotated_outputs(self):
        size = dict(width=1920, height=1080)
        output = dict(name='eDP-1', connected=True, enabled=True, currentModeId='1',
                      modes=[dict(id='1', size=size, refreshRate=165.014)],
                      pos=dict(x=0, y=0), scale=1.25, rotation=2)
        with patch.object(bridge, 'plasma_state', return_value=dict(outputs=[output])):
            layout = bridge.layout_state()
        self.assertEqual(layout['monitors'][0]['refresh'], 165.014)
        self.assertEqual(layout['monitors'][0]['transform'], 1)

    def test_mutter_contract_over_a_real_private_dbus(self):
        completed = subprocess.run(['dbus-run-session', '--', '/usr/bin/python3',
            str(Path(__file__).resolve()), '--private-contract'], capture_output=True,
            text=True, timeout=15)
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)

    def test_cancelled_authorization_closes_the_portal_session(self):
        portal = bridge.Portal(Mock(), Path('/unused'), Mock())
        portal.request = Mock(side_effect=[dict(session_handle='/session'), {}, {},
                                           RuntimeError('permission denied')])
        with patch.object(bridge.restore, 'load_restore_token', return_value=None):
            with self.assertRaisesRegex(RuntimeError, 'permission denied'):
                portal.start()
        self.assertIsNone(portal.session)
        self.assertEqual(portal.streams, [])
        self.assertFalse(portal.busy)

    def test_normal_local_apps_are_denied_input_access(self):
        worker = bridge.Bridge.__new__(bridge.Bridge)
        worker.allowed = {}
        worker.bus = Mock()
        worker.bus.call_sync.return_value.unpack.return_value = [dict(UnixUserID=os.getuid(), ProcessID=123)]
        with patch.object(bridge.os, 'readlink', return_value='/usr/bin/unrelated'):
            with self.assertRaises(PermissionError):
                worker.authorize_caller(':1.unrelated')

    def test_root_backend_authenticated_as_desktop_user_is_still_accepted(self):
        worker = bridge.Bridge.__new__(bridge.Bridge)
        worker.allowed = {}
        worker.bus = Mock()
        worker.bus.call_sync.return_value.unpack.return_value = [dict(UnixUserID=os.getuid(), ProcessID=123)]
        with patch.object(bridge.os, 'readlink', side_effect=PermissionError), \
             patch.object(bridge.Path, 'read_text', return_value='Name:\tuuyc_server\nUid:\t0\t0\t0\t0\n'):
            worker.authorize_caller(':1.root-backend')
        self.assertTrue(worker.allowed[':1.root-backend'])

    def test_unreadable_executable_does_not_authorize_an_unprivileged_caller(self):
        worker = bridge.Bridge.__new__(bridge.Bridge)
        worker.allowed = {}
        worker.bus = Mock()
        worker.bus.call_sync.return_value.unpack.return_value = [dict(UnixUserID=os.getuid(), ProcessID=123)]
        with patch.object(bridge.os, 'readlink', side_effect=PermissionError), \
             patch.object(bridge.Path, 'read_text', return_value='Uid:\t1000\t1000\t1000\t1000\n'):
            with self.assertRaises(PermissionError):
                worker.authorize_caller(':1.unrelated')

    def test_unselected_output_is_never_substituted_with_another_screen(self):
        portal = bridge.Portal(Mock(), Path('/unused'), Mock())
        portal.start = Mock()
        portal.streams = [(42, dict(position=(0, 0), size=(1920, 1080)))]
        with self.assertRaisesRegex(RuntimeError, 'not selected'):
            portal.stream(monitor())
        portal.streams = [(43, dict(position=(100, 20), size=(1536, 864)))]
        self.assertEqual(portal.stream(monitor())[0], 43)

    def test_input_requires_an_active_portal_grant(self):
        portal = bridge.Portal(Mock(), Path('/unused'), Mock())
        with self.assertRaisesRegex(RuntimeError, 'no longer active'):
            portal.notify('NotifyKeyboardKeycode', 'iu', (30, 1))
        portal.bus.call_sync.assert_not_called()

    def test_input_conversion_and_released_key_tracking(self):
        worker = bridge.Bridge.__new__(bridge.Bridge)
        worker.portal = Mock()
        item = dict(keys=set(), buttons=set())
        worker.input(item, 'NotifyKeyboardKeycode', (79, True))
        worker.portal.notify.assert_called_with('NotifyKeyboardKeycode', 'iu', (79, 1))
        self.assertEqual(item['keys'], {('NotifyKeyboardKeycode', 79)})
        worker.input(item, 'NotifyKeyboardKeycode', (79, False))
        self.assertEqual(item['keys'], set())
        worker.input(item, 'NotifyPointerMotionRelative', (2.5, -3.0))
        worker.portal.notify.assert_called_with('NotifyPointerMotion', 'dd', (2.5, -3.0))

    def test_absolute_pointer_does_not_use_another_clients_stream(self):
        worker = bridge.Bridge.__new__(bridge.Bridge)
        worker.portal = Mock()
        worker.objects = {'/stream': dict(owner=':1.other', started=True, monitor=monitor())}
        with self.assertRaisesRegex(ValueError, 'Unknown'):
            worker.input(dict(owner=':1.client'), 'NotifyPointerMotionAbsolute', ('/stream', 2., 3.))
        worker.portal.notify.assert_not_called()
        worker.objects['/stream']['owner'] = ':1.client'
        worker.portal.stream.return_value = (42, {})
        worker.input(dict(owner=':1.client'), 'NotifyPointerMotionAbsolute', ('/stream', 2., 3.))
        worker.portal.notify.assert_called_with('NotifyPointerMotionAbsolute', 'udd', (42, 2., 3.))

    def test_revocation_closes_sessions_even_with_pressed_inputs(self):
        worker = bridge.Bridge.__new__(bridge.Bridge)
        worker.bus = Mock()
        worker.portal = Mock()
        worker.portal.notify.side_effect = RuntimeError('Portal permission is no longer active')
        item = dict(path='/session', interface=bridge.RD + '.Session', owner=':1.client',
                    session_id='abc', registration=9, keys={('NotifyKeyboardKeycode', 30)}, buttons={272})
        worker.objects = {'/session': item}
        worker.revoked()
        self.assertEqual(worker.objects, {})
        worker.bus.unregister_object.assert_called_once_with(9)
        worker.bus.emit_signal.assert_called_once_with(':1.client', '/session', bridge.RD + '.Session', 'Closed', None)

    def test_foreign_session_cannot_be_linked_to_capture(self):
        worker = bridge.Bridge.__new__(bridge.Bridge)
        worker.objects = {'/session': dict(owner=':1.other', session_id='abc')}
        with self.assertRaises(PermissionError):
            worker.call(dict(interface=bridge.SC, path='/cast'), ':1.client', 'CreateSession',
                        ({'remote-desktop-session-id': 'abc'},))


def private_contract():
    """Exercise Gio marshalling and session lifecycle without desktop capture."""
    with patch.object(bridge, 'layout_state', return_value=dict(serial=7, monitors=[monitor()])):
        service = bridge.Bridge(Path('/unused'))
    # This override is confined to a new, private test bus with no real portal.
    service.authorize_caller = Mock()
    service.portal = Mock()
    service.portal.stream.return_value = (42, {})
    thread = threading.Thread(target=service.loop.run)
    thread.start()
    client = bridge.Gio.DBusConnection.new_for_address_sync(os.environ['DBUS_SESSION_BUS_ADDRESS'],
        bridge.Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT |
        bridge.Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION, None, None)

    def call(destination, path, iface, name, signature=None, values=()):
        return client.call_sync(destination, path, iface, name,
            bridge.GLib.Variant(signature, values) if signature else None, None,
            bridge.Gio.DBusCallFlags.NONE, 3000, None).unpack()

    try:
        state = call(bridge.DC, '/org/gnome/Mutter/DisplayConfig', bridge.DC, 'GetCurrentState')
        assert state[0] == 7
        rd = call(bridge.RD, '/org/gnome/Mutter/RemoteDesktop', bridge.RD, 'CreateSession')[0]
        session_id = call(bridge.RD, rd, 'org.freedesktop.DBus.Properties', 'Get', '(ss)',
                          (bridge.RD + '.Session', 'SessionId'))[0]
        sc = call(bridge.SC, '/org/gnome/Mutter/ScreenCast', bridge.SC, 'CreateSession', '(a{sv})',
                  ({'remote-desktop-session-id': bridge.GLib.Variant('s', session_id)},))[0]
        stream = call(bridge.SC, sc, bridge.SC + '.Session', 'RecordMonitor', '(sa{sv})',
                      ('eDP-1', {'cursor-mode': bridge.GLib.Variant('u', 2)}))[0]
        parameters = call(bridge.SC, stream, 'org.freedesktop.DBus.Properties', 'Get', '(ss)',
                          (bridge.SC + '.Stream', 'Parameters'))[0]
        assert parameters['size'] == (1536, 864)
        nodes = []
        client.signal_subscribe(bridge.SC, bridge.SC + '.Stream', 'PipeWireStreamAdded', stream,
            None, bridge.Gio.DBusSignalFlags.NONE, lambda *args: nodes.append(args[5].unpack()[0]))
        call(bridge.RD, rd, bridge.RD + '.Session', 'Start')
        deadline = time.monotonic() + 2
        while not nodes and time.monotonic() < deadline:
            time.sleep(0.01)
        assert nodes == [42], nodes
        call(bridge.RD, rd, bridge.RD + '.Session', 'NotifyKeyboardKeycode', '(ub)', (79, True))
        service.portal.notify.assert_called_with('NotifyKeyboardKeycode', 'iu', (79, 1))
        call(bridge.RD, rd, bridge.RD + '.Session', 'NotifyPointerMotionAbsolute', '(sdd)',
             (stream, 100., 200.))
        service.portal.notify.assert_called_with('NotifyPointerMotionAbsolute', 'udd', (42, 100., 200.))
        call(bridge.RD, rd, bridge.RD + '.Session', 'Stop')
        service.portal.notify.assert_called_with('NotifyKeyboardKeycode', 'iu', (79, 0))
        assert set(service.objects) == {'/org/gnome/Mutter/DisplayConfig',
                                       '/org/gnome/Mutter/RemoteDesktop', '/org/gnome/Mutter/ScreenCast'}
    finally:
        service.close()
        thread.join(timeout=3)
        client.close_sync(None)


if __name__ == '__main__':
    if '--private-contract' in sys.argv:
        private_contract()
    else:
        unittest.main()
