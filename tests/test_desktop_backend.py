"""Read-only Plasma topology and service policy checks."""
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('desktop_backend', ROOT / 'scripts/desktop_backend.py')
backend = importlib.util.module_from_spec(spec)
spec.loader.exec_module(backend)


def fixture():
    return dict(outputs=[dict(name='eDP-1', connected=True, enabled=True, currentModeId='1',
                              modes=[dict(id='1', size=dict(width=1920, height=1080))],
                              size=dict(width=1920, height=1080), pos=dict(x=0, y=0),
                              scale=1.25, rotation=1, replicationSource=0)])


class WorkspaceSizeTests(unittest.TestCase):
    """The pointer scope needs the workspace span, not just the output size.

    The compositor maps an absolute device's whole range over the whole
    workspace, so a device that must not reach the second monitor has to be
    ranged over this output's share of the workspace rectangle.
    """

    def test_workspace_union_and_selected_output(self):
        outputs = [dict(name='eDP-1', enabled=True, rotation=1,
                        size=dict(width=2560, height=1600), pos=dict(x=0, y=0)),
                   dict(name='HDMI-A-1', enabled=True, rotation=1,
                        size=dict(width=1920, height=1080), pos=dict(x=1707, y=0))]
        measured = backend.plasma_workspace_size_from(outputs, 'eDP-1')
        # The union, not the sum of widths: eDP-1 occupies 0..2560 and the
        # 1920-wide HDMI starts at 1707, so the desktop spans 0..3627.
        self.assertEqual(measured['workspace'], dict(left=0, top=0, width=3627, height=1600))
        self.assertEqual(measured['output'], dict(x=0, y=0, width=2560, height=1600))
        self.assertEqual(backend.plasma_workspace_size_from(outputs, 'HDMI-A-1')['output'],
                         dict(x=1707, y=0, width=1920, height=1080))

    def test_disabled_outputs_do_not_widen_the_workspace(self):
        outputs = [dict(name='eDP-1', enabled=True, rotation=1,
                        size=dict(width=2560, height=1600), pos=dict(x=0, y=0)),
                   dict(name='HDMI-A-1', enabled=False, rotation=1,
                        size=dict(width=1920, height=1080), pos=dict(x=2560, y=0))]
        measured = backend.plasma_workspace_size_from(outputs, 'eDP-1')
        self.assertEqual(measured['workspace']['width'], 2560)

    def test_unknown_or_unreadable_layout_reports_nothing(self):
        outputs = [dict(name='eDP-1', enabled=True, rotation=1,
                        size=dict(width=2560, height=1600), pos=dict(x=0, y=0))]
        self.assertIsNone(backend.plasma_workspace_size_from(outputs, 'DP-9'))
        self.assertIsNone(backend.plasma_workspace_size_from([], 'eDP-1'))
        self.assertIsNone(backend.plasma_workspace_size_from(
            [dict(name='eDP-1', enabled=True, size=dict(width=2560, height=1600))], 'eDP-1'))


class PlasmaTests(unittest.TestCase):
    def test_topology_query_does_not_register_accessibility_clients(self):
        previous = os.environ.get('QT_LINUX_ACCESSIBILITY_ALWAYS_ON')
        with patch.dict(os.environ, {'QT_LINUX_ACCESSIBILITY_ALWAYS_ON': '1',
                                     'QT_ACCESSIBILITY': '1', 'NO_AT_BRIDGE': '0',
                                     'WAYLAND_DISPLAY': 'wayland-0'}), \
                patch.object(backend.subprocess, 'run', return_value=Mock(stdout=json.dumps(fixture()))) as run:
            self.assertEqual(backend.current_plasma_topology()['connectors'], ['eDP-1'])
        args, kwargs = run.call_args
        self.assertEqual(args[0], ['kscreen-doctor', '-j'])
        self.assertEqual(kwargs['env']['QT_LINUX_ACCESSIBILITY_ALWAYS_ON'], '0')
        self.assertEqual(kwargs['env']['QT_ACCESSIBILITY'], '0')
        self.assertEqual(kwargs['env']['NO_AT_BRIDGE'], '1')
        self.assertEqual(kwargs['env']['WAYLAND_DISPLAY'], 'wayland-0')
        self.assertEqual(os.environ.get('QT_LINUX_ACCESSIBILITY_ALWAYS_ON'), previous)

    def test_user_wine_is_used_only_when_system_wine_is_absent(self):
        with tempfile.TemporaryDirectory() as directory:
            system, local = Path(directory) / 'system', Path(directory) / 'local'
            system.mkdir()
            local.mkdir()
            # The packaged path is host state: on a machine that has uuway-git
            # installed it exists, which would otherwise short-circuit the call.
            with patch.object(backend, '_packaged_wine_directory', return_value=Path(directory) / 'packaged'):
                self.assertEqual(backend.wine_bin_directory(system, local), system)
                (local / 'wine').touch()
                self.assertEqual(backend.wine_bin_directory(system, local), local)
                (system / 'wine').touch()
                self.assertEqual(backend.wine_bin_directory(system, local), system)

    def test_session_detection(self):
        self.assertTrue(backend.plasma_wayland(dict(XDG_SESSION_TYPE='wayland', XDG_CURRENT_DESKTOP='KDE')))
        self.assertFalse(backend.plasma_wayland(dict(XDG_SESSION_TYPE='x11', XDG_CURRENT_DESKTOP='KDE')))
        self.assertFalse(backend.plasma_wayland(dict(XDG_SESSION_TYPE='wayland', XDG_CURRENT_DESKTOP='GNOME')))

    def test_single_output_returns_stable_generation_and_pixel_dimensions(self):
        data = fixture()
        first = backend.plasma_topology(data)
        self.assertEqual(first, backend.plasma_topology(data))
        self.assertEqual(first['connectors'], ['eDP-1'])
        self.assertEqual(first['modes'], [dict(width=1920, height=1080)])
        self.assertEqual(first['layout'][0]['scale'], 1.25)
        data['outputs'][0]['currentModeId'] = '2'
        data['outputs'][0]['modes'].append(dict(id='2', size=dict(width=1920, height=1080)))
        self.assertNotEqual(first['generation'], backend.plasma_topology(data)['generation'])

    def test_a_second_output_becomes_a_choice_not_a_failure(self):
        data = fixture()
        primary = dict(data['outputs'][0])
        primary.update(name='HDMI-A-1', priority=0, pos={'x': 1707, 'y': 0})
        data['outputs'].append(primary)
        # A second monitor next to the origin one must not stop the bridge; the
        # origin/primary output is selected and reported as a single output.
        chosen = backend.plasma_topology(data)
        self.assertEqual(chosen['connectors'], ['eDP-1'])
        self.assertEqual(len(chosen['layout']), 1)
        self.assertEqual(chosen['layout'][0]['outputs'], 1)
        self.assertEqual(chosen['layout'][0]['x'], 0)
        self.assertEqual(chosen['layout'][0]['y'], 0)

        other = fixture()
        moved = dict(other['outputs'][0])
        moved.update(name='HDMI-A-1', pos={'x': 0, 'y': 0}, priority=1)
        other['outputs'][0].update(priority=0)
        other['outputs'].append(moved)
        self.assertEqual(backend.plasma_topology(other)['connectors'], ['HDMI-A-1'])

    def test_layouts_without_a_usable_origin_output_are_rejected(self):
        def off_origin(data):
            data['outputs'][0]['pos'].update(x=100)

        def rotated_second(data):
            data['outputs'][0].update(rotation=2)

        for change in (off_origin, rotated_second):
            data = fixture()
            change(data)
            with self.subTest(change=change), self.assertRaises(RuntimeError):
                backend.plasma_topology(data)

    def test_unsafe_layouts_are_rejected(self):
        changes = [lambda d: d['outputs'][0].update(rotation=2),
                   lambda d: d['outputs'][0]['pos'].update(x=1),
                   lambda d: d['outputs'][0].update(size=dict(width=1919, height=1080)),
                   lambda d: d['outputs'][0].update(scale=float('nan')),
                   lambda d: d['outputs'][0].update(connected=False),
                   lambda d: d['outputs'][0].update(replicationSource=1)]
        for change in changes:
            data = fixture()
            change(data)
            with self.subTest(change=change), self.assertRaises(RuntimeError):
                backend.plasma_topology(data)

    def test_runtime_uses_kscreen_only_on_plasma(self):
        spec = importlib.util.spec_from_file_location('kde_trial', ROOT / 'scripts/uu-native-trial.py')
        trial = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(trial)
        with patch.object(trial, 'plasma_wayland', return_value=True), \
                patch.object(trial, 'current_plasma_topology', return_value=backend.plasma_topology(fixture())) as query:
            self.assertEqual(trial.native_topology()['connectors'], ['eDP-1'])
            query.assert_called_once_with()
