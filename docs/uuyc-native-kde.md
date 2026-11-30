# Native UU Linux Client on KDE Wayland

A self-contained source snapshot with build/install/uninstall scripts and tests
is retained in [native-linux-kde-fix](../native-linux-kde-fix/README.md). That
directory can be copied or archived independently for another Manjaro KDE host.

This optional adapter is for NetEase's native **Linux** client (`uuyc-bin`),
independent of the Wine-based UUWay runtime. It implements the subset of
Mutter's private display, ScreenCast and RemoteDesktop D-Bus interfaces used
by native client **4.48.7.27441**, forwarding screen and input access to
KDE's public desktop Portal. It must run as the logged-in Plasma user.

## Current Validation

On November 30, 2026, on Manjaro with Plasma/KWin 6.8.2 and PipeWire 1.6.11:

- The client reports logged in, its service running and its network connected.
- The KDE Portal granted a physical screen, keyboard and pointer.
- A local consumer received 30 frames from the granted PipeWire node; the
  downscaled image had a pixel range of 255. No image or recording was saved.
- A second check received 60 frames in 0.706 seconds and KDE accepted a
  zero-displacement pointer call. This checks the Portal method without moving
  the pointer; keyboard delivery into an application remains unverified.
- D-Bus contract tests cover screen enumeration, linked remote/capture sessions,
  stream parameters, node announcements, input translation and cleanup.
- The incoming connection failed with `screen_count=0`, `no screens` and
  `native capture target is unavailable`. The native streamer's private
  D-Bus connection authenticated as root and was rejected by the user bus.
  A probe invoking the installed streamer's monitor query returned zero
  monitors as root and one as the desktop user. With the bus identity adapter,
  the same root probe returned the physical monitor at 165 Hz.
- Twenty consecutive bus connections authenticated as the desktop user while
  the caller returned to root after every call and a concurrent observer
  thread retained its original credentials. The ordinary user path also passed.
- The native backend additionally checks that the display D-Bus owner and
  Wayland socket peer have the same PID and UID. The adapter now owns a private
  Wayland endpoint forwarding protocol bytes and file descriptors to KWin.
  Only the official backend uses this endpoint; other applications retain
  their normal Wayland connection. Its D-Bus and Wayland identities therefore
  match without replacing the native client's peer checks.
- After installing both corrections, the running official backend's own
  display-list query returned success and one screen (a 200-byte native screen
  entry). `wayland-info` also queried the real compositor through the endpoint.
  Automated tests cover bidirectional protocol bytes, file descriptor transfer,
  close-on-exec, endpoint identity and cleanup.

At 10:18 local time on November 30, the controller reconnected after both
corrections. The adapter observed native remote/capture session creation and
PipeWire node announcement; the official backend received cursor buffers and
accepted absolute pointer calls. The user confirmed that the connection now
entered the desktop. Extended video stability, keyboard and
reconnection after the next desktop login still require practical testing.
This adapter is experimental and is not an upstream-supported KDE backend.

## Install

Install the official Linux client first. On Manjaro/Arch, use its AUR package
`uuyc-bin`; the vendor's Ubuntu installer uses apt/dpkg and is not suitable.
The adapter requires `python-gobject`, `kscreen`, `xdg-desktop-portal`,
`xdg-desktop-portal-kde` and PipeWire in a working Plasma Wayland session.
Building the system bus adapter also requires a C compiler, `pkgconf` and the
`dbus` development headers supplied by the Manjaro/Arch package.

From the checkout, as the desktop user:

```sh
sh scripts/install-uuyc-kde-bridge.sh
```

In KDE's authorization dialog, allow screen, keyboard and pointer access and
select the physical monitor(s) to share. Only selected monitors can supply
frames. The grant is private to the native client's `uuyc` desktop identity;
its restore state is stored in `~/.local/state/uuyc-kde/portal.json` and must
not be copied to other users or computers.

The installer uses sudo for the system component and automatically restarts
the official backend and GUI. Reconnect from the controller to test video
and input. To inspect the adapter:

```sh
journalctl --user -u uuyc-kde-bridge.service -n 40 --no-pager
```

The installer enables `uuyc-kde-bridge.service` for future graphical sessions
and makes `uuyc-gui.service` wait for the adapter. This does not provide access
to SDDM, the login screen or a desktop without a logged-in user. No GNOME Shell
extension is required. The adapter does not provide virtual monitors or
change physical screen modes.

The system component is installed at `/usr/local/lib/uuyc-kde/bus.so`, with
`/etc/systemd/system/uuyc.service.d/80-kde-bus.conf`. It adjusts only the native
streamer's connection to the exact Wayland desktop bus selected by its
environment, after checking the socket owner. Root credentials are restored
after connecting/authenticating; other threads are unaffected. It neither
changes user-bus policy nor grants access without the KDE Portal permission.
The native streamer's private API may change in future client releases.
The private socket is `uuyc-kde-wayland` under the desktop runtime directory.
The backend receives this socket name when the supervisor launches it; the
adapter must already be running when the backend is restarted.

## Diagnostics and Removal

Wheel-source and discrete scroll increments are reversed in the UU-to-KDE
translation following the user's report of inverted remote wheel scrolling.
Finger/continuous sources retain their original direction. Both axes and
positive/negative/zero deltas have regression coverage; controller-side
direction after this correction still needs user confirmation.

### Clipboard

The official Linux client reads the X11 clipboard. KDE may withhold native
Wayland copies from a background X11 application. The installer enables
`uuyc-kde-clipboard.service`, using the existing clipboard helper's
`--native-x11` mode to make native copies available on the client's X display.
The helper filters its own imported offers to avoid synchronization loops;
X11 copies continue to reach the client directly. It requires `libx11`,
`libxfixes`, `wayland` and `wayland-scanner` when building. It does not restart
the official client or change its remote clipboard synchronization settings.
Same-display tests cover UTF-8 Chinese, multiple lines, echo suppression and
subsequent copies. On November 30, 2026, after enabling the helper, the user
confirmed that text copied on the controlled KDE desktop could be pasted on
the remote controller. Remote image and file clipboard transfers remain
unverified.

```sh
journalctl --user -u uuyc-kde-clipboard.service -n 20 --no-pager
```

The clipboard helper runs throughout the graphical session and handles text,
PNG and file-list formats already supported by UUWay. Its log contains format
sizes and digests, never clipboard payloads. This does not establish official
client support for remote images or file transfers.

`bridge_ready` means the compatibility names are registered; `portal_ready`
means KDE granted screen/input access. `native_display_query` shows a display
query, `remote_session_created` and `capture_session_created` show client
session requests, and `pipewire_stream_announced` shows the source node was
returned. None of these alone proves that a controller received video.
An unselected monitor produces an error rather than another monitor's image.
Portal revocation closes active compatibility sessions.

The adapter keeps the authorized Portal session available while its service
runs; stop the service or revoke sharing through KDE to end that permission
lifetime. Its input/session methods accept the installed UU executables and
root processes; other local applications can only read display information.
Its Mutter names must not coexist with a real Mutter desktop service.

To remove the adapter and the native GUI's dependency:

```sh
systemctl --user disable --now uuyc-kde-bridge.service
systemctl --user disable --now uuyc-kde-clipboard.service
rm ~/.config/systemd/user/uuyc-kde-clipboard.service
rm ~/.config/systemd/user/uuyc-gui.service.d/kde-bridge.conf
rm ~/.config/systemd/user/uuyc-kde-bridge.service
systemctl --user daemon-reload
sudo rm /etc/systemd/system/uuyc.service.d/80-kde-bus.conf
sudo systemctl daemon-reload
sudo systemctl restart uuyc.service
```

The optional files under `~/.local/lib/uuway/uuyc-kde` and private state under
`~/.local/state/uuyc-kde` can then be removed. Neither official client account
data nor the existing Wine-based UUWay runtime is changed by this removal.
