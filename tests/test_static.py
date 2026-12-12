"""What AGENT.md asks to check by hand: Python 3.8 syntax, the language files, the default ranges."""
import ast
import glob
import json
import os
import re
import shutil
import subprocess
import time
import unittest

from tests.support import ROOT, app, app_gui

LANGS = ("en", "fr", "de", "es")


def lang_keys(lang):
    text = open(os.path.join(ROOT, "lang", lang + ".sh"), encoding="utf-8").read()
    return set(re.findall(r"^(L_[A-Za-z0-9_]+)=", text, re.M))


class Syntax(unittest.TestCase):
    def test_python38(self):
        for path in ["archangesdr"] + glob.glob(os.path.join(ROOT, "tools", "*.py")):
            src = open(os.path.join(ROOT, path), encoding="utf-8").read()
            ast.parse(src, filename=path, feature_version=(3, 8))

    @unittest.skipUnless(shutil.which("bash"), "bash not installed")
    def test_bash(self):
        for path in glob.glob(os.path.join(ROOT, "lang", "*.sh")) + [os.path.join(ROOT, "install.sh")]:
            r = subprocess.run(["bash", "-n", path], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, "%s: %s" % (path, r.stderr))


class Strings(unittest.TestCase):
    def test_every_key_in_every_language(self):
        src = open(os.path.join(ROOT, "archangesdr"), encoding="utf-8").read()
        used = set(re.findall(r"""\bT\(\s*["'](L_[A-Za-z0-9_]+)["']""", src))
        for key in re.findall(r"""\bP\(\s*["'](L_[A-Za-z0-9_]+)["']""", src):
            used |= {key + "_1", key + "_N"}
        self.assertTrue(used)
        # T("L_SCN_MODEL_" + name): a prefix completed at run time, some keys must carry it
        prefixes = {k for k in used if k.endswith("_")}
        for lang in LANGS:
            keys = lang_keys(lang)
            missing = sorted(used - prefixes - keys)
            self.assertEqual(missing, [], "missing in lang/%s.sh" % lang)
            for prefix in prefixes:
                self.assertTrue(any(k.startswith(prefix) for k in keys), "no %s* in lang/%s.sh" % (prefix, lang))

    def test_languages_have_the_same_keys(self):
        en = lang_keys("en")
        for lang in LANGS[1:]:
            self.assertEqual(sorted(en - lang_keys(lang)), [], "in en.sh, not in %s.sh" % lang)
            self.assertEqual(sorted(lang_keys(lang) - en), [], "in %s.sh, not in en.sh" % lang)

    def test_format_arguments_match(self):
        """A translation takes the same %-arguments as the English string (T() would raise otherwise)."""
        a = app()
        spec = re.compile(r"%(?:\([^)]*\))?[-+ #0]*\d*(?:\.\d+)?[sdifgxXc%]")
        en = a.load_lang("en")
        for lang in LANGS[1:]:
            strings = a.load_lang(lang)
            for key, value in strings.items():
                if key in en:
                    want = [s for s in spec.findall(en[key]) if s != "%%"]
                    got = [s for s in spec.findall(value) if s != "%%"]
                    self.assertEqual(len(got), len(want), "%s in %s.sh: %r vs %r" % (key, lang, value, en[key]))


class Icons(unittest.TestCase):
    def test_shipped_icons(self):
        """Every icon of the app's own (archangesdr-*) is in icons/, symbolic, and installed."""
        src = open(os.path.join(ROOT, "archangesdr"), encoding="utf-8").read()
        used = set(re.findall(r"archangesdr-[a-z]+-symbolic", src))
        self.assertTrue(used)
        for name in used:
            path = os.path.join(ROOT, "icons", name + ".svg")
            self.assertTrue(os.path.isfile(path), name)
            self.assertIn("<svg", open(path, encoding="utf-8").read())
        self.assertIn("icons", open(os.path.join(ROOT, "install.sh"), encoding="utf-8").read().split("cp -r")[1]
                      .splitlines()[0])


class Version(unittest.TestCase):
    """The version and the build hash are shown once (the window title, the bottom of the settings page),
    from a single source: the build's version manifest (version/ next to the program, written by
    install.sh), else the git checkout the program runs from (tests/test_install.py, end to end)."""

    def test_version_string_format(self):
        """'v<version> (build <hash>)': the version number, the 6-character short hash of the build."""
        a = app()
        m = re.fullmatch(r"v(\S+) \(build ([0-9a-f]{1,6}|unknown)\)", a.version_string())
        self.assertIsNotNone(m, "version_string(): %r" % a.version_string())
        self.assertTrue(m.group(1), "empty version number")

    def test_build_hash_from_the_manifest(self):
        """With the manifest the install writes (line 1: the version, line 2: the commit), the string is
        exactly 'v<version> (build <6 characters>)'."""
        a = app()
        want = "v1.2.3 (build a1b2c3)"
        a.VERSION_FILE = os.path.join(a.TEST_HOME, "version")
        try:
            with open(a.VERSION_FILE, "w", encoding="utf-8") as f:
                f.write("1.2.3\na1b2c3d4e5\n")
            self.assertEqual(a.version_string(), want)
            self.assertEqual(a.app_title(), "%s - %s" % (a.T("L_SCN_TITLE"), want))
        finally:
            os.remove(a.VERSION_FILE)

    def test_manifest_tag_and_missing_values(self):
        """install.sh writes the tag as is ('v1.2.3') and 'unknown' for what it could not tell: the string
        drops the tag's 'v' and never shows an empty field."""
        a = app()
        a.VERSION_FILE = os.path.join(a.TEST_HOME, "version")
        try:
            for text, want in (("v1.2.3\na1b2c3d4e5f6\n", "v1.2.3 (build a1b2c3)"),
                               ("unknown\na1b2c3d4e5f6\n", "vunknown (build a1b2c3)"),
                               ("\n\n", "vunknown (build unknown)")):
                with open(a.VERSION_FILE, "w", encoding="utf-8") as f:
                    f.write(text)
                self.assertEqual(a.version_string(), want, repr(text))
        finally:
            os.remove(a.VERSION_FILE)

    def test_one_source_no_copy(self):
        """One format in the code ('(build %s)' once, in version_string); the language files hold no
        version format; the title and the settings page both read the same functions."""
        src = open(os.path.join(ROOT, "archangesdr"), encoding="utf-8").read()
        self.assertEqual(src.count("(build %s)"), 1, "'(build %s)' must exist exactly once")
        self.assertIn("title=app_title()", src)
        for lang in ("en", "fr", "de", "es"):
            text = open(os.path.join(ROOT, "lang", lang + ".sh"), encoding="utf-8").read()
            self.assertNotIn("(build", text, "lang/%s.sh copies the version format" % lang)


class VersionSettingsPage(unittest.TestCase):
    """The settings page shows the build at its very bottom, the very same string as the window title."""

    def _gui(self):
        """(module, App instance) of the program's gui() on a display of its own."""
        try:
            import gi
            gi.require_version("Gtk", "4.0")
        except (ImportError, ValueError) as e:
            self.skipTest("GTK 4 not available: %s" % e)
        display, xvfb = self._xvfb()          # gui() asks GTK for the default display: none, it hangs
        self.addCleanup(xvfb.terminate)
        os.environ["DISPLAY"] = display
        a = app_gui()
        return a, a.gui()                     # the App instance: app_gui() made gui() return it, not run it

    @unittest.skipUnless(shutil.which("Xvfb"), "Xvfb not installed (a display is needed for GTK)")
    def test_window_icon_is_the_logo(self):
        """Every window of the app takes the logo (icons/archangesdr.svg, found through the app's icon
        path): the window managers that show an icon (i3, alt-tab, the XEmbed tray's popup) show it."""
        a, app = self._gui()
        from gi.repository import Gdk, Gtk
        self.assertEqual(Gtk.Window.get_default_icon_name(), "archangesdr")
        theme = Gtk.IconTheme.get_for_display(Gdk.Display.get_default())
        self.assertTrue(theme.has_icon("archangesdr"), "archangesdr not found in %r" % theme.get_search_path())

    @unittest.skipUnless(shutil.which("Xvfb"), "Xvfb not installed (a display is needed for GTK)")
    def test_settings_page_bottom_is_the_version(self):
        a, app = self._gui()
        page = app.build_settings()           # the page in its scrolled window
        viewport = page.get_child()           # the page itself, wrapped in a viewport to scroll
        last = viewport.get_child().get_last_child()
        self.assertIsNotNone(last)
        self.assertEqual(last.get_label(), a.app_title())

    @staticmethod
    def _xvfb():
        """A display of its own (Xvfb): the tests never touch the user's desktop."""
        for n in range(90, 100):
            display = ":%d" % n
            if os.path.exists("/tmp/.X%d-lock" % n):
                continue
            p = subprocess.Popen(["Xvfb", display, "-screen", "0", "640x480x24"],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            for _ in range(50):               # up to 5 s for the display to come up
                if os.path.exists("/tmp/.X%d-lock" % n):
                    return display, p
                time.sleep(0.1)
            return display, p
        raise unittest.SkipTest("no free display for Xvfb")


class Ranges(unittest.TestCase):
    def test_default_ranges(self):
        a = app()
        files = glob.glob(os.path.join(ROOT, "ranges", "*", "*.json"))
        self.assertTrue(files)
        for path in files:
            data = json.load(open(path, encoding="utf-8"))
            self.assertIsInstance(data, list, path)
            for d in data:
                self.assertIn(d["mode"], ("AM", "NFM", "FM", "USB", "LSB", "WFM"), path)
                self.assertLess(d["lo_mhz"], d["hi_mhz"], "%s: %s" % (path, d.get("label")))
                self.assertTrue(d.get("label"), path)
                a.Band.from_dict(d)


if __name__ == "__main__":
    unittest.main()
