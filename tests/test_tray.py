"""System tray: setting persistence, StatusNotifierItem + DBusMenu protocol, and window close/restore/quit."""
import os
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


def _xvfb():
    for n in range(90, 100):
        display = ":%d" % n
        if os.path.exists("/tmp/.X%d-lock" % n):
            continue
        p = subprocess.Popen(["Xvfb", display, "-screen", "0", "640x480x24"],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(50):
            if os.path.exists("/tmp/.X%d-lock" % n):
                return display, p
            time.sleep(0.1)
        return display, p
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

    def test_tray_svg_no_neck_slit(self):
        try:
            import gi
            gi.require_version("GdkPixbuf", "2.0")
            from gi.repository import GdkPixbuf
        except (ImportError, ValueError) as e:
            self.skipTest("GdkPixbuf not available: %s" % e)
        svg = os.path.join(self.a.APP_DIR, "icons", "archangesdr-tray-symbolic.svg")
        for size in (32, 64):
            pb = GdkPixbuf.Pixbuf.new_from_file_at_size(svg, size, size)
            self.assertTrue(pb.get_has_alpha())
            pixels = pb.get_pixels()
            stride = pb.get_rowstride()
            nch = pb.get_n_channels()
            cx = size // 2
            y_start = int(size * 8.0 / 16.0)
            y_end = int(size * 14.5 / 16.0)
            alphas = [pixels[y * stride + cx * nch + 3] for y in range(y_start, y_end + 1)]
            self.assertTrue(all(a > 0 for a in alphas),
                            "transparent slit in %dx%d centerline alphas=%r" % (size, size, alphas))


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
            bus=self.bus)
        self.addCleanup(tray.close)
        self.assertTrue(tray.start())
        _pump(self.GLib, timeout=0.15)
        self.assertFalse(tray.active)

    def test_graceful_failure_without_session_bus(self):
        old = os.environ.get("DBUS_SESSION_BUS_ADDRESS")
        os.environ["DBUS_SESSION_BUS_ADDRESS"] = "unix:path=/nonexistent/archangesdr-test-dbus"
        try:
            tray = self.a.SystemTray(lambda: None, lambda: None, lambda: None)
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
            bus=self.bus)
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
            bus=self.bus)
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
        display, cls._xvfb_proc = _xvfb()
        os.environ["DISPLAY"] = display
        cls.a = app_gui()
        cls.app = cls.a.gui()
        from gi.repository import Gtk
        cls.Gtk = Gtk

    @classmethod
    def tearDownClass(cls):
        if hasattr(cls, "_xvfb_proc") and cls._xvfb_proc:
            cls._xvfb_proc.terminate()
            cls._xvfb_proc.wait(timeout=5)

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


if __name__ == "__main__":
    unittest.main()
