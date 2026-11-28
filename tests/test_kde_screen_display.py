"""KScreen display backend: catalogue shape, planning and refinement rules.

The C consumer rejects the whole catalogue when any field falls outside its
buffers, and a rejected catalogue makes the bridge fall back to a single output
with no user-visible error.  These tests therefore check the exact limits
(``strlen < bufsize``, one primary, a mode matching the current geometry)
rather than only the happy path.
"""
import copy
import importlib.util
import json
from pathlib import Path
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]

import sys
sys.path.insert(0, str(ROOT / 'scripts'))

spec = importlib.util.spec_from_file_location('kde_screen_display', ROOT / 'scripts/kde_screen_display.py')
kde = importlib.util.module_from_spec(spec)
spec.loader.exec_module(kde)


def layout():
    """A two-output KScreen snapshot with fractional scaling on both."""
    return [
        dict(name='eDP-1', connected=True, enabled=True, priority=1, rotation=1,
             replicationSource=0, scale=1.5, currentModeId='2',
             size=dict(width=2560, height=1600), pos=dict(x=0, y=0),
             modes=[dict(id='1', refreshRate=60.0, size=dict(width=2560, height=1600)),
                    dict(id='2', refreshRate=165.0019989, size=dict(width=2560, height=1600))]),
        dict(name='HDMI-A-1', connected=True, enabled=True, priority=2, rotation=1,
             replicationSource=0, scale=1.25, currentModeId='3',
             size=dict(width=1920, height=1080), pos=dict(x=1707, y=0),
             modes=[dict(id='3', refreshRate=60.0, size=dict(width=1920, height=1080)),
                    dict(id='4', refreshRate=59.94, size=dict(width=1920, height=1080)),
                    dict(id='12', refreshRate=75.0289, size=dict(width=1024, height=768)),
                    dict(id='13', refreshRate=75.0, size=dict(width=1025, height=768))]),
    ]


class DecodeTests(unittest.TestCase):
    def test_logical_rectangle_comes_from_the_mode_not_the_kscreen_size(self):
        # KScreen reports the mode size; KWin lays the desktop out in logical
        # pixels, and the two only agree at 100% scale.  Reporting the mode as
        # the desktop rectangle would put HDMI-A-1 on top of eDP-1.
        active, physical = kde.decode_outputs(layout())
        self.assertEqual([item['connector'] for item in active], ['eDP-1', 'HDMI-A-1'])
        self.assertEqual((active[0]['width'], active[0]['height']), (2560, 1600))
        self.assertEqual(active[0]['logical'], (1707, 1067))
        self.assertEqual(active[1]['logical'], (1536, 864))
        self.assertEqual(active[1]['x'], 1707)

    def test_disabled_output_is_retained_for_identity_but_not_enumerated(self):
        data = layout()
        data[1]['enabled'] = False
        active, physical = kde.decode_outputs(data)
        self.assertEqual([item['connector'] for item in active], ['eDP-1'])
        self.assertIn('HDMI-A-1', physical)

    def test_oversized_mode_list_is_reported_rather_than_truncated(self):
        data = layout()
        data[0]['modes'] = data[0]['modes'] * 200
        with self.assertRaisesRegex(kde.KScreenError, '模式列表'):
            kde.decode_outputs(data)

    def test_odd_or_oversized_modes_are_dropped_not_reported(self):
        # Windows display modes are even-sized and the native bridge bounds
        # them at 4096; a reported odd mode would fail the C consumer instead.
        active, physical = kde.decode_outputs(layout())
        self.assertNotIn('13', [mode['id'] for mode in physical['HDMI-A-1']['modes']])
        self.assertIn('12', [mode['id'] for mode in physical['HDMI-A-1']['modes']])

    def test_rotated_mirrored_and_multi_primary_layouts_are_refused(self):
        for mutate, pattern in ((lambda data: data[0].__setitem__('rotation', 2), '已旋转'),
                                (lambda data: data[0].__setitem__('replicationSource', 1), '镜像'),
                                (lambda data: data[1].__setitem__('priority', 1), '多个主输出')):
            data = layout()
            mutate(data)
            with self.subTest(pattern=pattern), self.assertRaisesRegex(kde.KScreenError, pattern):
                kde.decode_outputs(data)

    def test_a_current_mode_above_the_ceiling_names_the_output_and_the_limit(self):
        # The old 144 Hz ceiling made a 165 Hz panel fail with no explanation.
        data = layout()
        original = kde.MAX_REFRESH_HZ
        kde.MAX_REFRESH_HZ = 144
        try:
            with self.assertRaisesRegex(kde.KScreenError, 'eDP-1.*144 Hz'):
                kde.decode_outputs(data)
        finally:
            kde.MAX_REFRESH_HZ = original

    def test_non_representable_scale_is_refused_instead_of_rounded(self):
        data = layout()
        data[0]['scale'] = 1.33
        with self.assertRaisesRegex(kde.KScreenError, '缩放'):
            kde.decode_outputs(data)

    def test_serial_tracks_every_field_an_external_change_can_move(self):
        # DisplayTransaction pins the serial it enumerated with, so a stale
        # serial must not survive any of these. The first three move the *other*
        # output, which is exactly what an unrelated Win32 write does.
        def move_hdmi(data):
            data[1]['pos'] = dict(x=1600, y=0)

        def rate_hdmi(data):
            data[1]['currentModeId'] = '4'

        def scale_edp(data):
            data[0]['scale'] = 1.0
            data[0]['size'] = dict(width=2560, height=1600)

        def rate_edp(data):
            data[0]['currentModeId'] = '1'

        def drop_hdmi(data):
            data[1]['enabled'] = False

        active, physical = kde.decode_outputs(layout())
        base = kde.layout_serial(active, physical)
        for name, mutate in (('move', move_hdmi), ('rate-other', rate_hdmi),
                             ('scale-self', scale_edp), ('rate-self', rate_edp),
                             ('disable', drop_hdmi)):
            data = layout()
            mutate(data)
            moved, moved_physical = kde.decode_outputs(data)
            with self.subTest(name=name):
                self.assertNotEqual(kde.layout_serial(moved, moved_physical), base)
        self.assertEqual(kde.layout_serial(active, physical), base)
        self.assertNotEqual(base, 0)


class CatalogueTests(unittest.TestCase):
    def test_monitor_catalogue_field_limits(self):
        active, physical = kde.decode_outputs(layout())
        backend = kde.KdeScreenDisplay.__new__(kde.KdeScreenDisplay)
        backend.connector, backend.environment, backend.output_index = 'eDP-1', None, 0
        backend._layout = lambda: (active, physical, kde.order_layout(active))
        monitors = backend.monitors()
        self.assertEqual([item['gdi_name'] for item in monitors], ['\\\\.\\DISPLAY1', '\\\\.\\DISPLAY2'])
        self.assertEqual([item['primary'] for item in monitors], [True, False])
        for item in monitors:
            self.assertLess(len(item['gdi_name'].encode()), 16)
            self.assertLess(len(item['friendly'].encode()), 128)
            self.assertLess(len(item['device_path'].encode()), 192)
            self.assertTrue(item['gdi_name'].startswith('\\\\.\\DISPLAY'))
            self.assertIsInstance(item['primary'], bool)
            self.assertIsInstance(item['virtual'], bool)
            for mode in item['modes']:
                self.assertEqual(set(mode), {'width', 'height', 'refresh', 'scales'})
        # The state must name the very rectangle the catalogue advertises, or
        # Windows and the capture target disagree about where the screen is.
        state = backend.current()
        self.assertEqual(state['width'], monitors[0]['width'])
        self.assertEqual(state['mode'], monitors[0]['mode'])
        self.assertEqual([place['connector'] for place in state['topology']],
                         [item['connector'] for item in monitors])

    def test_friendly_names_are_truncated_on_a_byte_budget(self):
        data = layout()
        data[0]['name'] = 'X' * 63
        active, physical = kde.decode_outputs(data)
        backend = kde.KdeScreenDisplay.__new__(kde.KdeScreenDisplay)
        backend.connector, backend.environment, backend.output_index = data[0]['name'], None, 0
        backend._layout = lambda: (active, physical, kde.order_layout(active))
        friendly = backend.monitors()[0]['friendly']
        self.assertLess(len(friendly.encode()), 128)
        self.assertTrue(friendly)


class LayoutCommandTests(unittest.TestCase):
    def setUp(self):
        self.active, self.physical = kde.decode_outputs(layout())
        self.backend = kde.KdeScreenDisplay.__new__(kde.KdeScreenDisplay)
        self.backend.connector, self.backend.environment, self.backend.output_index = 'HDMI-A-1', None, 1
        self.backend._layout = lambda: (copy.deepcopy(self.active), copy.deepcopy(self.physical),
                                        kde.order_layout(self.active))
        self.state = self.backend.current()

    def test_shrinking_one_screen_keeps_the_neighbour_attached(self):
        # KScreen rejects a layout with a gap. The planner has to move the
        # neighbour when the selected screen changes size.
        planned = kde.planned_topology(self.backend.layout(self.state), dict(mode='12', scale=1.25))
        sizes = {entry['monitors'][0]['connector']: entry['size'] for entry in planned['logical']}
        # 1024x768 at 1.25 is 819.2 x 614.4, so the logical rectangle is
        # 819x614; the planner must report what KWin will actually use.
        self.assertEqual(sizes['HDMI-A-1'], [819, 614])

    def test_command_describes_every_output_in_one_atomic_call(self):
        planned = kde.planned_topology(self.backend.layout(self.state), dict(mode='12', scale=1.25))
        command = kde.layout_command(planned)
        self.assertEqual(command[0], 'kscreen-doctor')
        self.assertIn('output.eDP-1.position.0,0', command)
        self.assertIn('output.eDP-1.mode.2', command)
        self.assertIn('output.HDMI-A-1.mode.12', command)

    def test_overlapping_plan_is_refused_before_it_reaches_the_compositor(self):
        planned = kde.planned_topology(self.backend.layout(self.state), dict(mode='12', scale=1.25))
        planned['logical'][1]['x'] = 0
        with self.assertRaisesRegex(kde.KScreenError, '重叠'):
            kde.layout_command(planned)

    def test_disconnected_plan_is_refused(self):
        planned = kde.planned_topology(self.backend.layout(self.state), dict(mode='12', scale=1.25))
        planned['logical'][1]['x'] = 9000
        with self.assertRaisesRegex(kde.KScreenError, '不相邻'):
            kde.layout_command(planned)

    def test_primary_must_stay_at_the_origin(self):
        planned = kde.planned_topology(self.backend.layout(self.state), dict(mode='12', scale=1.25))
        planned['logical'][0]['x'] = 100
        with self.assertRaisesRegex(kde.KScreenError, '原点'):
            kde.layout_command(planned)

    def test_configure_writes_once_and_never_writes_during_verification(self):
        calls = []

        def run(command, **kwargs):
            calls.append(command)

            class Report:
                returncode = 0
                stdout = stderr = ''
            return Report()

        target = dict(mode='12', scale=1.25)
        with mock.patch.object(kde.subprocess, 'run', run):
            self.backend.configure(self.state, target, True)
            self.assertEqual(calls, [])
            self.backend.configure(self.state, target, False)
        self.assertEqual(len(calls), 1)
        self.assertIn('output.HDMI-A-1.mode.12', calls[0])

    def test_a_rejected_scale_never_reaches_the_compositor(self):
        calls = []
        with mock.patch.object(kde.subprocess, 'run', lambda *a, **k: calls.append(a)):
            with self.assertRaisesRegex(kde.KScreenError, '缩放'):
                self.backend.configure(self.state, dict(mode='12', scale=1.33), False)
        self.assertEqual(calls, [])

    def test_configure_refuses_another_outputs_state(self):
        other = kde.KdeScreenDisplay.__new__(kde.KdeScreenDisplay)
        other.connector = 'eDP-1'
        with self.assertRaisesRegex(kde.KScreenError, '另一个输出'):
            other.configure(self.state, dict(mode='12', scale=1.25), False)


class BackendSelectionTests(unittest.TestCase):
    def test_plasma_gets_the_kscreen_backend_and_no_virtual_outputs(self):
        import importlib
        spec = importlib.util.spec_from_file_location('native_display_backend',
                                                     ROOT / 'scripts/native_display_backend.py')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        with mock.patch.object(module, 'plasma_wayland', return_value=True):
            self.assertIsInstance(module.virtual_displays(None, Path('/nonexistent')),
                                  module.NoVirtualDisplays)
            self.assertFalse(module.virtual_displays(None, Path('/nonexistent')).available)
        virtual = module.NoVirtualDisplays()
        # Every virtual *operation* must fail loudly: a silent no-op would
        # leave UU enumerating a screen that does not exist.
        for name in ('create', 'remove', 'ioctl', 'set_output', 'session_state'):
            with self.subTest(name=name), self.assertRaises(NotImplementedError):
                getattr(virtual, name)()
        # Cleanup calls this on every shutdown and the daemon expands the reply,
        # so it reports the empty set instead of raising.
        self.assertEqual(virtual.release_all(), dict(released=[], count=0))
        # The poll loop owns the idle hooks, so they must not raise: the
        # daemon calls them every 250 ms and a raise there kills the service.
        virtual.pump()
        self.assertIsNone(virtual.poll_lifetime())
        self.assertEqual(virtual.decorate(['monitor']), ['monitor'])
        self.assertIsNone(virtual.find('anything'))
        virtual.close()
        # ``inspect`` always calls status(), so absence is reported, not raised.
        self.assertFalse(virtual.status()['supported'])
        self.assertEqual(virtual.status()['screens'], [])

    def test_desktop_detection_needs_both_the_desktop_and_wayland(self):
        import importlib
        spec = importlib.util.spec_from_file_location('native_display_backend',
                                                     ROOT / 'scripts/native_display_backend.py')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        for environment, expected in ((dict(XDG_SESSION_TYPE='wayland', XDG_CURRENT_DESKTOP='KDE'), True),
                                      (dict(XDG_SESSION_TYPE='wayland', XDG_CURRENT_DESKTOP='GNOME'), False),
                                      (dict(XDG_SESSION_TYPE='x11', XDG_CURRENT_DESKTOP='KDE'), False),
                                      (dict(XDG_SESSION_TYPE='wayland', XDG_CURRENT_DESKTOP='KDE:GNOME'), True)):
            with self.subTest(environment=environment), mock.patch.dict(
                    'os.environ', environment, clear=True):
                self.assertEqual(module.plasma_wayland(), expected)


if __name__ == '__main__':
    unittest.main()


class RouterPendingTests(unittest.TestCase):
    """``inspect`` must report a pending transaction on any output, not just 0.

    UU asks the default output whether a protected window is open. While only
    that guardian's own flag was reported, an apply on the second output made
    the reply say "nothing pending", so the client skipped the confirmation
    and the change rolled back under it.
    """

    def setUp(self):
        import importlib
        self.module = importlib.import_module('native_display_guardian')

    @staticmethod
    def _guardian(pending):
        transaction = type('Transaction', (), {'pending': pending})()
        return type('Guardian', (), {'transaction': transaction})()

    def _router(self, pending_by_output):
        router = self.module.DisplayRouter.__new__(self.module.DisplayRouter)
        router.guardians = {index: self._guardian(pending)
                            for index, pending in pending_by_output.items()}
        asked = []

        def request(payload):
            asked.append(payload['op'])
            return dict(serial=1, width=1920, height=1080, refresh=60, scale=1.0, pending=False,
                        modes=[], monitors=[])

        for index, guardian in router.guardians.items():
            guardian.request = request
        router.guardian = lambda index: router.guardians[index]
        return router, asked

    def test_inspect_reports_pending_on_any_output(self):
        router, asked = self._router({0: None, 1: {'target': {}}})
        answer = router.request({'version': 1, 'op': 'inspect'})
        self.assertTrue(answer['pending'])
        self.assertEqual(answer['pending_outputs'], [1])
        # The per-guardian answer said False; the router must not trust it.
        self.assertFalse(router.guardians[0].request({'op': 'inspect'})['pending'])
        self.assertEqual(asked, ['inspect', 'inspect'])

    def test_inspect_reports_no_pending_when_every_output_is_confirmed(self):
        router, unused = self._router({0: None, 1: None})
        answer = router.request({'version': 1, 'op': 'inspect'})
        self.assertFalse(answer['pending'])
        self.assertEqual(answer['pending_outputs'], [])

    def test_a_second_output_is_refused_while_another_is_pending(self):
        router, unused = self._router({0: {'target': {}}, 1: None})
        with self.assertRaisesRegex(RuntimeError, 'Another output'):
            router.request({'version': 1, 'op': 'apply', 'output': 1})


class PointerScopeTests(unittest.TestCase):
    """The pointer scope string the launcher hands to the native input device."""

    def setUp(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location('uu_native_trial', ROOT / 'scripts/uu-native-trial.py')
        self.trial = importlib.util.module_from_spec(spec)
        # The module parses argv only under __main__, so loading is side-effect free.
        spec.loader.exec_module(self.trial)

    def scope(self, topology, measured, plasma=True):
        with mock.patch.object(self.trial, 'plasma_wayland', return_value=plasma), \
                mock.patch.object(self.trial, 'plasma_workspace_size', return_value=measured):
            return self.trial.pointer_scope(topology)

    def topology(self, connector='eDP-1', width=2560, height=1600):
        return dict(connectors=[connector], modes=[dict(width=width, height=height)])

    def measured(self, x=0, y=0, width=2560, height=1600, left=0, top=0,
                 workspace_width=3627, workspace_height=1600):
        return dict(output=dict(x=x, y=y, width=width, height=height),
                    workspace=dict(left=left, top=top, width=workspace_width,
                                   height=workspace_height))

    def test_origin_output_gets_a_confined_scope(self):
        self.assertEqual(self.scope(self.topology(), self.measured()), '2560x1600/3627x1600')

    def test_output_matching_its_workspace_still_reports_the_span(self):
        self.assertEqual(self.scope(self.topology(), self.measured(workspace_width=2560)),
                         '2560x1600/2560x1600')

    def test_non_origin_output_declines_instead_of_misplacing_the_pointer(self):
        # The device range maps proportionally from the workspace origin, so a
        # monitor to the right of another one cannot be expressed as a
        # sub-range: accepting it would offset every tap by the other screen's
        # width.
        self.assertIsNone(self.scope(self.topology('HDMI-A-1', 1920, 1080),
                                     self.measured(x=1707, width=1920, height=1080)))

    def test_mismatched_or_implausible_measurements_decline(self):
        for measured in (self.measured(width=1920),               # size disagrees with topology
                         self.measured(workspace_width=1280),     # workspace smaller than output
                         self.measured(left=100),                 # workspace does not start at origin
                         None):                                   # layout unreadable
            with self.subTest(measured=measured):
                self.assertIsNone(self.scope(self.topology(), measured))

    def test_topology_without_one_clear_output_declines(self):
        for topology in (None, {}, self.topology(width=0), self.topology(width='2560'),
                         dict(connectors=['eDP-1', 'HDMI-A-1'], modes=[dict(width=2560, height=1600)]),
                         dict(connectors=['eDP-1'], modes=[dict(width=2560, height=1600),
                                                           dict(width=1920, height=1080)])):
            with self.subTest(topology=topology):
                self.assertIsNone(self.scope(topology, self.measured()))

    def test_gnome_sessions_keep_the_mutter_path(self):
        self.assertIsNone(self.scope(self.topology(), self.measured(), plasma=False))
