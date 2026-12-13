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


class FakeWhisper:
    """A fake whisper-cli in a temporary folder, its settings, the pids it ran."""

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

class Whisper(FakeWhisper, unittest.TestCase):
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

    def test_preexec_loads_no_library(self):
        """After fork, in a threaded app, the child must not dlopen (it can deadlock on the loader's lock and
        hang stop()): prctl is resolved once, at import."""
        real = self.a.ctypes.CDLL

        def refuse(*args, **kwargs):
            raise AssertionError("ctypes.CDLL called after fork")
        self.a.ctypes.CDLL = refuse
        try:
            self.assertEqual(self.a.transcribe(self.audio, None, self.conf)[0], "roger")
        finally:
            self.a.ctypes.CDLL = real

    def test_child_of_a_dead_parent_stops(self):
        """The app died between fork and prctl: the child sees another parent and ends before exec."""
        gone = subprocess.Popen(["sleep", "30"], preexec_fn=lambda: self.a._die_with_parent(1))
        try:
            self.assertEqual(gone.wait(5), -signal.SIGTERM)
        finally:
            if gone.poll() is None:
                gone.kill()
        parent = os.getpid()
        kept = subprocess.Popen(["sleep", "30"], preexec_fn=lambda: self.a._die_with_parent(parent))
        try:
            with self.assertRaises(subprocess.TimeoutExpired):
                kept.wait(0.3)
        finally:
            kept.kill()
            kept.wait()


class Queue(FakeWhisper, unittest.TestCase):
    """The transcription queue when the app quits or restarts: the jobs stay queued, none turns into an error."""

    JOBS = 5

    def setUp(self):
        super().setUp()
        os.environ["FAKE_WHISPER_S"] = "60"
        self.settings = self.a.load_settings()
        self.a.save_settings(dict(self.settings, transcription=self.conf))
        self.db = os.path.join(self.tmp, "scanner.db")
        self.store = self.a.Store(self.db)
        for k in range(self.JOBS):
            path = os.path.join(self.tmp, "%d_raw.wav" % k)
            self.a.write_wav(path, self.a.np.zeros(16000), 8000)      # 2 s
            did = self.store.q("INSERT INTO detections (scan_id, freq, mode, label, first_seen, last_seen, hits, "
                               "snr, score, kind, recording, rec_s) VALUES (0, 145.5e6, 'NFM', '2 m', ?, ?, 1, 20, "
                               "1.5, 'voice', ?, 2)", (k, k, path), True)
            self.store.request_transcript(did)
        self.tr = self.a.Transcriber(self.store)
        self.tr.start()
        self.assertTrue(wait_until(lambda: len(self.pids()) == 1, 10), "the queue never started whisper-cli")

    def tearDown(self):
        self.tr.stopped = True
        self.tr.wake.set()
        self.a.WHISPER.stop()
        self.tr.join(5)
        self.a.save_settings(self.settings)
        self.store.db.close()
        super().tearDown()

    def statuses(self, store=None):
        return sorted(r[0] for r in (store or self.store).q("SELECT status FROM transcripts"))

    def assert_queue_kept(self):
        self.tr.join(5)
        self.assertFalse(self.tr.is_alive(), "the transcriber still runs")
        self.assertEqual(self.statuses(), ["pending"] * (self.JOBS - 1) + ["running"])
        again = self.a.Store(self.db)      # the next start: the killed job is queued again
        try:
            self.assertEqual(self.statuses(again), ["pending"] * self.JOBS)
        finally:
            again.db.close()
        self.assertEqual(len(self.pids()), 1)

    def test_whisper_stopped_alone(self):
        """WHISPER stopped (a restart, the app quitting) while the transcriber still loops: no job is failed."""
        self.a.WHISPER.stop()
        self.assert_queue_kept()

    def test_stop_transcribing(self):
        """What do_shutdown and restart call: the transcriber ends, whisper-cli dies, the queue stays."""
        pid = self.pids()[0]
        self.a.stop_transcribing(self.tr)
        self.assertTrue(wait_until(lambda: not alive(pid)), "whisper-cli still runs")
        self.assert_queue_kept()

    def test_stop_transcribing_without_transcriber(self):
        """--cli or before the queue starts: no transcriber, whisper-cli still stops."""
        pid = self.pids()[0]
        self.a.stop_transcribing(None)
        self.assertTrue(wait_until(lambda: not alive(pid)), "whisper-cli still runs")

if __name__ == "__main__":
    unittest.main()
