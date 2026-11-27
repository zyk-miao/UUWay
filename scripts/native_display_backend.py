"""Pick the compositor-specific display backend once, for every entry point.

The native display bridge talks to a private ``display.sock``; what sits behind
that socket is the only part that differs between desktops.  Mutter exposes a
D-Bus transaction API and can create virtual outputs; KScreen exposes neither a
serial nor a virtual output, so Plasma gets the KScreen backend and no virtual
displays.

Keeping the choice in one place means the daemon, the CLI and the recovery path
cannot disagree about which compositor they are driving.
"""
import os
import subprocess

from native_desktop import backend_name

KDE_DESKTOP = {'KDE', 'plasma', 'plasmawayland', 'KDE Plasma'}


def desktop():
    return (os.environ.get('XDG_CURRENT_DESKTOP') or '').strip()


def plasma_wayland():
    """True when this session is KDE Plasma on Wayland.

    ``XDG_SESSION_TYPE`` is part of the test because KDE can run an X11 session
    whose ``XDG_CURRENT_DESKTOP`` is identical; KScreen drives the Wayland
    output layout and KWin's X11 session has its own path.
    """
    if os.environ.get('XDG_SESSION_TYPE', '').lower() != 'wayland':
        return False
    return desktop() in KDE_DESKTOP or 'KDE' in desktop().upper()


def kscreen_available(environment=None):
    try:
        result = subprocess.run(['kscreen-doctor', '--version'], capture_output=True,
                                timeout=5, env=environment)
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0 or b'kscreen' in (result.stdout + result.stderr).lower()


def hyprland():
    """True when the session runs Hyprland, which upstream supports single-screen."""
    return backend_name() == 'hyprland'


def origin_display(environment=None):
    """A backend on the desktop-origin output, for virtual-display bookkeeping."""
    if hyprland():
        from native_desktop import HyprlandDisplay
        return HyprlandDisplay()
    if plasma_wayland():
        from kde_screen_display import KdeScreenDisplay, query_layout, order_layout
        from kde_screen_display import decode_outputs
        active = order_layout(decode_outputs(query_layout(environment))[0])
        return KdeScreenDisplay(active[0]['connector'], environment)
    from native_display_config import MutterDisplay
    return MutterDisplay()


def selected_display(connector, virtual=None, environment=None):
    """A backend pinned to one output, optionally virtual-aware (Mutter only)."""
    if hyprland():
        from native_desktop import HyprlandDisplay
        return HyprlandDisplay(connector)
    if plasma_wayland():
        from kde_screen_display import KdeScreenDisplay
        return KdeScreenDisplay(connector, environment)
    if virtual is not None:
        from native_virtual_display import VirtualSelectedDisplay
        return VirtualSelectedDisplay(connector, virtual)
    from native_display_topology import SelectedMutterDisplay
    return SelectedMutterDisplay(connector)


class NoVirtualDisplays:
    """Stand-in for a compositor without virtual outputs.

    Plasma advertises a portal ScreenCast virtual source, but that only gives a
    stream: it does not extend the desktop, so it cannot stand in for Mutter's
    RecordVirtual.  Every *operation* therefore fails loudly instead of
    returning a plausible-looking success that would leave UU enumerating a
    screen that does not exist.  The idle-lifecycle hooks stay no-ops, though:
    the daemon calls them on every poll, and raising there would kill a service
    whose only sin is running on Plasma.
    """

    available = False
    recovery_path = None
    screens = {}
    owner_fd = owner_pid = parent_fd = None

    def __init__(self, *unused, **ignored):
        pass

    # Idle-lifecycle hooks: the poll loop owns these, no virtual output exists.
    def pump(self):
        pass

    def poll_lifetime(self, *unused, **ignored):
        return None

    def decorate(self, monitors):
        return monitors

    def find(self, connector):
        return None

    def close(self):
        pass

    def status(self):
        """Report absence rather than raising: ``inspect`` always calls this."""
        return dict(supported=False, screens=[], available=False, exclusive=False)

    def _refuse(self, *unused, **ignored):
        raise NotImplementedError('KDE 后端不支持虚拟显示器')

    # Releasing is what cleanup runs on every shutdown; with no virtual
    # displays there is nothing to release, and raising here would record a
    # cleanup failure that blocks the next start.
    def release_all(self):
        # Cleanup runs this on every shutdown and the daemon expands the reply,
        # so report the empty set rather than raising or returning None.
        return dict(released=[], count=0)

    create = remove = session_state = _refuse
    set_output = ioctl = bind_screen_owner = _refuse


def virtual_displays(backend, capture_binary, enabled=True):
    """Virtual outputs when the compositor has them, otherwise a loud refusal."""
    if not enabled or plasma_wayland():
        return NoVirtualDisplays()
    if hyprland():
        from native_desktop import HyprlandVirtualDisplays
        return HyprlandVirtualDisplays(backend)
    from native_virtual_display import VirtualDisplays
    return VirtualDisplays(backend, capture_binary, enabled=enabled)


def recover_layout(config):
    """Undo an exclusive virtual layout left behind by a killed daemon."""
    if hyprland() or plasma_wayland():
        # Plasma never runs an exclusive virtual layout, so there is nothing to
        # restore.  Refuse if a record exists anyway: it would mean a Mutter
        # session's file survived into a KDE one, and guessing would rewrite
        # the user's desktop from a foreign baseline.
        from pathlib import Path
        record = Path(config['state_parent']) / 'virtual-layout-recovery.json'
        if record.exists():
            raise RuntimeError('KDE 会话中发现 Mutter 的虚拟屏恢复记录，已拒绝改写桌面')
        return
    from native_virtual_display import recover_layout as restore
    return restore(config)
