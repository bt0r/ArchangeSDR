"""whisper-cli, the local transcription: never two at once (each takes every core) and none left behind when
the app quits, closes, restarts or is killed. A fake whisper-cli stands in for the real one (no model)."""
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import unittest

from tests.support import ROOT, app

# The fake: writes its pid, fails if another fake runs (a directory as the marker), sleeps, then writes the
# JSON whisper-cli would write next to -of.
FAKE = textwrap.dedent("""\
    #!%s
    import json, os, sys, time
    args = sys.argv[1:]
    out = args[args.index("-of") + 1]
    state = os.environ["FAKE_WHISPER_DIR"]
    with open(os.path.join(state, "pids"), "a") as f:
        f.write("%%d\\n" %% os.getpid())
    try:
        os.mkdir(os.path.join(state, "running"))
    except FileExistsError:
        sys.exit(3)
    try:
        time.sleep(float(os.environ.get("FAKE_WHISPER_S", "0.3")))
        json.dump({"transcription": [{"text": "roger"}], "result": {"language": "en"}}, open(out + ".json", "w"))
    finally:
        os.rmdir(os.path.join(state, "running"))
    """) % sys.executable


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    # a zombie is dead too (it waits for its reaper)
    try:
        with open("/proc/%d/stat" % pid) as f:
            return f.read().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return False


def wait_until(test, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        if test():
            return True
        time.sleep(0.02)
    return test()


class Whisper(unittest.TestCase):
    def setUp(self):
        self.a = app()
        self.tmp = tempfile.mkdtemp()
        self.exe = os.path.join(self.tmp, "whisper-cli")
        with open(self.exe, "w") as f:
            f.write(FAKE)
        os.chmod(self.exe, 0o755)
        self.model = os.path.join(self.tmp, "ggml-test.bin")
        open(self.model, "w").close()
        self.audio = os.path.join(self.tmp, "1_raw.wav")
        open(self.audio, "w").close()
        self.conf = {"engine": "whisper", "whisper_bin": self.exe, "whisper_model": self.model}
        self.env = dict(os.environ)
        os.environ.update(FAKE_WHISPER_DIR=self.tmp, FAKE_WHISPER_S="0.3")
        self.a.WHISPER.reopen()

    def tearDown(self):
        self.a.WHISPER.reopen()
        os.environ.clear()
        os.environ.update(self.env)
        for pid in self.pids():
            if alive(pid):
                os.kill(pid, signal.SIGKILL)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def pids(self):
        try:
            with open(os.path.join(self.tmp, "pids")) as f:
                return [int(x) for x in f.read().split()]
        except OSError:
            return []

    def run_async(self):
        result = {}

        def work():
            try:
                result["ok"] = self.a.transcribe(self.audio, None, self.conf)
            except (RuntimeError, subprocess.SubprocessError) as e:
                result["error"] = e
        th = threading.Thread(target=work, daemon=True)
        th.start()
        return th, result

    def test_transcribes(self):
        self.assertEqual(self.a.transcribe(self.audio, None, self.conf), ("roger", "en", "whisper-cli · ggml-test.bin"))

    def test_one_at_a_time(self):
        """The queue and the Settings test (or two models) never run whisper-cli together: the second waits."""
        runs = [self.run_async() for _ in range(3)]
        for th, _ in runs:
            th.join(10)
        for _, result in runs:
            self.assertEqual(result.get("ok"), ("roger", "en", "whisper-cli · ggml-test.bin"), result)
        self.assertEqual(len(self.pids()), 3)

    def test_stop_kills_the_running_one(self):
        """The app quits (window closed, SIGTERM, SIGINT, restart): the whisper-cli at work is killed."""
        os.environ["FAKE_WHISPER_S"] = "60"
        th, result = self.run_async()
        self.assertTrue(wait_until(lambda: len(self.pids()) == 1))
        pid = self.pids()[0]
        self.a.WHISPER.stop()
        self.assertTrue(wait_until(lambda: not alive(pid)), "whisper-cli still runs after stop()")
        th.join(5)
        self.assertFalse(th.is_alive())
        self.assertIsInstance(result.get("error"), RuntimeError)

    def test_none_starts_after_stop(self):
        """A transcription waiting for its turn when the app quits never starts whisper-cli."""
        os.environ["FAKE_WHISPER_S"] = "60"
        first, _ = self.run_async()
        self.assertTrue(wait_until(lambda: len(self.pids()) == 1))
        second, result = self.run_async()
        time.sleep(0.2)
        self.a.WHISPER.stop()
        first.join(5)
        second.join(5)
        self.assertIsInstance(result.get("error"), RuntimeError)
        self.assertEqual(len(self.pids()), 1)
        with self.assertRaises(RuntimeError):
            self.a.transcribe(self.audio, None, self.conf)
        self.assertEqual(len(self.pids()), 1)

    def test_dies_with_the_app(self):
        """The app killed outright (SIGKILL, a crash: no shutdown runs): whisper-cli goes with it."""
        program = os.environ.get("ARCHANGESDR_PROGRAM") or os.path.join(ROOT, "archangesdr")
        script = textwrap.dedent("""\
            import sys, threading, time
            sys.path.insert(0, %r)
            from tests.support import app
            a = app()
            conf = {"engine": "whisper", "whisper_bin": %r, "whisper_model": %r}
            threading.Thread(target=a.transcribe, args=(%r, None, conf), daemon=True).start()
            time.sleep(60)
            """) % (ROOT, self.exe, self.model, self.audio)
        env = dict(os.environ, FAKE_WHISPER_S="60", ARCHANGESDR_PROGRAM=program)
        parent = subprocess.Popen([sys.executable, "-c", script], env=env, cwd=ROOT)
        try:
            self.assertTrue(wait_until(lambda: len(self.pids()) == 1, 20), "the fake whisper-cli never started")
            pid = self.pids()[0]
            parent.kill()
            parent.wait(5)
            self.assertTrue(wait_until(lambda: not alive(pid)), "whisper-cli outlived the killed app")
        finally:
            if parent.poll() is None:
                parent.kill()

    def test_shutdown_and_restart_stop_whisper(self):
        """The window's shutdown (window closed, SIGINT, SIGTERM: all end in do_shutdown) and the restart
        (os.execv) stop whisper-cli first."""
        src = open(os.environ.get("ARCHANGESDR_PROGRAM") or os.path.join(ROOT, "archangesdr"), encoding="utf-8").read()
        for method in ("        def do_shutdown(self):", "        def restart(self):"):
            body = src.split(method, 1)[1].split("\n        def ", 1)[0]
            self.assertIn("WHISPER.stop()", body, method)
        self.assertLess(src.index("WHISPER.stop()", src.index("        def restart(self):")),
                        src.index("os.execv(", src.index("        def restart(self):")))


if __name__ == "__main__":
    unittest.main()
