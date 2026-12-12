"""System tray: setting persistence, StatusNotifierItem + DBusMenu, XEmbed fallback, and window lifecycle."""
import atexit
import ctypes
import os
import re
import shutil
import subprocess
import time
import unittest

from tests.support import app, app_gui

WATCHER_XML = """
<node>
  <interface name="org.kde.StatusNotifierWatcher">
    <method name="RegisterStatusNotifierItem">
      <arg name="service" type="s" direction="in"/>
    </method>
    <signal name="StatusNotifierHostRegistered"/>
    <signal name="StatusNotifierHostUnregistered"/>
    <property name="IsStatusNotifierHostRegistered" type="b" access="read"/>
  </interface>
</node>
"""


# Points of the logo on its 16-unit grid: inside (opaque) and outside (transparent: the triangular hole,
# the notch between the two exhausts, the corners)
LOGO_IN = ((8, 3.6), (4, 11.6), (12, 11.6), (8, 10.6), (6.5, 12.4), (9.5, 12.4))
LOGO_OUT = ((8, 7.6), (8, 13.6), (1.5, 2), (14.5, 2), (8, 1.2), (3, 14.5))


def _assert_logo(test, alpha, size, what):
    for points, inside in ((LOGO_IN, True), (LOGO_OUT, False)):
        for ux, uy in points:
            x, y = int(ux * size / 16.0), int(uy * size / 16.0)
            a = alpha(x, y)
            test.assertTrue(a >= 128 if inside else a < 128,
                            "%s: alpha %d at (%s, %s) of the 16-unit logo, %s expected"
                            % (what, a, ux, uy, "opaque" if inside else "transparent"))


def _pump(GLib, cond=None, timeout=2.0):
    ctx = GLib.MainContext.default()
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        while ctx.pending():
            ctx.iteration(False)
        if cond is not None and cond():
            return True
        time.sleep(0.01)
    return cond() if cond is not None else True


def _dbus_call(bus, Gio, GLib, dest, path, iface, method, params, reply_type=None):
    done = []

    def cb(conn, res):
        try:
            done.append((True, conn.call_finish(res)))
        except Exception as e:
            done.append((False, e))

    bus.call(dest, path, iface, method, params, reply_type, Gio.DBusCallFlags.NONE, 2000, None, cb)
    if not _pump(GLib, lambda: bool(done), timeout=2.5):
        raise TimeoutError("D-Bus call timed out: %s.%s" % (iface, method))
    ok, val = done[0]
    if not ok:
        raise val
    return val


_SHARED_XVFB = None


def _ensure_xvfb():
    """Start a single shared Xvfb for the test process (GTK 4 caches Gdk.Display.get_default() per process)."""
    global _SHARED_XVFB
    if _SHARED_XVFB is not None:
        return _SHARED_XVFB[0]
    for n in range(90, 200):
        display = ":%d" % n
        if os.path.exists("/tmp/.X%d-lock" % n):
            continue
        p = subprocess.Popen(["Xvfb", display, "-screen", "0", "640x480x24"],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(50):
            if os.path.exists("/tmp/.X%d-lock" % n) and os.path.exists("/tmp/.X11-unix/X%d" % n):
                break
            time.sleep(0.1)
        _SHARED_XVFB = (display, p)
        os.environ.setdefault("GSK_RENDERER", "cairo")
        os.environ.setdefault("GDK_DEBUG", "no-portals")
        atexit.register(lambda proc=p: (proc.terminate(), proc.wait(timeout=5)))
        return display
    raise unittest.SkipTest("no free display for Xvfb")


def _wcag_contrast(c1, c2):
    def lum(rgb):
        ch = []
        for v in rgb:
            s = v / 255.0
            ch.append(s / 12.92 if s <= 0.04045 else ((s + 0.055) / 1.055) ** 2.4)
        return 0.2126 * ch[0] + 0.7152 * ch[1] + 0.0722 * ch[2]
    l1, l2 = sorted((lum(c1), lum(c2)), reverse=True)
    return (l1 + 0.05) / (l2 + 0.05)


class TrayConfigAndPixmap(unittest.TestCase):
    def setUp(self):
        self.a = app()
        self.old_settings = self.a.SETTINGS
        self.a.SETTINGS = os.path.join(self.a.TEST_HOME, "tray-settings.json")

    def tearDown(self):
        if os.path.exists(self.a.SETTINGS):
            os.remove(self.a.SETTINGS)
        self.a.SETTINGS = self.old_settings

    def test_close_to_tray_default_and_persistence(self):
        self.assertTrue(self.a.close_to_tray_conf())
        self.a.save_settings({"close_to_tray": False})
        self.assertFalse(self.a.close_to_tray_conf())
        self.assertFalse(self.a.close_to_tray_conf(self.a.load_settings()))
        self.a.save_settings({"close_to_tray": True})
        self.assertTrue(self.a.close_to_tray_conf())

    def test_tray_icon_pixmap_argb32(self):
        w, h, data = self.a.tray_icon_pixmap(24)
        self.assertEqual((w, h), (24, 24))
        self.assertIsInstance(data, bytes)
        self.assertEqual(len(data), 24 * 24 * 4)
        opaque_rgb = set()
        for i in range(0, len(data), 4):
            a, r, g, b = data[i:i + 4]
            if a == 255:
                opaque_rgb.add((r, g, b))
        self.assertEqual(opaque_rgb, {(217, 75, 122)})
        for bg in ((30, 30, 30), (255, 255, 255), (239, 240, 241)):
            self.assertGreaterEqual(_wcag_contrast((217, 75, 122), bg), 3.0)

    def test_tray_svg_is_the_logo(self):
        """The SVG GTK and the tray hosts load is the delta-plane 'A' of the logo, drawn from LOGO."""
        try:
            import gi
            gi.require_version("GdkPixbuf", "2.0")
            from gi.repository import GdkPixbuf
        except (ImportError, ValueError) as e:
            self.skipTest("GdkPixbuf not available: %s" % e)
        for name in ("archangesdr.svg", "archangesdr-tray-symbolic.svg"):
            svg = os.path.join(self.a.APP_DIR, "icons", name)
            src = open(svg, encoding="utf-8").read()
            self.assertIn('fill-rule="evenodd"', src, name)
            for size in (16, 32, 64):
                pb = GdkPixbuf.Pixbuf.new_from_file_at_size(svg, size, size)
                stride, nch, px = pb.get_rowstride(), pb.get_n_channels(), pb.get_pixels()
                self.assertTrue(pb.get_has_alpha())
                _assert_logo(self, lambda x, y: px[y * stride + x * nch + 3], size, "%s %d" % (name, size))

    def test_tray_pixmap_is_the_logo(self):
        """The ARGB32 fallback (SNI hosts without the theme path, XEmbed) has the same silhouette."""
        for size in (16, 22, 24, 32):
            _, _, data = self.a.tray_icon_pixmap(size)
            _assert_logo(self, lambda x, y: data[(y * size + x) * 4], size, "pixmap %d" % size)

    def test_logo_matches_the_svgs(self):
        """LOGO (the program's outline for the pixmap) is the path of the shipped SVGs, never a copy that
        drifts: the 16-unit symbolic one as is, the 128-unit app icon at 8 times its scale."""
        def path(name):
            src = open(os.path.join(self.a.APP_DIR, "icons", name), encoding="utf-8").read()
            d = re.search(r' d="([^"]+)"', src).group(1)
            return [[tuple(float(v) for v in pt.split()) for pt in re.findall(r"[ML]\s*([-\d.]+ [-\d.]+)", ring)]
                    for ring in d.split("Z") if ring.strip()]
        want = [[tuple(float(v) for v in pt) for pt in ring] for ring in self.a.LOGO]
        self.assertEqual(path("archangesdr-tray-symbolic.svg"), want)
        self.assertEqual(path("archangesdr.svg"), [[(x * 8, y * 8) for x, y in ring] for ring in want])


class SystemTrayDBus(unittest.TestCase):
    """End-to-end StatusNotifierItem + DBusMenu tests over a private Gio.TestDBus session."""

    def setUp(self):
        try:
            from gi.repository import Gio, GLib
        except ImportError as e:
            self.skipTest("PyGObject Gio/GLib not available: %s" % e)
        self.Gio, self.GLib = Gio, GLib
        self.a = app()
        self.test_bus = Gio.TestDBus.new(Gio.TestDBusFlags.NONE)
        self.test_bus.up()
        self.addCleanup(self.test_bus.down)
        addr = self.test_bus.get_bus_address()
        self.bus = Gio.DBusConnection.new_for_address_sync(
            addr,
            Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION,
            None, None)
        self.addCleanup(self.bus.close_sync, None)

    def _start_mock_watcher(self, host_registered=True):
        Gio, GLib = self.Gio, self.GLib
        state = {"host": host_registered, "items": []}
        info = Gio.DBusNodeInfo.new_for_xml(WATCHER_XML).interfaces[0]

        def on_call(_conn, _sender, _path, _iface, method, params, inv):
            if method == "RegisterStatusNotifierItem":
                state["items"].append(params.unpack()[0])
            inv.return_value(None)

        def on_get(_conn, _sender, _path, _iface, prop):
            if prop == "IsStatusNotifierHostRegistered":
                return GLib.Variant("b", state["host"])
            return None

        reg = self.bus.register_object(self.a.SNI_WATCHER_PATH, info, on_call, on_get, None)
        self.addCleanup(self.bus.unregister_object, reg)
        owned = [False]
        own_id = Gio.bus_own_name_on_connection(
            self.bus, self.a.SNI_WATCHER, Gio.BusNameOwnerFlags.NONE,
            lambda *_: owned.__setitem__(0, True), None)
        self.addCleanup(Gio.bus_unown_name, own_id)
        self.assertTrue(_pump(GLib, lambda: owned[0]))
        return state

    def test_inactive_without_watcher(self):
        events = []
        tray = self.a.SystemTray(
            on_activate=lambda: events.append("activate"),
            on_toggle=lambda: events.append("toggle"),
            on_quit=lambda: events.append("quit"),
            bus=self.bus, enable_xembed=False)
        self.addCleanup(tray.close)
        self.assertTrue(tray.start())
        _pump(self.GLib, timeout=0.15)
        self.assertFalse(tray.active)

    def test_graceful_failure_without_session_bus(self):
        old = os.environ.get("DBUS_SESSION_BUS_ADDRESS")
        os.environ["DBUS_SESSION_BUS_ADDRESS"] = "unix:path=/nonexistent/archangesdr-test-dbus"
        try:
            tray = self.a.SystemTray(lambda: None, lambda: None, lambda: None, enable_xembed=False)
            self.addCleanup(tray.close)
            self.assertFalse(tray.start())
            self.assertFalse(tray.active)
        finally:
            if old is None:
                os.environ.pop("DBUS_SESSION_BUS_ADDRESS", None)
            else:
                os.environ["DBUS_SESSION_BUS_ADDRESS"] = old

    def test_sni_registration_activate_menu_and_host_lifecycle(self):
        Gio, GLib = self.Gio, self.GLib
        watcher = self._start_mock_watcher(host_registered=False)
        events = []
        tray = self.a.SystemTray(
            on_activate=lambda: events.append("activate"),
            on_toggle=lambda: events.append("toggle"),
            on_quit=lambda: events.append("quit"),
            on_unavailable=lambda: events.append("unavailable"),
            bus=self.bus, enable_xembed=False)
        self.addCleanup(tray.close)
        self.assertTrue(tray.start())
        # Watcher exists, item registers, but no host yet -> inactive
        self.assertTrue(_pump(GLib, lambda: len(watcher["items"]) == 1))
        self.assertEqual(watcher["items"], [self.a.SNI_PATH])
        self.assertFalse(tray.active)

        # Host registers -> active becomes True
        watcher["host"] = True
        self.bus.emit_signal(None, self.a.SNI_WATCHER_PATH, self.a.SNI_WATCHER,
                             "StatusNotifierHostRegistered", None)
        self.assertTrue(_pump(GLib, lambda: tray.active))

        # Inspect SNI properties and call Activate over D-Bus
        me = self.bus.get_unique_name()
        icon_name = _dbus_call(
            self.bus, Gio, GLib, me, self.a.SNI_PATH, "org.freedesktop.DBus.Properties", "Get",
            GLib.Variant("(ss)", (self.a.SNI_IFACE, "IconName")),
            GLib.VariantType.new("(v)")).unpack()[0]
        self.assertEqual(icon_name, "archangesdr-tray-symbolic")
        item_is_menu = _dbus_call(
            self.bus, Gio, GLib, me, self.a.SNI_PATH, "org.freedesktop.DBus.Properties", "Get",
            GLib.Variant("(ss)", (self.a.SNI_IFACE, "ItemIsMenu")),
            GLib.VariantType.new("(v)")).unpack()[0]
        self.assertFalse(item_is_menu)

        _dbus_call(
            self.bus, Gio, GLib, me, self.a.SNI_PATH, self.a.SNI_IFACE, "Activate",
            GLib.Variant("(ii)", (0, 0)))
        self.assertEqual(events, ["activate"])

        # Inspect DBusMenu GetLayout when visible, then after hiding
        rev1, layout1 = _dbus_call(
            self.bus, Gio, GLib, me, self.a.DBUSMENU_PATH, self.a.DBUSMENU_IFACE, "GetLayout",
            GLib.Variant("(iias)", (0, -1, []))).unpack()
        children1 = layout1[2]
        self.assertEqual(len(children1), 3)
        self.assertEqual(children1[0][1]["label"], self.a.T("L_SCN_TRAY_HIDE"))
        self.assertEqual(children1[1][1]["type"], "separator")
        self.assertEqual(children1[2][1]["label"], self.a.T("L_SCN_TRAY_QUIT"))

        tray.set_window_visible(False)
        rev2, layout2 = _dbus_call(
            self.bus, Gio, GLib, me, self.a.DBUSMENU_PATH, self.a.DBUSMENU_IFACE, "GetLayout",
            GLib.Variant("(iias)", (0, -1, []))).unpack()
        self.assertGreater(rev2, rev1)
        self.assertEqual(layout2[2][0][1]["label"], self.a.T("L_SCN_TRAY_SHOW"))

        # Click Show/Hide via Event and Quit via EventGroup
        _dbus_call(
            self.bus, Gio, GLib, me, self.a.DBUSMENU_PATH, self.a.DBUSMENU_IFACE, "Event",
            GLib.Variant("(isvu)", (tray.ITEM_TOGGLE, "clicked", GLib.Variant("s", ""), 0)))
        errs = _dbus_call(
            self.bus, Gio, GLib, me, self.a.DBUSMENU_PATH, self.a.DBUSMENU_IFACE, "EventGroup",
            GLib.Variant("(a(isvu))", ([(tray.ITEM_QUIT, "clicked", GLib.Variant("s", ""), 0)],))).unpack()[0]
        self.assertEqual(errs, [])
        self.assertTrue(_pump(GLib, lambda: "quit" in events))
        self.assertEqual(events, ["activate", "toggle", "quit"])

        # Host unregisters -> tray becomes inactive and triggers on_unavailable
        watcher["host"] = False
        self.bus.emit_signal(None, self.a.SNI_WATCHER_PATH, self.a.SNI_WATCHER,
                             "StatusNotifierHostUnregistered", None)
        self.assertTrue(_pump(GLib, lambda: not tray.active))
        self.assertIn("unavailable", events)

    def test_dbusmenu_event_quit_replies_before_callback(self):
        Gio, GLib = self.Gio, self.GLib
        self._start_mock_watcher(host_registered=True)
        quit_calls = []

        def on_quit():
            quit_calls.append("quit")
            tray.close()

        tray = self.a.SystemTray(
            on_activate=lambda: None,
            on_toggle=lambda: None,
            on_quit=on_quit,
            bus=self.bus, enable_xembed=False)
        self.addCleanup(tray.close)
        self.assertTrue(tray.start())
        self.assertTrue(_pump(GLib, lambda: tray.active))

        me = self.bus.get_unique_name()
        _dbus_call(
            self.bus, Gio, GLib, me, self.a.DBUSMENU_PATH, self.a.DBUSMENU_IFACE, "Event",
            GLib.Variant("(isvu)", (tray.ITEM_QUIT, "clicked", GLib.Variant("s", ""), 0)))
        self.assertTrue(_pump(GLib, lambda: len(quit_calls) == 1))
        # Pump briefly more to confirm the idle callback only fired once
        _pump(GLib, timeout=0.05)
        self.assertEqual(quit_calls, ["quit"])


class FakeTray:
    def __init__(self, active=True):
        self.active = active
        self.window_visible = True
        self.closed = False

    def set_window_visible(self, visible):
        self.window_visible = bool(visible)

    def close(self):
        self.closed = True
        self.active = False


class TrayWindowLifecycle(unittest.TestCase):
    """GUI close-request, restore, quit, and Settings toggle under Xvfb."""

    @classmethod
    def setUpClass(cls):
        if not shutil.which("Xvfb"):
            raise unittest.SkipTest("Xvfb not installed (a display is needed for GTK)")
        try:
            import gi
            gi.require_version("Gtk", "4.0")
        except (ImportError, ValueError) as e:
            raise unittest.SkipTest("GTK 4 not available: %s" % e)
        display = _ensure_xvfb()
        os.environ["DISPLAY"] = display
        cls.a = app_gui()
        cls.app = cls.a.gui()
        from gi.repository import Gtk
        cls.Gtk = Gtk

    @classmethod
    def tearDownClass(cls):
        pass

    def setUp(self):
        self.app.settings = self.a.load_settings()
        self.app._quitting = False
        self.app._hidden_to_tray = False
        self.app.tray = None
        self.app.win = self.Gtk.Window(title=self.a.app_title())
        self.app.win.set_visible(True)
        self.held = 0
        self.quit_called = False
        self.app.hold = lambda: setattr(self, "held", self.held + 1)
        self.app.release = lambda: setattr(self, "held", self.held - 1)
        self.app.quit = lambda: setattr(self, "quit_called", True)

    def tearDown(self):
        if self.app.win:
            self.app.win.destroy()
            self.app.win = None

    def test_close_hides_when_enabled_and_tray_active(self):
        self.app.tray = FakeTray(active=True)
        self.app.settings["close_to_tray"] = True
        self.assertTrue(self.app.on_close_request())
        self.assertFalse(self.app.win.get_visible())
        self.assertTrue(self.app._hidden_to_tray)
        self.assertEqual(self.held, 1)
        self.assertFalse(self.app.tray.window_visible)
        self.assertFalse(self.quit_called)

        # Restore from tray brings the window back
        self.app.restore_from_tray()
        self.assertTrue(self.app.win.get_visible())
        self.assertFalse(self.app._hidden_to_tray)
        self.assertEqual(self.held, 0)
        self.assertTrue(self.app.tray.window_visible)

    def test_close_exits_when_disabled_or_tray_unavailable(self):
        self.app.tray = FakeTray(active=True)
        self.app.settings["close_to_tray"] = False
        self.assertFalse(self.app.on_close_request())
        self.assertFalse(self.app._hidden_to_tray)

        self.app.settings["close_to_tray"] = True
        self.app.tray = FakeTray(active=False)
        self.assertFalse(self.app.on_close_request())
        self.assertFalse(self.app._hidden_to_tray)

    def test_tray_unavailable_restores_hidden_window(self):
        self.app.tray = FakeTray(active=True)
        self.app.hide_to_tray()
        self.assertFalse(self.app.win.get_visible())
        self.app.on_tray_unavailable()
        self.assertTrue(self.app.win.get_visible())
        self.assertFalse(self.app._hidden_to_tray)
        self.assertEqual(self.held, 0)

    def test_quit_from_tray_bypasses_interception_and_cleans_up(self):
        self.app.tray = FakeTray(active=True)
        self.app.hide_to_tray()
        self.assertEqual(self.held, 1)
        self.app.quit_app()
        self.assertTrue(self.app._quitting)
        self.assertTrue(self.app.tray.closed)
        self.assertEqual(self.held, 0)
        self.assertTrue(self.quit_called)
        self.assertFalse(self.app.on_close_request())

    def test_settings_page_close_to_tray_toggle_persists(self):
        page = self.app.build_settings()
        want_label = self.a.T("L_SCN_SET_TRAY_CLOSE")

        def walk(w):
            yield w
            c = w.get_first_child()
            while c is not None:
                yield from walk(c)
                c = c.get_next_sibling()

        checks = [w for w in walk(page) if isinstance(w, self.Gtk.CheckButton) and w.get_label() == want_label]
        self.assertEqual(len(checks), 1)
        cb = checks[0]
        self.assertTrue(cb.get_active())
        cb.set_active(False)
        self.assertFalse(self.a.close_to_tray_conf(self.a.load_settings()))
        cb.set_active(True)
        self.assertTrue(self.a.close_to_tray_conf(self.a.load_settings()))

    def test_settings_inactive_tray_hint_visibility(self):
        self.app.tray = FakeTray(active=False)
        page = self.app.build_settings()
        want_hint = self.a.T("L_SCN_SET_TRAY_NONE")

        def walk(w):
            yield w
            c = w.get_first_child()
            while c is not None:
                yield from walk(c)
                c = c.get_next_sibling()

        labels = [w for w in walk(page) if isinstance(w, self.Gtk.Label) and w.get_text() == want_hint]
        self.assertEqual(len(labels), 1)
        self.assertTrue(labels[0].get_visible())

        self.app.tray.active = True
        self.app.update_tray_hint()
        self.assertFalse(labels[0].get_visible())

        self.app.tray.active = False
        self.app.update_tray_hint()
        self.assertTrue(labels[0].get_visible())


class _MockXEmbedManager:
    """Minimal X11 _NET_SYSTEM_TRAY_S<screen> selection owner for XEmbed integration tests."""

    def __init__(self, a, display):
        self.a = a
        self.x11 = a._load_x11()
        self.x11.XSetSelectionOwner.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong]
        self.x11.XSetSelectionOwner.restype = ctypes.c_int
        self.x11.XCreateSimpleWindow.argtypes = [
            ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int, ctypes.c_int,
            ctypes.c_uint, ctypes.c_uint, ctypes.c_uint, ctypes.c_ulong, ctypes.c_ulong]
        self.x11.XCreateSimpleWindow.restype = ctypes.c_ulong
        self.dpy = self.x11.XOpenDisplay(display.encode("utf-8"))
        if not self.dpy:
            raise RuntimeError("XOpenDisplay(%r) failed" % display)
        self.screen = self.x11.XDefaultScreen(self.dpy)
        self.root = self.x11.XRootWindow(self.dpy, self.screen)
        self.tray_atom = self.x11.XInternAtom(self.dpy, ("_NET_SYSTEM_TRAY_S%d" % self.screen).encode("ascii"), 0)
        self.opcode_atom = self.x11.XInternAtom(self.dpy, b"_NET_SYSTEM_TRAY_OPCODE", 0)
        self.manager_atom = self.x11.XInternAtom(self.dpy, b"MANAGER", 0)
        self.win = self.x11.XCreateSimpleWindow(self.dpy, self.root, 0, 0, 32, 32, 0, 0, 0)
        self.x11.XSetSelectionOwner(self.dpy, self.tray_atom, self.win, 0)
        self.x11.XFlush(self.dpy)
        self.docked = []

    def announce_manager(self):
        ev = self.a._XEvent()
        ev.xclient.type = 33
        ev.xclient.window = self.root
        ev.xclient.message_type = self.manager_atom
        ev.xclient.format = 32
        ev.xclient.data.l[0] = 0
        ev.xclient.data.l[1] = self.tray_atom
        ev.xclient.data.l[2] = self.win
        self.x11.XSendEvent(self.dpy, self.root, 0, 1 << 17, ctypes.byref(ev))
        self.x11.XFlush(self.dpy)

    def pump(self):
        ev = self.a._XEvent()
        while self.dpy and self.x11.XPending(self.dpy) > 0:
            self.x11.XNextEvent(self.dpy, ctypes.byref(ev))
            if ev.type == 33 and ev.xclient.message_type == self.opcode_atom and ev.xclient.data.l[1] == 0:
                self.docked.append(int(ev.xclient.data.l[2]))

    def send_click(self, target_win, button, x_root=40, y_root=40):
        ev = self.a._XEvent()
        ev.xbutton.type = 4
        ev.xbutton.window = target_win
        ev.xbutton.root = self.root
        ev.xbutton.button = button
        ev.xbutton.x = 12
        ev.xbutton.y = 12
        ev.xbutton.x_root = x_root
        ev.xbutton.y_root = y_root
        ev.xbutton.same_screen = 1
        self.x11.XSendEvent(self.dpy, target_win, 0, 1 << 2, ctypes.byref(ev))
        self.x11.XFlush(self.dpy)

    def send_configure(self, target_win, width, height):
        ev = self.a._XEvent()
        ev.xconfigure.type = 22
        ev.xconfigure.event = target_win
        ev.xconfigure.window = target_win
        ev.xconfigure.width = width
        ev.xconfigure.height = height
        self.x11.XSendEvent(self.dpy, target_win, 0, 1 << 17, ctypes.byref(ev))
        self.x11.XFlush(self.dpy)

    def destroy_manager(self):
        if self.dpy and self.win:
            self.x11.XDestroyWindow(self.dpy, self.win)
            self.x11.XSync(self.dpy, 0)
            self.win = 0

    def close(self):
        self.destroy_manager()
        if self.dpy:
            self.x11.XCloseDisplay(self.dpy)
            self.dpy = None


class SystemTrayXEmbedAndFallback(unittest.TestCase):
    """Native X11 XEmbed tray docking, menu, manager disappearance, and SNI/XEmbed fallback selection."""

    @classmethod
    def setUpClass(cls):
        if not shutil.which("Xvfb"):
            raise unittest.SkipTest("Xvfb not installed")
        try:
            import gi
            gi.require_version("Gtk", "4.0")
        except (ImportError, ValueError) as e:
            raise unittest.SkipTest("GTK 4 / GLib not available: %s" % e)
        cls.display = _ensure_xvfb()
        os.environ["DISPLAY"] = cls.display
        os.environ.setdefault("GDK_DEBUG", "no-portals")
        from gi.repository import Gio, GLib, Gtk
        cls.Gio, cls.GLib, cls.Gtk = Gio, GLib, Gtk
        cls.a = app()
        if cls.a._load_x11() is None:
            raise unittest.SkipTest("libX11.so.6 not available")

    @classmethod
    def tearDownClass(cls):
        pass

    def _new_test_bus(self):
        test_bus = self.Gio.TestDBus.new(self.Gio.TestDBusFlags.NONE)
        test_bus.up()
        self.addCleanup(test_bus.down)
        bus = self.Gio.DBusConnection.new_for_address_sync(
            test_bus.get_bus_address(),
            self.Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | self.Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION,
            None, None)
        self.addCleanup(bus.close_sync, None)
        return bus

    def _start_mock_watcher(self, bus, host_registered=True):
        Gio, GLib = self.Gio, self.GLib
        state = {"host": host_registered, "items": []}
        info = Gio.DBusNodeInfo.new_for_xml(WATCHER_XML).interfaces[0]

        def on_call(_conn, _sender, _path, _iface, method, params, inv):
            if method == "RegisterStatusNotifierItem":
                state["items"].append(params.unpack()[0])
            inv.return_value(None)

        def on_get(_conn, _sender, _path, _iface, prop):
            if prop == "IsStatusNotifierHostRegistered":
                return GLib.Variant("b", state["host"])
            return None

        reg = bus.register_object(self.a.SNI_WATCHER_PATH, info, on_call, on_get, None)
        self.addCleanup(bus.unregister_object, reg)
        owned = [False]
        own_id = Gio.bus_own_name_on_connection(
            bus, self.a.SNI_WATCHER, Gio.BusNameOwnerFlags.NONE,
            lambda *_: owned.__setitem__(0, True), None)
        self.addCleanup(Gio.bus_unown_name, own_id)
        self.assertTrue(_pump(GLib, lambda: owned[0]))
        return state

    def test_xembed_dock_click_menu_and_manager_vanish(self):
        GLib, Gtk = self.GLib, self.Gtk
        mgr = _MockXEmbedManager(self.a, self.display)
        self.addCleanup(mgr.close)
        events = []
        tray = self.a.XEmbedTray(
            on_toggle=lambda: events.append("toggle"),
            on_quit=lambda: events.append("quit"),
            on_status_change=lambda: events.append("status:%s" % tray.active),
            display=self.display)
        self.addCleanup(tray.stop)
        self.assertTrue(tray.start())
        tray.set_enabled(True)
        self.assertTrue(tray.active)
        self.assertTrue(_pump(GLib, lambda: (mgr.pump(), bool(mgr.docked))[1]))
        client_win = mgr.docked[0]
        self.assertEqual(client_win, tray._win)

        # Left-click toggles window
        mgr.send_click(client_win, 1)
        self.assertTrue(_pump(GLib, lambda: "toggle" in events))

        # Right-click opens popup menu even when main window is hidden
        tray.set_window_visible(False)
        mgr.send_click(client_win, 3)
        self.assertTrue(_pump(GLib, lambda: tray._menu_win is not None))

        def walk(w):
            yield w
            c = w.get_first_child()
            while c is not None:
                yield from walk(c)
                c = c.get_next_sibling()

        buttons = [w for w in walk(tray._menu_win) if isinstance(w, Gtk.Button)]
        self.assertEqual([b.get_label() for b in buttons],
                         [self.a.T("L_SCN_TRAY_SHOW"), self.a.T("L_SCN_TRAY_QUIT")])
        buttons[0].emit("clicked")
        self.assertIsNone(tray._menu_win)
        self.assertEqual(events.count("toggle"), 2)

        # Open menu again and activate Quit (scheduled via GLib.idle_add)
        mgr.send_click(client_win, 3)
        self.assertTrue(_pump(GLib, lambda: tray._menu_win is not None))
        buttons = [w for w in walk(tray._menu_win) if isinstance(w, Gtk.Button)]
        buttons[1].emit("clicked")
        self.assertIsNone(tray._menu_win)
        self.assertTrue(_pump(GLib, lambda: "quit" in events))
        self.assertEqual(events.count("quit"), 1)

        # Manager disappears -> tray becomes inactive and triggers status change
        mgr.destroy_manager()
        self.assertTrue(_pump(GLib, lambda: not tray.active))
        tray.stop()
        self.assertIsNone(tray._dpy)

    def test_xembed_dynamic_manager_appearance(self):
        GLib = self.GLib
        tray = self.a.XEmbedTray(
            on_toggle=lambda: None, on_quit=lambda: None, display=self.display)
        self.addCleanup(tray.stop)
        self.assertTrue(tray.start())
        tray.set_enabled(True)
        self.assertFalse(tray.active)

        mgr = _MockXEmbedManager(self.a, self.display)
        self.addCleanup(mgr.close)
        mgr.announce_manager()
        self.assertTrue(_pump(GLib, lambda: tray.active))
        self.assertTrue(_pump(GLib, lambda: (mgr.pump(), bool(mgr.docked))[1]))

    def test_xembed_immediate_configure_notify_drained_after_xsync(self):
        GLib = self.GLib
        mgr = _MockXEmbedManager(self.a, self.display)
        self.addCleanup(mgr.close)
        tray = self.a.XEmbedTray(
            on_toggle=lambda: None, on_quit=lambda: None, display=self.display)
        self.addCleanup(tray.stop)
        self.assertTrue(tray.start())
        tray.set_enabled(True)
        self.assertTrue(tray.active)
        self.assertTrue(_pump(GLib, lambda: (mgr.pump(), bool(mgr.docked))[1]))
        client_win = mgr.docked[0]

        # Simulate i3bar sending ConfigureNotify resize while XSync pulls it into Xlib's userspace queue
        mgr.send_configure(client_win, 18, 18)
        time.sleep(0.05)
        tray._guarded(lambda: None)
        self.assertTrue(_pump(GLib, lambda: (tray._width, tray._height) == (18, 18)))

    def test_backend_selection_sni_vs_xembed_vs_none(self):
        GLib = self.GLib
        bus = self._new_test_bus()

        # Case 1: Neither SNI watcher nor XEmbed manager -> inactive
        tray1 = self.a.SystemTray(
            lambda: None, lambda: None, lambda: None,
            bus=bus, display=self.display, enable_xembed=True)
        self.addCleanup(tray1.stop)
        self.assertTrue(tray1.start())
        _pump(GLib, timeout=0.15)
        self.assertFalse(tray1.active)
        self.assertIsNone(tray1.backend)
        tray1.stop()

        # Case 2: No SNI watcher, XEmbed manager present -> falls back to XEmbed; manager vanish triggers on_unavailable
        mgr = _MockXEmbedManager(self.a, self.display)
        self.addCleanup(mgr.close)
        unavailable = []
        tray2 = self.a.SystemTray(
            lambda: None, lambda: None, lambda: None,
            on_unavailable=lambda: unavailable.append(True),
            bus=bus, display=self.display, enable_xembed=True)
        self.addCleanup(tray2.stop)
        self.assertTrue(tray2.start())
        self.assertTrue(_pump(GLib, lambda: tray2.active and tray2.backend == "xembed"))
        mgr.destroy_manager()
        self.assertTrue(_pump(GLib, lambda: not tray2.active))
        self.assertEqual(unavailable, [True])
        tray2.stop()

        # Case 3: Both SNI watcher+host and XEmbed manager present -> prefers SNI without duplicating XEmbed
        mgr2 = _MockXEmbedManager(self.a, self.display)
        self.addCleanup(mgr2.close)
        self._start_mock_watcher(bus, host_registered=True)
        tray3 = self.a.SystemTray(
            lambda: None, lambda: None, lambda: None,
            bus=bus, display=self.display, enable_xembed=True)
        self.addCleanup(tray3.stop)
        self.assertTrue(tray3.start())
        self.assertTrue(_pump(GLib, lambda: tray3.active and tray3.backend == "sni"))
        self.assertFalse(tray3._xembed.active)
        tray3.stop()


if __name__ == "__main__":
    unittest.main()
