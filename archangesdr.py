#!/usr/bin/env python3
"""ArchangeSDR: sweeps frequency ranges with SDR receivers (RTL-SDR dongles, others through SoapySDR) and
reports those where someone is talking (and, on FM radio, the stations that are on the air).

    archangesdr                              GTK window (scan, detection log, statistics, settings)
    archangesdr --cli 144-146 [--passes N]   same detection in the terminal (tests, tuning)
    archangesdr --bands                      configured ranges

The program was called SDRScanner: `sdrscanner` stays a command for it and its old folders move to the
new name at the first start.

Files: settings in ~/.config/archangesdr/ (archangesdr.conf, ranges.json, devices.json, settings.json),
history and recordings in ~/.local/share/archangesdr/ (XDG_CONFIG_HOME and XDG_DATA_HOME are followed).
archangesdr.conf (bash KEY=value, optional): SDR_DEVICE (index or serial), SDR_GAIN (dB), SCANNER_LANG
(en, fr, de, es) and SCANNER_REGION (a folder of ranges/: eu, fr, uk, de, es, us, ca, br, ar, cl, co, sa,
jp, cn, ru, au); the Settings tab overrides the language and the region.

Ranges are editable in the app; the first start copies the defaults of the region and language (the
voice ranges of the region's frequency sheet, AM, NFM, FM, USB, LSB, and FM radio; never the "do not
listen" ranges) from ranges/ next to the program.

Two-step sweep: survey in 2.06 MHz hops (0.1 s each, 90 % of the width the dongle captures), then a
progressive listen (1 to 2.5 s, as soon as the verdict is clear) only where a narrow peak showed up; a
finished conversation is checked again every 8 s for 90 s (the reply). A frequency is "active" when the signal lasts
long enough AND its demodulation looks like speech (syllables, pauses, energy in 300 - 3000 Hz, voiced
frames). Rejected: continuous carriers, broadband interference, short pulses, wide signals, digital
data and tones; what was listened to without speech is muted for a few passes, and banned for good
(never listened to again, from one scan to the next) after 3 listens in a row without speech. A
whitelisted frequency is never banned nor muted: it is captured as soon as it is above the threshold.
Interference is captured too (the 2.5 s), to judge whether it is a false positive.

After a capture with speech, the scan stays on the window and records the conversation until 20 s
pass without a transmission (recordings/ in the data directory, "Play recording" in the window).

"Join" pauses the scan (the dongle is freed) and opens GQRX on the frequency, in the right mode.
UI strings: lang/<lang>.sh next to the program. SIGUSR1 pauses the scan (so another app can take
the dongle).
"""
import ctypes
import ctypes.util
import json
import os
import re
import shlex
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import types
import time
import wave

import numpy as np

APP_DIR = os.path.dirname(os.path.realpath(__file__))   # lang/, ranges/ and icons/ ship next to the program
LANGS = ("en", "fr", "de", "es")
_CONFIG = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
_DATA = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")


def _locale_lang():
    lang = (os.environ.get("LANG") or "en")[:2]
    return lang if lang in LANGS else "en"


def migrate_old_name():
    """The program was called SDRScanner: its standalone folders (~/.config/sdrscanner,
    ~/.local/share/sdrscanner) move to the new name, item by item (install.sh has already created
    ~/.local/share/archangesdr/app; the old app/ is install.sh's to remove), and the paths written in the
    history and the settings follow. Nothing to do once moved."""
    moves = ((os.path.join(_CONFIG, "sdrscanner"), os.path.join(_CONFIG, "archangesdr")),
             (os.path.join(_DATA, "sdrscanner"), os.path.join(_DATA, "archangesdr")))
    for old, new in moves:
        if not os.path.isdir(old):
            continue
        os.makedirs(new, exist_ok=True)
        for name in os.listdir(old):
            if name == "app":
                continue
            dst = os.path.join(new, "archangesdr.conf" if name == "sdrscanner.conf" else name)
            if not os.path.exists(dst):
                try:
                    os.rename(os.path.join(old, name), dst)
                except OSError:
                    pass
        try:
            os.rmdir(old)            # empty now (unless the old app/ is still there)
        except OSError:
            pass
    old_data, new_data = moves[1]
    db = os.path.join(new_data, "scanner.db")
    if os.path.isfile(db):           # the clips and recordings are referenced by their full path
        try:
            con = sqlite3.connect(db)
            for table, col in (("detections", "audio"), ("detections", "recording"), ("freq_rules", "audio")):
                try:
                    con.execute("UPDATE %s SET %s = REPLACE(%s, ?, ?) WHERE %s LIKE ?" % (table, col, col, col),
                                (old_data + "/", new_data + "/", old_data + "/%"))
                except sqlite3.OperationalError:
                    pass             # an older history without that table or column
            con.commit()
            con.close()
        except sqlite3.Error:
            pass
    settings = os.path.join(moves[0][1], "settings.json")
    try:
        text = open(settings, encoding="utf-8").read()
        if old_data + "/" in text:   # the whisper model, under the old data folder
            with open(settings, "w", encoding="utf-8") as f:
                f.write(text.replace(old_data + "/", new_data + "/"))
    except OSError:
        pass


ARGV = list(sys.argv)                          # as launched (a restart passes it again)
migrate_old_name()
CONF_DIR = os.path.join(_CONFIG, "archangesdr")
CONF_FILE = os.path.join(CONF_DIR, "archangesdr.conf")   # optional, bash KEY=value (see the top of this file)
RANGES = os.path.join(CONF_DIR, "ranges.json")             # scanner ranges, editable in the app
DEVICES = os.path.join(CONF_DIR, "devices.json")           # receivers: which ones scan, their name, gain, HF
SETTINGS = os.path.join(CONF_DIR, "settings.json")         # what the Settings tab changes (language, theme...)
DATA_DIR = os.path.join(_DATA, "archangesdr")
DB_PATH = os.path.join(DATA_DIR, "scanner.db")
CLIPS_DIR = os.path.join(DATA_DIR, "clips")     # the audio of the captures that triggered a detection
RECORDINGS_DIR = os.path.join(DATA_DIR, "recordings")   # the whole conversations that followed them

FS = 2_400_000            # samples / s: the 1 MHz window fits on one side of the DC spike. A receiver that
                          # cannot do 2.4 MS/s takes the closest rate above (the plan below needs ±1.2 MHz)
WINDOW = 1_000_000        # width of a listening window
SURVEY_HALF = 1_080_000   # survey: ±1.08 MHz (90 % of the ±1.2 MHz the dongle captures; the filter roll-off at the
                          # edges is taken care of by the local noise floor)
SURVEY_STEP = 2_060_000   # step between two survey hops (100 kHz overlap)
SURVEY_S = 0.1            # duration of a survey hop: 117 FFTs averaged, enough to see a narrow peak
FLOOR_HZ = 150_000        # survey noise floor: median of 150 kHz blocks, so the roll-off does not hide the edges
QUIET_PASSES = (2, 10, 30)  # muting after listening without speech: intermittent signal, continuous, ignored carrier
DC_GAP = 50_000           # the window starts 50 kHz above the tuned frequency (DC spike outside the window)
NFFT = 2048               # at 2.4 MS/s: 1.17 kHz bins (other rates: an FFT size giving bins of that width)
BIN_HZ = FS / NFFT
DC_HZ = 3_500             # around the tuned frequency: the DC spike (3 bins on each side)
FRAME_S = 0.1             # one spectrogram row every 100 ms
SMOOTH_HZ = 6_000         # "channel" power: averaged over ~6 kHz (5 bins)
PEAK_SEP_HZ = 6_000       # two peaks of a listen at least ±6 kHz apart
MIN_TX_S = 0.8            # a shorter transmission is a pulse or a data burst
HANG_S = 0.3              # pause tolerated inside a transmission (between two words)
MAX_WIDTH_HZ = 30_000     # wider than a voice channel: broadcast, wide digital
BROADBAND_FRAC = 0.25     # a frame where more than a quarter of the window lights up = broadband interference
AUDIO_HALF_BW = 8_000     # demodulation over ±8 kHz → audio at 16 kHz
CONT_OCCUPANCY = 0.95     # present during the whole capture...
CONT_VISITS = 3           # ... at 3 passes in a row: continuous carrier, ignored for the rest of the scan
ACTIVE_HOLD_S = 120       # a frequency stays "active" 2 min after the last speech heard
PREVIEW_ICON = "application-x-addon-symbolic"   # a puzzle piece (Adwaita): the preview is a sample of
                                                # the conversation; ▶ stays for the whole recording
PAGE_ROWS = 25            # rows per page of the journal and of the interference list: a row costs ~20 ms
                          # to build on a CM4, 300 at once froze the window for seconds
COMPACT_W = 1100          # px: a narrower list shows its action buttons as icons only (their text in a tooltip)

# Progressive listen: read in 0.5 s blocks, the verdict as soon as it is clear rather than after the whole dwell
LISTEN_STEP_S = 0.5
LISTEN_MIN_S = 1.0        # nothing decided before 1 s (the speech criteria need ~40 frames of 20 ms)
LISTEN_VOICE_S = 1.5      # speech is confirmed from 1.5 s on (fewer false positives than at 1 s)
LISTEN_GIVE_UP = 0.5      # a candidate whose speech score is below half the threshold will not reach it

# Recency boost: after a conversation, its window is checked again every 8 s for 90 s (the reply)
RECENCY_S = 90
RECENCY_EVERY_S = 8

# Continuous stream (rtlsdr_read_async) while the scan stays on one frequency: blocking reads lose
# 1 - 3 % of the samples between two calls (a buzz, a voice pitched up), and the analysis of a block
# would cost the next one
STREAM_BUFS = 15          # 15 transfers of 64 KiB queued: ~200 ms of slack for a busy process
STREAM_BUF_BYTES = 65536
STREAM_MAX_S = 4.0        # buffered at most (the oldest data is dropped beyond)
MERGE_HZ = 4_000          # two detections less than 4 kHz apart = the same frequency
BAN_PARASITE = 3          # a frequency heard 3 times in a row without speech is banned for good (never listened
                          # to again), unless whitelisted
DURATIONS = (0, 5, 15, 30, 60, 300)   # s, the "at least" steps of the duration filter (journal and interference)
SNRS = (0, 10, 20, 30)                # dB, the "at least" steps of the SNR filter
SCORES = (0, 1.0, 1.5, 2.0)          # the "at least" steps of the speech-score filter
FAVORITE_HALF_HZ = 6_250  # a favorite is a range of +-6.25 kHz around its frequency: one channel, one survey hop
FAVORITE_WEIGHT = 4       # survey visits of a favorite's hop per pass (1 for any other hop): the frequencies the
                          # user cares about are not lost among hundreds of silent hops
FAVORITE_AUTO_N = 5       # speech conversations heard at a frequency (not banned) before it becomes a favorite by
                          # itself, when the setting is on; no time limit

# Recording: after the capture that detected speech, the scan stays on the window and records the
# conversation as long as it goes on
RECORD_CHUNK_S = 0.5      # read and analysed in 0.5 s blocks
RECORD_SILENCE_S = 20.0   # the recording ends after 20 s without a transmission (pauses of an exchange)
RECORD_MAX_S = 900        # and after 15 min at most (a carrier that never drops, a repeater beacon...)
RECORD_CHAN_HZ = 3_000    # channel power measured over ±3 kHz around the peak
REC_GAP_S = 0.5           # silence between two recordings appended to the same conversation
REC_TAIL_S = 1.0          # squelch off: kept after the last transmission (a last word under the threshold)
RETENTION_DAYS = 30       # captures and recordings older than this are deleted at start (0: kept for good)
# Each recording is written twice: <id>_raw.wav as demodulated (the transcription takes it: whisper-cli
# did worse on the filtered audio, a call sign misread) and <id>_clean.wav for listening: the voice band
# only (the FM hiss above 3 kHz, the AM rumble below 300 Hz go: ~4 dB less hiss in NFM, measured on
# uConsole recordings) and, in NFM, the de-emphasis the transmitters expect (their treble is raised)
CLEAN_LO_HZ = 300
CLEAN_HI_HZ = 3000
CLEAN_TAPS = 511          # FIR length: a 300 Hz edge needs ~30 ms of it; ~5 ms per second of audio on a PC
NFM_DEEMPH_US = 750       # the narrowband FM de-emphasis time constant

# New-activity alert: a chime ("bing"), then the 2.5 s preview of the capture
ALERT_TONE_HZ = 1320      # with its octave at a third of its level: a small bell
ALERT_TONE_S = 0.45
ALERT_GAP_S = 0.25        # between the chime and the preview

# FM radio (WFM): no conversation to look for, we spot the stations that are on the air
FM_RASTER = 100_000       # stations on the 100 kHz raster
FM_HALF_BW = 75_000       # a station occupies ±75 kHz
FM_MIN_OCCUPANCY = 0.9    # a station transmits during the whole listen
STATION_HOLD_S = 600      # a station stays in the active list 10 min after its last pass

# "Speech" criteria on the demodulated audio (20 ms frames)
VOICE_DYN_DB = 6.0        # gap between syllables and pauses (p90 - p15 of the 300-3000 Hz energy)
VOICE_MOD_RATIO = 0.30    # share of the envelope modulation between 2 and 10 Hz (syllable rhythm)
VOICE_BAND_RATIO = 0.35   # share of the audio energy between 300 and 3000 Hz
VOICE_PITCH_RATIO = 0.25  # share of the loud frames periodic at 80-400 Hz (vocal cords): noise and noisy
                          # carriers have none, even when their envelope mimics syllables


DEFAULT_ACCENT = "E09AB4"   # pink


def version_string():
    """Return 'v<ver> (build <short_hash>)'. ver = git describe --tags --exact-match or empty;
       short hash = last commit %h first 6 chars. If a VERSION_FILE is set, parse it: line1 = version,
       line2 = commit."""
    global VERSION_FILE
    if getattr(mod, "VERSION_FILE", None) is not None:
        try:
            with open(mod.VERSION_FILE, encoding="utf-8") as f:
                lines = [ln.strip() for ln in f if ln.strip()]
        except OSError:
            lines = []
        ver = ""
        commit = ""
        if len(lines) >= 1 and re.fullmatch(r"[0-9]+(?:\.[0-9]+)+", lines[0]):
            ver = lines[0]
        if len(lines) >= 2:
            commit = lines[1].strip()
        return "v%s (build %s)" % (ver, commit[:6] if commit else "unknown")
    try:
        version = subprocess.run(["git", "describe", "--tags", "--exact-match"], capture_output=True, text=True).stdout.strip()
    except Exception:
        version = ""
    if version.startswith("v"):
        ver = version[1:]
    else:
        ver = ""
    commit = subprocess.run(["git", "log", "-1", "--format=%h"], capture_output=True, text=True).stdout.strip() or ""
    return "v%s (build %s)" % (ver, commit[:6] if commit else "unknown")


def load_settings():
    """The app's own settings (the Settings tab). They override the language and region of
    archangesdr.conf, which the app never writes. API keys live here too: the file is readable by its owner only."""
    try:
        data = json.load(open(SETTINGS, encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def recording_conf():
    """(retention in days (0: kept for good), squelch during recordings, new-activity alert): the Settings
    tab's Recordings section. The squelch is off by default: a voice under the threshold is not cut."""
    s = load_settings()
    try:
        days = max(0, int(s.get("retention_days", RETENTION_DAYS)))
    except (TypeError, ValueError):
        days = RETENTION_DAYS
    return days, bool(s.get("record_squelch", False)), bool(s.get("preview_alert", False))


def pcm16(audio):
    return (np.clip(audio, -1, 1) * 32767).astype("<i2").tobytes()


def write_wav(path, audio, rate=2 * AUDIO_HALF_BW):
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm16(audio))


def clean_kernel(rate, fm):
    """FIR of the clean recording: windowed-sinc band-pass CLEAN_LO_HZ - CLEAN_HI_HZ, convolved in FM with
    the de-emphasis (one pole, as a truncated exponential); 1 at 1 kHz, so the voice keeps its level."""
    n = np.arange(CLEAN_TAPS) - (CLEAN_TAPS - 1) / 2
    h = (2 * CLEAN_HI_HZ / rate * np.sinc(2 * CLEAN_HI_HZ / rate * n) -
         2 * CLEAN_LO_HZ / rate * np.sinc(2 * CLEAN_LO_HZ / rate * n)) * np.blackman(CLEAN_TAPS)
    if fm:
        tau = NFM_DEEMPH_US * 1e-6 * rate
        e = np.exp(-np.arange(int(6 * tau) + 1) / tau)
        h = np.convolve(h, e / e.sum())
    at_1k = np.abs(np.sum(h * np.exp(-2j * np.pi * 1000 / rate * np.arange(len(h)))))
    return h / at_1k


class CleanFilter:
    """clean_kernel block by block, its state carried over; the FIR's delay is taken off (the first
    samples out are dropped, flush() gives the last ones), so the clean file lines up with the raw one."""

    def __init__(self, rate, fm):
        self.h = clean_kernel(rate, fm)
        self.tail = np.zeros(len(self.h) - 1)
        self.skip = self.delay = (len(self.h) - 1) // 2

    def feed(self, x):
        if not len(x):
            return np.zeros(0)
        buf = np.concatenate([self.tail, x])
        y = np.convolve(buf, self.h, mode="valid")
        self.tail = buf[len(buf) - len(self.tail):]
        drop = min(self.skip, len(y))
        self.skip -= drop
        return y[drop:]

    def flush(self):
        return self.feed(np.zeros(self.delay))


def clean_copy(path, out, fm):
    """The WAV at path through the clean filter, written to out (for the files kept unfiltered: the
    previews, the recordings made before the clean copy). Returns out, or None if path cannot be read."""
    try:
        with wave.open(path, "rb") as w:
            rate = w.getframerate()
            x = np.frombuffer(w.readframes(w.getnframes()), "<i2") / 32767
        f = CleanFilter(rate, fm)
        write_wav(out, np.concatenate([f.feed(x), f.flush()]), rate)
        return out
    except (OSError, EOFError, wave.Error, ValueError):
        return None


def play_choice(recording, audio):
    """What a log row plays: (path, "listen") once its whole recording is on disk, else (path, "preview") for
    its 2.5 s capture, else None. One button: the preview gives way to the recording when it is complete."""
    if recording and os.path.exists(recording):
        return recording, "listen"
    if audio and os.path.exists(audio):
        return audio, "preview"
    return None


def raw_recording(path):
    """The unfiltered file next to a clean recording, for the transcription; an older recording (<id>.wav)
    is its own raw file."""
    if path and path.endswith("_clean.wav"):
        raw = path[:-len("_clean.wav")] + "_raw.wav"
        if os.path.exists(raw):
            return raw
    return path


def append_wav(path, part, gap_s, rate):
    """part added at the end of path, after gap_s of silence (a conversation heard again); part removed."""
    with wave.open(path, "rb") as a, wave.open(part, "rb") as b:
        old, new = a.readframes(a.getnframes()), b.readframes(b.getnframes())
    tmp = path + ".tmp"
    with wave.open(tmp, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(old + bytes(2 * int(gap_s * rate)) + new)
    os.replace(tmp, path)
    os.remove(part)


def alert_audio(preview, rate=2 * AUDIO_HALF_BW):
    """The new-activity alert: a short chime, a pause, then the preview of the capture."""
    t = np.arange(int(ALERT_TONE_S * rate)) / rate
    bell = np.sin(2 * np.pi * ALERT_TONE_HZ * t) + np.sin(4 * np.pi * ALERT_TONE_HZ * t) / 3
    bell *= 0.45 * np.exp(-t / (ALERT_TONE_S / 4)) * np.minimum(1, t / 0.005)    # 5 ms attack: no click
    return np.concatenate([bell, np.zeros(int(ALERT_GAP_S * rate)), preview])


def save_settings(data):
    os.makedirs(os.path.dirname(SETTINGS), exist_ok=True)
    tmp = SETTINGS + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, SETTINGS)


def read_conf():
    """Settings of archangesdr.conf (bash KEY=value); the environment fills in a setting the file does
    not set. LANG and REGION come from SCANNER_LANG and SCANNER_REGION."""
    keys = {"SDR_DEVICE": "0", "SDR_GAIN": "40", "SDR_ASYNC": "1",
            "SCANNER_LANG": _locale_lang(), "SCANNER_REGION": "eu"}
    conf = {k: os.environ.get(k) or v for k, v in keys.items()}
    try:
        for line in open(CONF_FILE):
            m = re.match(r"\s*([A-Z_]+)=[\"']?([^\"'#\s]*)", line)
            if m and m.group(1) in conf and m.group(2):
                conf[m.group(1)] = m.group(2)
    except OSError:
        pass
    conf["LANG"] = conf["SCANNER_LANG"] if conf["SCANNER_LANG"] in LANGS else "en"
    conf["REGION"] = conf["SCANNER_REGION"]
    app = load_settings()
    if app.get("lang") in LANGS:
        conf["LANG"] = app["lang"]
    if app.get("region"):
        conf["REGION"] = app["region"]
    return conf


# --- UI strings: lang/<lang>.sh ------------------------------------------------------------------

def load_lang(lang):
    """L_* strings of en.sh, then of <lang>.sh (a missing translation stays in English). The files are
    bash: L_KEY='value', where a literal quote is written '\\''."""
    strings = {}
    for name in ("en", lang) if lang != "en" else ("en",):
        try:
            text = open(os.path.join(APP_DIR, "lang", name + ".sh"), encoding="utf-8").read()
        except OSError:
            continue
        for m in re.finditer(r"^(L_[A-Za-z0-9_]+)=(.*)$", text, re.M):
            raw = m.group(2).strip()
            if re.fullmatch(r"(?:'[^']*'|\\')+", raw):
                strings[m.group(1)] = "".join(tok[1:-1] if tok.startswith("'") else "'"
                                              for tok in re.findall(r"'[^']*'|\\'", raw))
    return strings


CONF = read_conf()
STRINGS = load_lang(CONF["LANG"])


def T(key, *args):
    """UI string of the language files, %-formatted when arguments are given."""
    s = STRINGS.get(key, key)
    return s % args if args else s


def P(key, n, *args):
    """Singular (key_1) or plural (key_N) form for the count n. 0 takes the singular, as in French,
    unless the language file sets L_SCN_ZERO_PLURAL=1."""
    plural = n > 1 or (n == 0 and T("L_SCN_ZERO_PLURAL") == "1")
    return T(key + ("_N" if plural else "_1"), *args)


# Day and time as the region writes them (common.sh does the same for the bar)
REGION = CONF["REGION"]
DAY_FMT = {"us": "%m/%d", "de": "%d.%m.", "ru": "%d.%m.", "ca": "%m-%d", "eu": "%m-%d", "cn": "%m-%d",
           "jp": "%m/%d"}.get(REGION, "%d/%m")
CLOCK_FMT = "%I:%M %p" if REGION == "us" else "%H:%M"
CLOCK_S_FMT = "%I:%M:%S %p" if REGION == "us" else "%H:%M:%S"


def fmt_secs(d):
    d = int(d)
    if d < 60:
        return T("L_SCN_DUR_S", d)
    return T("L_SCN_DUR_MIN", d // 60, d % 60) if d < 3600 else T("L_SCN_DUR_H", d // 3600, d % 3600 // 60)


def fmt_time(t, fmt):
    return time.strftime(fmt, time.localtime(t))


# --- Ranges --------------------------------------------------------------------------------------

MODES = ("NFM", "AM", "USB", "LSB", "WFM")


# Colours of the ranges in the statistics, until the user picks one (by the range's name, so a range keeps
# its colour from one start to the next)
PALETTE = ("E09AB4", "7CC4FA", "8BD17C", "F5C26B", "C4A7E7", "F28B82", "6FD3C6", "F6A96B", "A7B5F7", "D6E36B")


def band_color(label, color=None):
    """'RRGGBB' of a range: its own, else one of the palette."""
    if color:
        return color
    return PALETTE[sum(map(ord, label or "")) % len(PALETTE)]


class Band:
    def __init__(self, lo, hi, label, mode, section, enabled=None, color=None, favorite=None):
        self.lo, self.hi, self.label, self.mode, self.section = lo, hi, label, mode, section
        self.color = color
        self.favorite = favorite      # None (a range), "manual" (starred by the user) or "auto" (added by itself)
        self.key = "%d-%d" % (lo, hi)
        # HF: unchecked by default, and the very large ranges (23 cm: 60 windows) too. Broadcast ranges
        # (continuous carriers, nothing to "detect") are already unchecked in the default ranges file.
        self.default = lo >= 24e6 and hi - lo <= 20e6
        self.enabled = self.default if enabled is None else enabled

    def to_dict(self):
        d = {"label": self.label, "lo_mhz": self.lo / 1e6, "hi_mhz": self.hi / 1e6, "mode": self.mode,
             "section": self.section, "enabled": self.enabled}
        if self.color:
            d["color"] = self.color
        if self.favorite:
            d["favorite"] = self.favorite
        return d

    @classmethod
    def from_dict(cls, d):
        return cls(float(d["lo_mhz"]) * 1e6, float(d["hi_mhz"]) * 1e6, d.get("label") or "", d["mode"],
                   d.get("section") or T("L_SCN_MY_RANGES"), bool(d.get("enabled", True)), d.get("color"),
                   d.get("favorite"))

    def hops(self):
        """Survey hops (centre, start, end, wide) covering the range, each with its own interval: the
        intervals do not overlap, so two receivers never analyse the same frequency. A narrow range is
        seen in a single hop, tuned just above it (DC spike outside the range); otherwise the DC spike
        falls inside the hop, and ScanState.tuned moves it from one visit to the next."""
        if self.hi - self.lo <= SURVEY_HALF - DC_GAP:
            yield self.hi + DC_GAP, self.lo, self.hi, False
            return
        c = self.lo + SURVEY_HALF
        while c - SURVEY_HALF < self.hi:
            yield c, max(self.lo, c - SURVEY_HALF), min(self.hi, c - SURVEY_HALF + SURVEY_STEP), True
            c += SURVEY_STEP

    def describe(self):
        return "%s – %s   %s" % (fmt_mhz(self.lo, 3), fmt_mhz(self.hi, 3), self.label)


def default_ranges_paths(region=None, lang=None):
    """Default ranges files (ranges/ next to the program), best first: <region>/<lang>, <region>/en,
    eu/<lang>, eu/en."""
    region, lang = region or CONF["REGION"], lang or CONF["LANG"]
    d = os.path.join(APP_DIR, "ranges")
    return [os.path.join(d, f + ".json") for f in ("%s/%s" % (region, lang), "%s/en" % region, "eu/%s" % lang, "eu/en")]


def default_ranges_path():
    return next((p for p in default_ranges_paths() if os.path.isfile(p)), default_ranges_paths()[0])


def regions():
    """The regions that have default ranges (the folders of ranges/)."""
    d = os.path.join(APP_DIR, "ranges")
    return sorted(r for r in os.listdir(d) if os.path.isdir(os.path.join(d, r))) if os.path.isdir(d) else []


def load_default_ranges(region=None, lang=None):
    """Default ranges of the region and language (ranges/ next to the program); [] if missing."""
    for path in default_ranges_paths(region, lang):
        try:
            return [Band.from_dict(d) for d in json.load(open(path, encoding="utf-8"))]
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return []


def load_ranges():
    """Scanner ranges, copied from the default ranges on first start."""
    try:
        return [Band.from_dict(d) for d in json.load(open(RANGES, encoding="utf-8"))]
    except (OSError, ValueError, KeyError, TypeError):
        bands = load_default_ranges()
        if bands:
            save_ranges(bands)
        return bands


def save_ranges(bands):
    os.makedirs(os.path.dirname(RANGES), exist_ok=True)
    tmp = RANGES + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump([b.to_dict() for b in bands], f, ensure_ascii=False, indent=1)
    os.replace(tmp, RANGES)


# Favorites: narrow ranges marked by their favorite field (never by their group's name, which follows the
# language). The helpers change the lists and the settings dict; the caller saves them.
def fav_key(freq):
    """6.25 kHz key of a frequency (the same as FreqRules'): ±1 key is the same channel."""
    return int(round(freq / 6250))


def favorite_of(bands, freq):
    """The favorite (ticked or not) on freq's channel, else None."""
    k = fav_key(freq)
    return next((b for b in bands if b.favorite and abs(fav_key((b.lo + b.hi) / 2) - k) <= 1), None)


def favorites_conf(settings):
    """settings["favorites"]: auto (add the frequently heard frequencies), refused (keys of the favorites the
    user removed: never added back by themselves)."""
    conf = settings.setdefault("favorites", {})
    conf.setdefault("auto", False)
    conf.setdefault("refused", [])
    return conf


def add_favorite(bands, settings, freq, label, mode, kind="manual"):
    """The favorite on freq's channel, made if there is none (named like the range it was heard in)."""
    band = favorite_of(bands, freq)
    if band is None:
        band = Band(freq - FAVORITE_HALF_HZ, freq + FAVORITE_HALF_HZ, label, mode, T("L_SCN_FAV_GROUP"), True,
                    favorite=kind)
        bands.append(band)
    refused = favorites_conf(settings)["refused"]
    refused[:] = [k for k in refused if abs(k - fav_key(freq)) > 1]
    return band


def remove_favorite(bands, settings, band):
    """Removes a favorite, wherever from (star, Favorites tab, ranges dialog): automatic adds skip it from now on."""
    if band in bands:
        bands.remove(band)
    refused, k = favorites_conf(settings)["refused"], fav_key((band.lo + band.hi) / 2)
    if k not in refused:
        refused.append(k)


def auto_favorite(store, bands, settings, freq, label, mode):
    """With the setting on: freq becomes a favorite ("auto") once FAVORITE_AUTO_N speech conversations were
    heard on its channel, unless it is banned as interference, already a favorite (even unticked) or one the
    user removed. Returns the new favorite, else None."""
    conf = favorites_conf(settings)
    if not conf["auto"] or any(abs(k - fav_key(freq)) <= 1 for k in conf["refused"]) \
            or favorite_of(bands, freq) is not None \
            or store.rules.banned(freq) or store.voice_count(freq) < FAVORITE_AUTO_N:
        return None
    return add_favorite(bands, settings, freq, label, mode, kind="auto")


def rules_query(store, range_sel=0, range_items=(), dur_sel=0, snr_sel=0, score_sel=0,
                scan_sel=0, scan_ids=(), search=""):
    """(the SQL condition, its arguments) of the interference list's filters, over `freq_rules r`:
    the range on the rule itself, the rest on its detections (freq within MERGE_HZ), the same predicates
    as the journal's. Empty condition when no filter is set."""
    where, args = [], []
    if 0 < range_sel <= len(range_items):
        lbl, lo, hi = range_items[range_sel - 1]
        where.append("(r.label = ? OR r.freq BETWEEN ? AND ?)")
        args += [lbl, lo, hi]
    det_where, det_args = [], []
    if dur_sel > 0:
        det_where.append("COALESCE(d.rec_s, 0) >= ?")
        det_args.append(DURATIONS[dur_sel])
    if snr_sel > 0:
        det_where.append("d.snr >= ?")
        det_args.append(SNRS[snr_sel])
    if score_sel > 0:
        det_where.append("d.score >= ?")
        det_args.append(SCORES[score_sel])
    if 0 < scan_sel <= len(scan_ids):
        det_where.append("d.scan_id = ?")
        det_args.append(scan_ids[scan_sel - 1])
    found = store.search_transcripts(search)
    if found is not None:
        det_where.append("d.id IN (%s)" % (",".join(str(int(i)) for i in found) or "NULL"))
    if det_where:
        where.append("EXISTS (SELECT 1 FROM detections d WHERE ABS(d.freq - r.freq) < ? AND %s)"
                     % " AND ".join(det_where))
        args.append(MERGE_HZ)
        args += det_args
    return ("WHERE " + " AND ".join(where) if where else "", args)


def with_favorites(new_bands, old_bands):
    """new_bands (a region's preset) plus the favorites of old_bands: a preset never wipes the favorites."""
    return list(new_bands) + [b for b in old_bands if b.favorite]


def fmt_mhz(hz, decimals=4):
    return ("%%.%df MHz" % decimals) % (hz / 1e6)


# --- RTL-SDR dongle (librtlsdr through ctypes: frequency change without reopening the dongle) -----

ASYNC_CB = ctypes.CFUNCTYPE(None, ctypes.POINTER(ctypes.c_ubyte), ctypes.c_uint32, ctypes.c_void_p)

# What each tuner tunes (Hz). Below 24 MHz: the Blog V4's HF upconverter, or direct sampling (Q branch)
# on the dongles wired for it (Blog V3, modded ones: the "HF" option of the receiver).
TUNERS = {1: ("E4000", [(52e6, 1100e6), (1250e6, 2200e6)]), 2: ("FC0012", [(22e6, 948.6e6)]),
          3: ("FC0013", [(22e6, 1100e6)]), 4: ("FC2580", [(146e6, 308e6), (438e6, 924e6)]),
          5: ("R820T", [(24e6, 1766e6)]), 6: ("R828D", [(24e6, 1766e6)])}
HF_LOW = 500e3
_LIB = []


def rtl_lib():
    """librtlsdr, loaded once (OSError if it is not installed)."""
    if _LIB:
        return _LIB[0]
    lib = ctypes.CDLL(ctypes.util.find_library("rtlsdr") or "librtlsdr.so.0")
    lib.rtlsdr_get_device_count.restype = ctypes.c_uint32
    lib.rtlsdr_get_index_by_serial.argtypes = [ctypes.c_char_p]
    lib.rtlsdr_open.argtypes = [ctypes.POINTER(ctypes.c_void_p), ctypes.c_uint32]
    for fn in ("close", "reset_buffer"):
        getattr(lib, "rtlsdr_" + fn).argtypes = [ctypes.c_void_p]
    for fn in ("set_sample_rate", "set_center_freq"):
        getattr(lib, "rtlsdr_" + fn).argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    for fn in ("set_tuner_gain_mode", "set_tuner_gain", "set_agc_mode", "set_direct_sampling"):
        getattr(lib, "rtlsdr_" + fn).argtypes = [ctypes.c_void_p, ctypes.c_int]
    lib.rtlsdr_get_tuner_type.argtypes = [ctypes.c_void_p]
    lib.rtlsdr_get_tuner_gains.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_int)]
    lib.rtlsdr_read_sync.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(ctypes.c_int)]
    lib.rtlsdr_get_device_usb_strings.argtypes = [ctypes.c_uint32] + [ctypes.c_char_p] * 3
    lib.rtlsdr_read_async.argtypes = [ctypes.c_void_p, ASYNC_CB, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32]
    lib.rtlsdr_cancel_async.argtypes = [ctypes.c_void_p]
    lib.rtlsdr_get_device_name.restype = ctypes.c_char_p
    lib.rtlsdr_get_device_name.argtypes = [ctypes.c_uint32]
    _LIB.append(lib)
    return lib


def usb_strings(lib, index):
    strings = [ctypes.create_string_buffer(256) for _ in range(3)]
    lib.rtlsdr_get_device_usb_strings(index, *strings)
    return [x.value.decode(errors="replace").strip() for x in strings]


def list_devices():
    """The receivers plugged in, without opening them: the RTL-SDR dongles (index, USB strings, id), then
    what SoapySDR finds, if it is installed. A dongle's id is its serial number, or serial#index when two
    dongles share it (many leave the factory with 00000001: rtl_eeprom -s gives each its own)."""
    return rtl_devices() + soapy_devices()


def rtl_devices():
    try:
        lib = rtl_lib()
    except OSError:
        return []
    out = []
    for i in range(lib.rtlsdr_get_device_count()):
        maker, product, serial = usb_strings(lib, i)
        out.append({"index": i, "backend": "rtlsdr", "maker": maker, "product": product, "serial": serial,
                    "chip": (lib.rtlsdr_get_device_name(i) or b"").decode(errors="replace")})
    serials = [d["serial"] for d in out]
    for d in out:
        d["id"] = d["serial"] if d["serial"] and serials.count(d["serial"]) == 1 else \
            "%s#%d" % (d["serial"] or "rtl", d["index"])
    return out


_DEVICES_LOCK = threading.Lock()


def load_device_conf():
    try:
        conf = json.load(open(DEVICES, encoding="utf-8"))
        return conf if isinstance(conf, dict) else {}
    except (OSError, ValueError):
        return {}


def update_device_conf(dev_id, **fields):
    """Sets fields of a receiver in the receivers file (from the window or a scan thread)."""
    with _DEVICES_LOCK:
        conf = load_device_conf()
        conf.setdefault(dev_id, {}).update(fields)
        os.makedirs(os.path.dirname(DEVICES), exist_ok=True)
        tmp = DEVICES + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(conf, f, ensure_ascii=False, indent=1)
        os.replace(tmp, DEVICES)


def receivers():
    """The dongles plugged in, with their settings: enabled (scans), label, gain (None: SDR_GAIN), hf
    (None: automatic, the Blog V4 and V3 have it), tuner (learned at the first opening). Without a
    receivers file, the SDR_DEVICE one (else the first) is enabled."""
    conf, devs = load_device_conf(), list_devices()
    wanted = CONF["SDR_DEVICE"]
    default = next((d["id"] for d in devs if wanted in (str(d["index"]), d["serial"])), devs[0]["id"] if devs else None)
    for d in devs:
        c = conf.get(d["id"], {})
        d["enabled"] = c.get("enabled", d["id"] == default)
        d["label"] = c.get("label") or c.get("name") or " ".join(x for x in (d["maker"], d["product"]) if x) \
            or d["chip"] or "RTL-SDR"
        d["gain"], d["hf"], d["tuner"] = c.get("gain"), c.get("hf"), c.get("tuner")
        d["coverage"], d["gain_range"] = c.get("coverage"), c.get("gain_range")
    return devs


def coverage_text(tuner, hf, coverage=None, name=None):
    """'R828D   0.5 – 1766 MHz' for the receiver list; a SoapySDR receiver: the coverage learned at its
    first opening, after its name."""
    if tuner is None and coverage:
        return "%s   %s MHz" % (name or "SoapySDR", ", ".join("%g – %g" % (a / 1e6, b / 1e6) for a, b in coverage))
    name, segs = TUNERS.get(tuner, (None, None))
    if not segs:
        return ""
    if hf:
        segs = [(HF_LOW, segs[0][1])] + segs[1:] if segs[0][0] <= 24e6 else [(HF_LOW, 24e6)] + segs
    return "%s   %s MHz" % (name, ", ".join("%g – %g" % (a / 1e6, b / 1e6) for a, b in segs))


class RtlSdr:
    def __init__(self, device, gain_db, async_ok=True, hf=None):
        self.lib = lib = rtl_lib()
        self.stream = None            # continuous stream while the scan stays on one frequency
        self.async_ok = async_ok      # SDR_ASYNC=0: blocking reads only

        if lib.rtlsdr_get_device_count() == 0:
            raise RuntimeError(T("L_SCN_ERR_NO_DONGLE"))
        index = int(device) if str(device).isdigit() else lib.rtlsdr_get_index_by_serial(str(device).encode())
        if index < 0:
            raise RuntimeError(T("L_SCN_ERR_NOT_FOUND", device))
        self.name = " ".join(x for x in usb_strings(lib, index)[:2] if x)
        self.index = index
        self.dev = ctypes.c_void_p()
        if lib.rtlsdr_open(ctypes.byref(self.dev), index) != 0:
            raise RuntimeError(T("L_SCN_ERR_OPEN", index))
        # The Blog V4 (R828D tuner) has its HF upconverter; its USB strings often say "Generic RTL2832U"
        self.tuner = lib.rtlsdr_get_tuner_type(self.dev)
        self.v4 = "Blog V4" in self.name or self.tuner == 6
        # HF below 24 MHz: the V4's upconverter, else direct sampling where the dongle is wired for it
        self.hf = self.v4 or (hf if hf is not None else "Blog V3" in self.name)
        if self.v4 and "V4" not in self.name:
            self.name = "RTL-SDR Blog V4"
        self.rate = FS
        lib.rtlsdr_set_sample_rate(self.dev, self.rate)
        lib.rtlsdr_set_agc_mode(self.dev, 0)
        lib.rtlsdr_set_tuner_gain_mode(self.dev, 1)
        n = lib.rtlsdr_get_tuner_gains(self.dev, None)
        gains = (ctypes.c_int * max(n, 1))()
        lib.rtlsdr_get_tuner_gains(self.dev, gains)
        self.gain = None   # gain actually applied (dB), the closest to SDR_GAIN among the tuner's gains
        if n > 0:
            g = min(gains[:n], key=lambda g: abs(g - gain_db * 10))
            lib.rtlsdr_set_tuner_gain(self.dev, g)
            self.gain = g / 10
        self.direct = 0
        self.buf = ctypes.create_string_buffer(1 << 18)

    def coverage(self):
        """[(lo, hi)] in Hz this dongle tunes."""
        segs = list(TUNERS.get(self.tuner, (None, [(24e6, 1766e6)]))[1])
        if self.hf:
            if segs[0][0] <= 24e6:
                segs[0] = (HF_LOW, segs[0][1])
            else:
                segs.insert(0, (HF_LOW, 24e6))
        return segs

    def tune(self, hz):
        self.stop_stream()
        # Below 24 MHz: the Blog V4 has its HF upconverter, an R820T switches to Q direct sampling
        direct = 2 if hz < 24e6 and not self.v4 else 0
        if direct != self.direct:
            self.lib.rtlsdr_set_direct_sampling(self.dev, direct)
            self.direct = direct
        self.lib.rtlsdr_set_center_freq(self.dev, int(hz))
        self.lib.rtlsdr_reset_buffer(self.dev)
        self.read(int(self.rate * 0.03), None)   # the PLL settles: drop 30 ms

    def start_stream(self):
        """Continuous reading from here on (until the next tune): the USB transfers stay queued, no
        sample is lost between two reads nor while a block is analysed."""
        if self.stream or not self.async_ok:
            return
        st = {"chunks": [], "bytes": 0, "cond": threading.Condition(), "done": False, "got": False}

        def on_data(buf, n, _ctx):
            data = ctypes.string_at(buf, n)
            with st["cond"]:
                st["chunks"].append(data)
                st["bytes"] += n
                st["got"] = True
                while st["bytes"] > STREAM_MAX_S * self.rate * 2 and len(st["chunks"]) > 1:
                    st["bytes"] -= len(st["chunks"].pop(0))
                st["cond"].notify()

        def run():
            self.lib.rtlsdr_read_async(self.dev, st["cb"], None, STREAM_BUFS, STREAM_BUF_BYTES)
            with st["cond"]:
                st["done"] = True
                st["cond"].notify_all()

        st["cb"] = ASYNC_CB(on_data)     # must outlive the stream
        st["thread"] = threading.Thread(target=run, daemon=True)
        self.stream = st
        st["thread"].start()

    def stop_stream(self):
        st, self.stream = self.stream, None
        if st:
            # a cancel sent before read_async has started is lost: repeat it until the thread ends
            for _ in range(30):
                self.lib.rtlsdr_cancel_async(self.dev)
                st["thread"].join(0.1)
                if not st["thread"].is_alive():
                    break
            self.lib.rtlsdr_reset_buffer(self.dev)

    def _read_stream(self, need, stop):
        """need bytes from the stream; None if stop is set; False if the stream died without data (the
        caller goes back to blocking reads)."""
        st, out = self.stream, bytearray()
        deadline = time.time() + 2
        with st["cond"]:
            while len(out) < need:
                if stop is not None and stop.is_set():
                    return None
                if st["chunks"]:
                    chunk = st["chunks"].pop(0)
                    take = need - len(out)
                    out += chunk[:take]
                    if len(chunk) > take:
                        st["chunks"].insert(0, chunk[take:])
                    st["bytes"] -= min(len(chunk), take)
                    deadline = time.time() + 2
                    continue
                if st["done"] or time.time() > deadline:
                    if not st["got"]:
                        return False
                    raise RuntimeError(T("L_SCN_ERR_READ"))
                st["cond"].wait(0.1)
        return bytes(out)

    # uint8 sample → float: one lookup per byte, and the I, Q pairs read as complex64 in place (the
    # arithmetic on 4.8 million bytes a second cost ~10 % of a Raspberry Pi 4 core)
    IQ_LUT = ((np.arange(256) - 127.4) / 128.0).astype(np.float32)

    @staticmethod
    def _iq(raw):
        return RtlSdr.IQ_LUT[np.frombuffer(raw, dtype=np.uint8)].view(np.complex64)

    def read(self, n_samples, stop):
        """n_samples complex samples, or None if stop is set between two blocks."""
        if self.stream:
            raw = self._read_stream(n_samples * 2, stop)
            if raw is None or raw is not False:
                return None if raw is None else self._iq(raw)
            self.stop_stream()          # no data at all: this librtlsdr cannot stream, blocking reads
            self.async_ok = False
        out, need, n_read = bytearray(), n_samples * 2, ctypes.c_int()
        while len(out) < need:
            if stop is not None and stop.is_set():
                return None
            chunk = min(len(self.buf), (need - len(out) + 511) // 512 * 512)
            if self.lib.rtlsdr_read_sync(self.dev, self.buf, chunk, ctypes.byref(n_read)) < 0:
                raise RuntimeError(T("L_SCN_ERR_READ"))
            out += self.buf.raw[:n_read.value]
        return self._iq(bytes(out[:need]))

    def close(self):
        self.stop_stream()
        if self.dev:
            self.lib.rtlsdr_close(self.dev)
            self.dev = None


# --- Other receivers: SoapySDR (optional) -------------------------------------------------------
# HackRF, Airspy, SDRplay, LimeSDR, PlutoSDR... through SoapySDR's Python module and its device modules,
# packaged by the distributions (python-soapysdr / python3-soapysdr, soapyhackrf / soapysdr-module-hackrf...).
# Without it, the RTL-SDR dongles only. The dongles stay on librtlsdr even when soapyrtlsdr is installed:
# direct sampling, the Blog V4's upconverter and the tuner's coverage are handled there.

SOAPY_SKIP = ("rtlsdr", "audio")
_SOAPY = []


def soapy():
    """The SoapySDR module, or None when it is not installed (or broken)."""
    if not _SOAPY:
        try:
            import SoapySDR
        except Exception:
            SoapySDR = None
        _SOAPY.append(SoapySDR)
    return _SOAPY[0]


def soapy_devices():
    """The receivers SoapySDR finds, RTL-SDR dongles excepted, as list_devices() describes them; the id is
    driver:serial (driver:label without a serial)."""
    S = soapy()
    if S is None:
        return []
    try:
        found = [{k: kw[k] for k in kw.keys()} for kw in S.Device.enumerate()]
    except Exception:
        return []
    out = []
    for i, args in enumerate(a for a in found if a.get("driver") not in SOAPY_SKIP):
        driver = args.get("driver", "soapy")
        serial = args.get("serial", "")
        out.append({"index": "soapy%d" % i, "backend": "soapy", "args": args, "maker": driver,
                    "product": args.get("label", ""), "serial": serial, "chip": driver,
                    "id": "%s:%s" % (driver, serial or args.get("label") or i)})
    return out


class SoapySdr:
    """A SoapySDR receiver behind RtlSdr's interface. The stream runs from one tune to the next (the driver
    queues the samples: none is lost between two reads), so start_stream / stop_stream have nothing to
    do; tune() restarts it, so no sample of the previous frequency is read after it."""

    def __init__(self, args, gain_db):
        S = self.S = soapy()
        if S is None:
            raise RuntimeError(T("L_SCN_ERR_NO_SOAPY"))
        name = args.get("label") or args.get("driver") or "SoapySDR"
        try:
            self.dev = S.Device(args)
        except Exception as e:
            raise RuntimeError(T("L_SCN_ERR_OPEN_SDR", name, e))
        rx = S.SOAPY_SDR_RX
        self.name = name
        self.rate = self.pick_rate(self.dev.listSampleRates(rx, 0), self.dev.getSampleRateRange(rx, 0))
        if self.rate is None:
            high = max(list(self.dev.listSampleRates(rx, 0)) +
                       [r.maximum() for r in self.dev.getSampleRateRange(rx, 0)] + [0])
            self.close()
            raise RuntimeError(T("L_SCN_ERR_RATE", name, high / 1e6))
        self.dev.setSampleRate(rx, 0, self.rate)
        try:
            self.dev.setGainMode(rx, 0, False)
        except Exception:
            pass                      # no AGC on this receiver
        r = self.dev.getGainRange(rx, 0)
        self.gain_range = (r.minimum(), r.maximum())
        self.dev.setGain(rx, 0, min(max(gain_db, r.minimum()), r.maximum()))
        self.gain = round(self.dev.getGain(rx, 0), 1)
        self.segs = [(max(r.minimum(), HF_LOW), r.maximum()) for r in self.dev.getFrequencyRange(rx, 0)
                     if r.maximum() > HF_LOW]
        self.tuner, self.direct = None, 0
        self.hf = any(a < 24e6 for a, _ in self.segs)
        self.stream = self.dev.setupStream(rx, S.SOAPY_SDR_CF32)
        self.active = False

    @staticmethod
    def pick_rate(rates, ranges):
        """2.4 MS/s when the receiver does it, else the lowest rate above it (the hop plan needs ±1.2 MHz);
        None if it cannot reach 2.4 MS/s."""
        above = [float(x) for x in rates if x >= FS]
        for r in ranges:
            if r.minimum() <= FS <= r.maximum():
                return FS
            if r.minimum() > FS:
                above.append(r.minimum())
        if FS in above:
            return FS
        return min(above) if above else None

    def coverage(self):
        return list(self.segs)

    def tune(self, hz):
        if self.active:
            self.dev.deactivateStream(self.stream)
            self.active = False
        self.dev.setFrequency(self.S.SOAPY_SDR_RX, 0, hz)
        self.read(int(self.rate * 0.03), None)   # the PLL settles: drop 30 ms

    def start_stream(self):
        pass

    def stop_stream(self):
        pass

    def read(self, n_samples, stop):
        """n_samples complex samples, or None if stop is set meanwhile."""
        S = self.S
        if not self.active:
            self.dev.activateStream(self.stream)
            self.active = True
        out = np.empty(n_samples, np.complex64)
        got, fails = 0, 0
        while got < n_samples:
            if stop is not None and stop.is_set():
                return None
            sr = self.dev.readStream(self.stream, [out[got:]], n_samples - got, timeoutUs=500_000)
            if sr.ret > 0:
                got += sr.ret
                fails = 0
            elif sr.ret != S.SOAPY_SDR_OVERFLOW:     # an overflow only says samples were dropped: go on
                fails += 1
                if fails > 6:
                    raise RuntimeError(T("L_SCN_ERR_READ"))
        return out

    def close(self):
        if getattr(self, "stream", None) is not None:
            if self.active:
                self.dev.deactivateStream(self.stream)
            self.dev.closeStream(self.stream)
            self.stream = None
        if getattr(self, "dev", None) is not None:
            unmake = getattr(self.S.Device, "unmake", None)
            if unmake:
                unmake(self.dev)
            self.dev = None


def open_receiver(device, gain_db, async_ok=True, hf=None):
    """The receiver of a list_devices() entry, opened."""
    if device.get("backend") == "soapy":
        return SoapySdr(device["args"], gain_db)
    return RtlSdr(device["index"], gain_db, async_ok, hf)


def gqrx_input(device):
    """GQRX's (gr-osmosdr) device string for a list_devices() entry."""
    if device.get("backend") == "soapy":
        return "soapy=0," + ",".join("%s=%s" % kv for kv in sorted(device["args"].items()))
    return "rtl=%s" % device["index"]


# --- Detection -----------------------------------------------------------------------------------

def local_floor(p, block=128):
    """Noise floor bin by bin: median of blocks of block bins (FLOOR_HZ), interpolated. A narrow signal is a
    small part of its block; the roll-off of the dongle's filter lowers the edges of the capture, which a
    single median would count as "below the noise"."""
    n = len(p) // block
    if n < 2:
        return np.full(len(p), np.median(p))
    med = np.median(p[:n * block].reshape(n, block), axis=1)
    return np.interp(np.arange(len(p)), (np.arange(n) + 0.5) * block, med)


def longest_run(mask):
    best = cur = 0
    for v in mask:
        cur = cur + 1 if v else 0
        best = max(best, cur)
    return best


def fill_gaps(mask, gap):
    """Fills the holes of at most gap frames between two True: the pauses between words (SSB, no
    carrier) do not cut a transmission."""
    out = np.array(mask, bool)
    idx = np.flatnonzero(out)
    for a, b in zip(idx[:-1], idx[1:]):
        if 1 < b - a <= gap + 1:
            out[a:b] = True
    return out


def run_bounds(mask):
    """Start and end (excluded) of the longest run of True."""
    best, start, cur_start = (0, 0), None, None
    for i, v in enumerate(list(mask) + [False]):
        if v and cur_start is None:
            cur_start = i
        elif not v and cur_start is not None:
            if i - cur_start > best[1] - best[0]:
                best = (cur_start, i)
            cur_start = None
    return best


def lowpass(taps, cutoff, rate, stop_db=60):
    """Windowed-sinc low-pass FIR (Kaiser window, stop_db of rejection), unity gain at DC."""
    n = np.arange(taps) - (taps - 1) / 2
    h = np.sinc(2 * cutoff / rate * n) * np.kaiser(taps, 0.1102 * (stop_db - 8.7))
    return h / h.sum()


class Decimator:
    """FIR low-pass and keep one sample out of d, block after block (the filter's memory is carried over,
    so blocks fed in turn give exactly what the whole signal at once gives)."""

    def __init__(self, d, h):
        k = -(-len(h) // d)
        h = np.concatenate([h, np.zeros(k * d - len(h))])
        self.d, self.k = d, k
        # output m = sum over j of the input rows m-j (d samples each) times taps[j]: k small products
        self.taps = h.reshape(k, d)[:, ::-1].astype(np.complex64)
        self.hist = np.zeros((k - 1) * d, np.complex64)
        self.rest = np.zeros(0, np.complex64)

    def feed(self, x):
        if len(self.rest):
            x = np.concatenate([self.rest, x])
        m = len(x) // self.d
        self.rest = x[m * self.d:].copy()
        rows = np.concatenate([self.hist, x[:m * self.d]]).reshape(-1, self.d)
        k = self.k
        y = rows[k - 1:k - 1 + m] @ self.taps[0]
        for j in range(1, k):
            y += rows[k - 1 - j:k - 1 - j + m] @ self.taps[j]
        if k > 1:
            self.hist = rows[-(k - 1):].ravel().copy()
        return y


class Resampler:
    """Linear interpolation from a rate a little above the audio rate down to it, block after block."""

    def __init__(self, ratio):
        self.ratio = ratio        # input samples per output sample (> 1)
        self.pos = 0.0            # where the next output falls, in the buffer (prev + block)
        self.prev = None

    def feed(self, x):
        buf = np.concatenate([[self.prev], x]) if self.prev is not None else x
        if len(buf) < 2:
            return np.zeros(0, np.complex64)
        n = int((len(buf) - 1 - self.pos) // self.ratio) + 1 if self.pos <= len(buf) - 1 else 0
        p = self.pos + self.ratio * np.arange(n)
        i = np.minimum(p.astype(np.int64), len(buf) - 2)
        w = (p - i).astype(np.float32)
        y = (buf[i] * (1 - w) + buf[i + 1] * w).astype(np.complex64)
        self.pos += self.ratio * n - (len(buf) - 1)
        self.prev = buf[-1]
        return y


class Channel:
    """One narrow channel of the capture at baseband and at the audio rate: a mixer, then two decimating
    filters (2.4 MS/s → 96 kS/s → 16 kS/s, ±8 kHz kept). Fed block by block with no seam, at a fixed cost
    per block: an FFT of the whole capture did the same with a cost and a memory that grew with the
    capture (2.6 s of processing for 2.5 s of signal on a Raspberry Pi 4)."""

    MIX_ROW = 4800       # the oscillator is a fixed table times one rotation per row of this length

    def __init__(self, offset, rate=FS, out_rate=2 * AUDIO_HALF_BW):
        # total decimation d = d1 × d2, d2 small; a rate that is not a multiple of 16 kHz (Airspy: 2.5 MS/s)
        # ends a little above it and is resampled
        d = int(rate // out_rate)
        while not any(d % k == 0 for k in (6, 5, 4, 8, 3, 2)) and d > 2:
            d -= 1
        d2 = next((k for k in (6, 5, 4, 8, 3, 2) if d % k == 0 and d > k), 1)
        d1 = d // d2
        mid = rate / d1
        # first stage: wide transition (8 kHz → mid - 8 kHz), only what folds onto ±8 kHz matters;
        # second stage: 7 → 9 kHz, the edge of the audio band
        self.stages = [Decimator(d1, lowpass(int(3.7 * rate / (mid - out_rate)) | 1, mid / 2, rate))]
        if d2 > 1:
            self.stages.append(Decimator(d2, lowpass(int(3.7 * mid / 2000) | 1, out_rate / 2, mid)))
        if abs(rate / d - out_rate) > 1e-6 * out_rate:
            self.stages.append(Resampler(rate / d / out_rate))
        self.w = -2 * np.pi * offset / rate
        self.rot = np.exp(1j * self.w * np.arange(self.MIX_ROW)).astype(np.complex64)
        self.n = 0           # samples mixed so far: the oscillator's phase goes on from block to block

    def feed(self, x):
        n, row = len(x), self.MIX_ROW
        rows = -(-n // row)
        start = np.exp(1j * ((self.w * (self.n + row * np.arange(rows))) % (2 * np.pi))).astype(np.complex64)
        if n % row:
            x = np.concatenate([x, np.zeros(rows * row - n, np.complex64)])
        y = (x.reshape(rows, row) * self.rot * start[:, None]).ravel()[:n]
        self.n += n
        for st in self.stages:
            y = st.feed(y)
        return y


class Grid:
    """The spectrum's layout at a sample rate: an FFT whose bins stay ~1.17 kHz wide, and the detection's
    widths in bins. At 2.4 MS/s: 2048 bins, the values the detection was tuned with. Coarser bins would
    move the centroid of an SSB voice by several hundred Hz, and the carrier guessed from it."""

    _cache = {}

    def __init__(self, rate):
        self.rate = rate
        # the closest size made of factors 2, 3 and 5 (fast FFT): 2.5 MS/s → 2160, 3 MS/s → 2560
        want = rate / BIN_HZ
        sizes = [2 ** i * 3 ** j * 5 ** k for i in range(16) for j in range(6) for k in range(5)]
        self.nfft = min(sizes, key=lambda n: (abs(n - want), n))
        self.bin = rate / self.nfft
        self.win = np.hanning(self.nfft).astype(np.float32)
        self.smooth = max(1, int(round(SMOOTH_HZ / self.bin)))
        self.floor = max(2, int(round(FLOOR_HZ / self.bin)))
        self.sep = max(1, int(round(PEAK_SEP_HZ / self.bin)))

    @classmethod
    def of(cls, rate=FS):
        if rate not in cls._cache:
            cls._cache[rate] = cls(rate)
        return cls._cache[rate]

    def freqs(self, tuned):
        return tuned + (np.arange(self.nfft) - self.nfft // 2) * self.bin

    def smoothed(self, p):
        """p averaged over SMOOTH_HZ, bin by bin (rows of a 2-D p)."""
        kernel = np.ones(self.smooth) / self.smooth
        if p.ndim == 1:
            return np.convolve(p, kernel, mode="same")
        return np.apply_along_axis(lambda r: np.convolve(r, kernel, mode="same"), 1, p)


def frame_spectra(x, rate=FS):
    """Power spectrum (centred) of each FRAME_S frame of x, averaged over the frame's segments."""
    g = Grid.of(rate)
    n_frame = int(rate * FRAME_S)
    nf, segs = len(x) // n_frame, n_frame // g.nfft
    xx = x[:nf * n_frame].reshape(nf, n_frame)[:, :segs * g.nfft].reshape(nf, segs, g.nfft)
    F = np.fft.fft(xx * g.win, axis=2)
    return np.fft.fftshift((F.real ** 2 + F.imag ** 2).mean(axis=1), axes=1)


class Capture:
    """The samples of a listen, and what the analysis draws from them block by block: the spectrum of each
    frame and the channels already extracted. The progressive listen adds a block and analyses again:
    only the new block is processed."""

    CHANNEL_STEP = 100   # Hz: a signal's centre moves a little from one analysis to the next, its channel stays

    def __init__(self, tuned, rate=FS):
        self.tuned, self.rate = tuned, rate
        self.blocks, self.n = [], 0
        self.spectra, self._P = [], None
        self.pending = np.zeros(0, np.complex64)     # the start of an incomplete frame
        self.channels = {}

    @classmethod
    def of(cls, iq, tuned, rate=FS):
        cap = cls(tuned, rate)
        cap.add(iq)
        return cap

    def add(self, iq):
        self.blocks.append(iq)
        self.n += len(iq)
        x = np.concatenate([self.pending, iq]) if len(self.pending) else iq
        n_frame = int(self.rate * FRAME_S)
        nf = len(x) // n_frame
        if nf:
            self.spectra.append(frame_spectra(x[:nf * n_frame], self.rate))
            self._P = None
        self.pending = x[nf * n_frame:].copy()

    @property
    def P(self):
        """Spectrum of every complete frame (frames × bins)."""
        if self._P is None:
            self._P = np.concatenate(self.spectra) if self.spectra else \
                np.zeros((0, Grid.of(self.rate).nfft), np.float32)
            self.spectra = [self._P]
        return self._P

    @property
    def iq(self):
        """All the samples (the FM broadcast analysis works on the whole capture)."""
        if len(self.blocks) == 1:
            return self.blocks[0]
        return np.concatenate(self.blocks) if self.blocks else np.zeros(0, np.complex64)

    def channel(self, center):
        """The channel centred on center, at 16 kHz, from the start of the capture."""
        key = int(round((center - self.tuned) / self.CHANNEL_STEP))
        c = self.channels.get(key)
        if c is None:
            c = self.channels[key] = [Channel(key * self.CHANNEL_STEP, self.rate), [], 0]
        ch, out, fed = c
        for b in self.blocks[fed:]:
            out.append(ch.feed(b))
        c[2] = len(self.blocks)
        if len(out) != 1:
            out[:] = [np.concatenate(out) if out else np.zeros(0, np.complex64)]
        return out[0]


def voice_features(audio, rate):
    """(syllable/pause gap in dB, share of the 2-10 Hz modulation, share of the 300-3000 Hz energy,
    share of voiced frames)."""
    hop = int(rate * 0.02)
    n = len(audio) // hop
    if n < 40:
        return 0.0, 0.0, 0.0, 0.0
    frames = audio[:n * hop].reshape(n, hop) * np.hanning(hop)
    spec = np.abs(np.fft.rfft(frames, axis=1)) ** 2
    f = np.fft.rfftfreq(hop, 1 / rate)
    band = spec[:, (f >= 300) & (f <= 3000)].sum(axis=1)
    total = spec[:, f >= 100].sum(axis=1) + 1e-20
    band_ratio = float(band.sum() / total.sum())
    e = 10 * np.log10(band + 1e-20)
    dyn = float(np.percentile(e, 90) - np.percentile(e, 15))
    env = e - e.mean()
    mspec = np.abs(np.fft.rfft(env * np.hanning(n))) ** 2
    mf = np.fft.rfftfreq(n, 0.02)
    syll = mspec[(mf >= 2) & (mf <= 10)].sum()
    mod_ratio = float(syll / (mspec[(mf >= 0.5) & (mf <= 25)].sum() + 1e-20))
    return dyn, mod_ratio, band_ratio, voiced_ratio(audio, rate)


def voiced_ratio(audio, rate):
    """Share of the 40 ms frames (the loudest half) periodic between 80 and 400 Hz: normalised
    autocorrelation > 0.5 at a lag of 2.5 to 12.5 ms, the pitch of the voice."""
    hop = int(rate * 0.04)
    n = len(audio) // hop
    if n < 8:
        return 0.0
    fr = audio[:n * hop].reshape(n, hop)
    fr = fr - fr.mean(axis=1, keepdims=True)
    energy = (fr ** 2).sum(axis=1)
    fr = fr[energy > np.percentile(energy, 50)]
    ac = np.fft.irfft(np.abs(np.fft.rfft(fr, 2 * hop, axis=1)) ** 2, axis=1)[:, :hop]
    r = ac[:, int(rate / 400):int(rate / 80)].max(axis=1) / (ac[:, 0] + 1e-20)
    return float((r > 0.5).mean())


def demodulate(z, kind, rate):
    if kind == "fm":
        a = np.angle(z[1:] * np.conj(z[:-1]))
    elif kind == "am":
        a = np.abs(z)
    else:   # ssb: z is centred on the suppressed carrier, the real part gives the audio
        a = z.real
    a = a - a.mean()
    # Light de-emphasis (FM) / noise reduction: ~3.5 kHz low-pass by moving average
    k = max(1, int(rate / 7000))
    return np.convolve(a, np.ones(k) / k, mode="same").astype(np.float32)


class Detector:
    """Memory of a scan: continuous carriers seen at the previous passes."""

    def __init__(self, threshold_db=8.0):
        self.threshold = threshold_db
        self.continuous = {}     # 6.25 kHz key → number of passes where the signal was there the whole time
        self.ignored = set()
        self.quiet = {}          # 6.25 kHz key → pass until which the survey does not listen to this signal again
        self.rules = None        # FreqRules of the store: banned and whitelisted frequencies

    def whitelisted(self, freq):
        return self.rules is not None and self.rules.whitelisted(freq)

    def banned(self, freq):
        return self.rules is not None and self.rules.banned(freq)

    def is_quiet(self, freq, passes):
        k = int(round(freq / 6250))
        return any(self.quiet.get(j, -1) > passes for j in (k - 1, k, k + 1))

    def after_listen(self, signals, passes):
        """After a listen: what did not speak is muted for a few passes, longer if it was transmitting
        continuously; what spoke will be listened to again at the next survey."""
        for sig in signals:
            k = int(round(sig["freq"] / 6250))
            if sig["voice"]:
                self.quiet.pop(k, None)
            elif not sig.get("station"):
                n = QUIET_PASSES[2] if sig["continuous"] else \
                    QUIET_PASSES[1] if sig["occupancy"] >= CONT_OCCUPANCY else QUIET_PASSES[0]
                self.quiet[k] = passes + n

    def survey(self, iq, tuned, lo, hi, rate=FS):
        """Survey: narrow peaks above the threshold in [lo, hi] (mean spectrum of a short hop).
        Returns (spectrum for the display, [(frequency, dB above noise)])."""
        g = Grid.of(rate)
        n_frame = int(rate * FRAME_S)
        n_frames = max(1, len(iq) // n_frame)
        segs = len(iq) // g.nfft
        F = np.fft.fft(iq[:segs * g.nfft].reshape(segs, g.nfft) * g.win, axis=1)
        P = np.fft.fftshift(F.real ** 2 + F.imag ** 2, axes=1)
        Pmean = P.mean(axis=0)
        Pmax = P.reshape(n_frames, -1, g.nfft).mean(axis=1).max(axis=0) if segs % n_frames == 0 else Pmean
        freqs = g.freqs(tuned)
        dc = np.abs(freqs - tuned) < DC_HZ
        keep = (freqs >= lo) & (freqs <= hi)
        clean = Pmean.copy()
        clean[dc] = np.median(Pmean[~dc])
        floor = local_floor(clean, g.floor)
        S = 10 * np.log10(g.smoothed(np.maximum(Pmean, Pmax)) / floor + 1e-12)
        S[dc] = 0.0
        Sk, fk = S[keep], freqs[keep]
        cands, taken = [], np.zeros(len(fk), bool)
        for k in np.argsort(-Sk):
            if Sk[k] < self.threshold:
                break
            if taken[max(0, k - 5):k + 6].any():
                continue
            a = b = k
            while a > 0 and Sk[a - 1] > Sk[k] - 10:
                a -= 1
            while b < len(fk) - 1 and Sk[b + 1] > Sk[k] - 10:
                b += 1
            taken[a:b + 1] = True
            if (b - a + 1) * g.bin <= MAX_WIDTH_HZ:      # wide signals are not conversations
                cands.append((float(fk[k]), float(Sk[k])))
        mean = 10 * np.log10(g.smoothed(Pmean) / floor + 1e-12)
        mean[dc] = 0.0
        disp = self._display(fk, mean[keep][None, :], np.array([True]))
        disp["peak"] = self._display(fk, Sk[None, :], np.array([True]))["mean"]
        return disp, sorted(cands)

    def analyze(self, iq, tuned, lo, hi, band, rate=FS):
        """Returns (spectrum for the display, list of signals) for the window [lo, hi]. iq: the samples, or
        the Capture of a progressive listen (what earlier analyses computed is reused)."""
        cap = iq if isinstance(iq, Capture) else Capture.of(iq, tuned, rate)
        g = Grid.of(cap.rate)
        P = cap.P
        n_frames = len(P)
        freqs = g.freqs(tuned)
        if band.mode == "WFM":
            return self._stations(cap.iq, tuned, lo, hi, P, freqs, cap.rate)
        keep = (freqs >= lo) & (freqs <= hi)
        P, freqs = P[:, keep], freqs[keep]
        Ps = g.smoothed(P)
        floor = np.median(P, axis=1, keepdims=True)
        S = 10 * np.log10(Ps / floor + 1e-12)
        on = S > self.threshold
        good = on.mean(axis=1) < BROADBAND_FRAC        # frames without broadband interference
        if good.sum() < max(3, n_frames // 3):
            return self._display(freqs, S, good), []
        on_good = on & good[:, None]
        occupancy = on_good[good].mean(axis=0)
        Smax = np.where(good[:, None], S, -50).max(axis=0)

        min_frames = int(MIN_TX_S / FRAME_S)
        half = g.sep
        signals = []
        order = np.argsort(-Smax)
        taken = np.zeros(len(freqs), bool)
        for k in order:
            if Smax[k] < self.threshold:
                break
            if taken[max(0, k - half):k + half + 1].any():
                continue
            taken[k] = True
            tx = fill_gaps(on_good[:, k], int(HANG_S / FRAME_S))
            tx_s = longest_run(tx) * FRAME_S
            white = self.whitelisted(freqs[k])    # whitelisted: captured as soon as it is above the threshold
            if tx_s < MIN_TX_S - 1e-9 and not white:
                continue      # pulse, data burst, brief interference
            # Width at -10 dB from the peak: a voice channel is narrower than 30 kHz
            lvl = Smax[k] - 10
            a = k
            while a > 0 and Smax[a - 1] > lvl:
                a -= 1
            b = k
            while b < len(freqs) - 1 and Smax[b + 1] > lvl:
                b += 1
            taken[a:b + 1] = True
            lin = 10 ** (Smax[a:b + 1] / 10)
            centroid = float((freqs[a:b + 1] * lin).sum() / lin.sum())
            width = (b - a + 1) * g.bin
            if width > MAX_WIDTH_HZ and not white:
                sig = {"freq": centroid, "snr": float(Smax[k]), "occupancy": float(occupancy[k]),
                       "tx_s": tx_s, "width": width,
                       "voice": False, "continuous": False, "score": 0.0, "demod": "", "mode": band.mode,
                       "reason": T("L_SCN_REASON_WIDE", width / 1000)}
                self._capture(cap, centroid, "fm", tx, sig)
                signals.append(sig)
                continue
            key = int(round(centroid / 6250))
            sig = {"freq": centroid, "snr": float(Smax[k]), "occupancy": float(occupancy[k]),
                   "tx_s": tx_s, "width": width,
                   "voice": False, "continuous": key in self.ignored and not white, "score": 0.0, "demod": "",
                   "mode": band.mode, "reason": T("L_SCN_REASON_CONTINUOUS")}
            signals.append(sig)
            if sig["continuous"]:
                self._capture(cap, centroid, "am" if band.mode == "AM" else "fm", tx, sig)
            else:
                self._voice(cap, tx, band, sig)
            if white and not sig["voice"]:
                # a false positive for the user: captured (and recorded) like speech
                sig.update(voice=True, whitelisted=True, reason=None, freq=sig.get("center", sig["freq"]))
            sig["key"] = key
        return self._display(freqs, S, good), signals

    def track(self, signals):
        """Once per listen, after its last analysis. Continuous carrier: present during the whole listen at
        CONT_VISITS listens in a row, WITHOUT speech (a long exchange on a repeater also fills the whole
        listen, several times in a row)."""
        for sig in signals:
            key = sig.get("key")
            if key is None:
                continue
            if sig["voice"] or sig["occupancy"] < 0.5:
                self.continuous.pop(key, None)
                self.ignored.discard(key)
            elif sig["occupancy"] >= CONT_OCCUPANCY:
                self.continuous[key] = self.continuous.get(key, 0) + 1
                if self.continuous[key] >= CONT_VISITS:
                    self.ignored.add(key)
            else:
                self.continuous.pop(key, None)

    def _voice(self, cap, on_frames, band, sig):
        """Demodulates the signal in every plausible way for the range, keeps the most "speech-like"."""
        f0, f1 = run_bounds(on_frames)
        rate = 2 * AUDIO_HALF_BW
        tries = [("fm", sig["freq"], "NFM"), ("am", sig["freq"], "AM")]
        if band.mode in ("USB", "LSB"):
            # SSB speech: ~300-2700 Hz on one side of the suppressed carrier, which GQRX tunes to.
            # FM and AM are still tried: 10 m and 6 m also have FM segments.
            carrier = sig["freq"] - 1500 if band.mode == "USB" else sig["freq"] + 1500
            tries.insert(0, ("ssb", carrier, band.mode))
        t0, t1 = int(f0 * FRAME_S * rate), int(f1 * FRAME_S * rate)
        best = None
        for kind, center, mode in tries:
            z = cap.channel(center)[t0:t1]
            feats = voice_features(demodulate(z, kind, rate), rate)
            dyn, mod, bandr, voiced = feats
            score = min(dyn / VOICE_DYN_DB, mod / VOICE_MOD_RATIO, bandr / VOICE_BAND_RATIO,
                        voiced / VOICE_PITCH_RATIO)
            if best is None or score > best[0]:
                best = (score, kind, center, mode, feats)
        sig["score"], kind, center, sig["mode"], sig["features"] = best
        sig["demod"] = kind
        sig["voice"] = best[0] >= 1.0
        sig["peak"], sig["center"] = sig["freq"], center   # the energy / the SSB carrier, 1.5 kHz beside it
        self._capture(cap, center, kind, on_frames, sig)
        if not sig["voice"]:
            sig["reason"] = T("L_SCN_REASON_NO_VOICE", best[0])
            return
        sig["freq"] = center
        sig["reason"] = None

    @staticmethod
    def _capture(cap, center, kind, on_frames, sig):
        """The audio of the whole capture, silent outside the transmission (the FM noise between two
        stretches of speech would cover everything), to play back what triggered the detection."""
        rate = 2 * AUDIO_HALF_BW
        audio = demodulate(cap.channel(center), kind, rate)
        step = int(FRAME_S * rate)
        gate = np.repeat(on_frames, step)[:len(audio)]
        audio = audio[:len(gate)]
        peak = np.abs(audio * gate).max()
        sig["gain"] = 0.9 / peak if peak > 0 else 1.0      # the recording that follows keeps the same level
        sig["audio"] = audio * gate * sig["gain"]
        # without the squelch, the recording starts with the capture as heard, pauses included, from the
        # first transmission to the end of the last one
        on = np.flatnonzero(on_frames)
        sig["audio_open"] = (audio[on[0] * step:(on[-1] + 1) * step] if len(on) else audio) * sig["gain"]

    def _stations(self, iq, tuned, lo, hi, P, freqs, rate=FS):
        """FM radio stations: ±75 kHz channels on the 100 kHz raster, above the threshold during the whole
        listen, stronger than their neighbours at ±100 kHz and occupied over their whole width (not a line)."""
        P = P.copy()
        dc = np.flatnonzero(np.abs(freqs - tuned) < DC_HZ)
        P[:, dc] = P[:, dc.max() + 1][:, None]           # the DC spike can fall in a station at the edge
        # a station at the edge of the window spills over: keep what the capture sees beyond it
        usable = (freqs >= lo - FM_RASTER - FM_HALF_BW) & (freqs <= hi + FM_RASTER)
        P, freqs = P[:, usable], freqs[usable]
        floor = np.percentile(P, 20, axis=1, keepdims=True)   # the band is full: the noise is at the bottom
        rel = P / floor
        # the raster spills over by one channel on each side: a station centred just outside the window must
        # not pass its flank off as a station (it is counted in the neighbouring window)
        grid = np.arange(np.ceil((lo - FM_RASTER) / FM_RASTER) * FM_RASTER, hi + FM_RASTER + 1, FM_RASTER)
        chan, fill = [], []
        for g in grid:
            m = np.abs(freqs - g) <= FM_HALF_BW
            chan.append(10 * np.log10(rel[:, m].mean(axis=1)))        # channel power, frame by frame
            fill.append(float((10 * np.log10(rel[:, m].mean(axis=0)) > self.threshold / 2).mean()))
        chan = np.array(chan) if len(grid) else np.zeros((0, P.shape[0]))
        snr = chan.mean(axis=1) if len(grid) else np.zeros(0)
        signals, X = [], None
        for i, g in enumerate(grid):
            if not lo <= g < hi:
                continue
            near = [j for j in range(len(grid)) if 0 < abs(grid[j] - g) <= FM_RASTER]
            occ = float((chan[i] > self.threshold).mean())
            if snr[i] < self.threshold or occ < FM_MIN_OCCUPANCY or fill[i] < 0.5:
                continue
            if any(snr[j] > snr[i] or (snr[j] == snr[i] and j < i) for j in near):
                continue   # the neighbouring channel is the centre of the station
            sig = {"freq": float(g), "snr": float(snr[i]), "occupancy": occ, "tx_s": len(iq) / rate,
                   "width": 2 * FM_HALF_BW, "voice": False, "station": True, "continuous": False,
                   "score": 0.0, "demod": "wfm", "mode": "WFM", "reason": None}
            if X is None:
                X = np.fft.fft(iq)
            sig["audio"] = self._wfm_audio(X, len(iq), tuned, g, rate)
            signals.append(sig)
        keep = (freqs >= lo) & (freqs <= hi)
        S = 10 * np.log10(Grid.of(rate).smoothed(rel[:, keep]))
        return self._display(freqs[keep], S, np.ones(len(S), bool)), signals

    @staticmethod
    def _wfm_audio(X, n, tuned, f, fs=FS, rate=2 * AUDIO_HALF_BW):
        """Mono excerpt of the station: FM demodulation over ±100 kHz, 50 µs de-emphasis, audio at 16 kHz."""
        df = fs / n
        c, half = int(round((f - tuned) / df)), int(100_000 / df)
        z = np.fft.ifft(np.fft.ifftshift(X[np.arange(c - half, c + half) % n]))
        a = np.angle(z[1:] * np.conj(z[:-1]))
        A = np.fft.fftshift(np.fft.fft(a - a.mean()))
        fa = (np.arange(len(a)) - len(a) // 2) * (2 * half * df) / len(a)
        A = A / (1 + 2j * np.pi * fa * 50e-6)
        m = len(a) // 2
        k = int(len(a) * rate / (2 * half * df)) // 2
        audio = np.fft.ifft(np.fft.ifftshift(A[m - k:m + k])).real
        peak = np.abs(audio).max()
        return (audio / peak * 0.9 if peak > 0 else audio).astype(np.float32)

    @staticmethod
    def _display(freqs, S, good):
        rows = S[good] if good.any() else S
        mean = rows.mean(axis=0)
        peak = rows.max(axis=0)
        step = max(1, len(freqs) // 600)
        n = len(freqs) // step * step
        return {"freqs": freqs[:n].reshape(-1, step).mean(axis=1),
                "mean": mean[:n].reshape(-1, step).mean(axis=1),
                "peak": peak[:n].reshape(-1, step).max(axis=1)}


# --- History (SQLite) ----------------------------------------------------------------------------

class Store:
    def __init__(self, path=DB_PATH):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        self.path = path
        self.lock = threading.Lock()
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS scans (id INTEGER PRIMARY KEY, started REAL, ended REAL,
                bands TEXT, passes INTEGER DEFAULT 0, windows INTEGER DEFAULT 0, error TEXT);
            CREATE TABLE IF NOT EXISTS detections (id INTEGER PRIMARY KEY, scan_id INTEGER, freq REAL,
                mode TEXT, label TEXT, first_seen REAL, last_seen REAL, hits INTEGER, snr REAL, score REAL);
            CREATE INDEX IF NOT EXISTS det_scan ON detections(scan_id);
            CREATE TABLE IF NOT EXISTS freq_rules (key INTEGER PRIMARY KEY, freq REAL, label TEXT, mode TEXT,
                parasite INTEGER DEFAULT 0, banned REAL, whitelisted REAL, last_seen REAL, reason TEXT, audio TEXT);
        """)
        cols = {r[1] for r in self.db.execute("PRAGMA table_info(detections)")}
        for col, decl in (("kind", "TEXT DEFAULT 'voice'"), ("reason", "TEXT"), ("audio", "TEXT"),
                          ("params", "TEXT"), ("recording", "TEXT"), ("rec_s", "REAL"), ("device", "TEXT")):
            if col not in cols:
                self.db.execute("ALTER TABLE detections ADD COLUMN %s %s" % (col, decl))
        # Scan interrupted abruptly (machine switched off...): close it at its last detection
        self.db.execute("UPDATE scans SET ended = COALESCE((SELECT MAX(last_seen) FROM detections "
                        "WHERE scan_id = scans.id), started) WHERE ended IS NULL")
        # Transcripts: one per detection (of its recording, else of its capture), a queue of pending ones,
        # and a full-text index (FTS5 is in the SQLite of every distribution checked; LIKE otherwise)
        self.db.execute("CREATE TABLE IF NOT EXISTS transcripts (detection_id INTEGER PRIMARY KEY, status TEXT, "
                        "lang_request TEXT, text TEXT, language TEXT, engine TEXT, error TEXT, requested REAL, "
                        "done REAL)")
        self.db.execute("UPDATE transcripts SET status = 'pending' WHERE status = 'running'")   # killed meanwhile
        try:
            self.db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS transcripts_fts USING fts5(text, "
                            "tokenize = 'unicode61 remove_diacritics 2')")
            self.fts = True
        except sqlite3.OperationalError:
            self.fts = False
        self.db.commit()
        self.rules = FreqRules(self)

    def q(self, sql, args=(), commit=False):
        with self.lock:
            cur = self.db.execute(sql, args)
            if commit:
                self.db.commit()
            return cur.fetchall() if not commit else cur.lastrowid

    def start_scan(self, bands):
        return self.q("INSERT INTO scans (started, bands) VALUES (?, ?)",
                      (time.time(), "   ".join(b.label for b in bands)), True)

    def end_scan(self, scan_id, passes, windows, error=None):
        self.q("UPDATE scans SET ended = ?, passes = ?, windows = ?, error = ? WHERE id = ?",
               (time.time(), passes, windows, error, scan_id), True)
        NTFY_QUEUE.flush()       # no more replies can join this scan's captures: their notifications go now

    def progress(self, scan_id, passes, windows):
        self.q("UPDATE scans SET passes = ?, windows = ? WHERE id = ?", (passes, windows, scan_id), True)

    def hit(self, scan_id, sig, band, now, device=None):
        """Signal kept: speech (episode extended as long as it is heard within 2 min) or interference (one
        row per frequency and per scan), per receiver (the statistics compare them). Returns (id, new_row)."""
        kind = "voice" if sig["voice"] else "station" if sig.get("station") else "parasite"
        since = now - ACTIVE_HOLD_S if sig["voice"] else 0      # stations and interference: one row per scan
        rows = self.q("SELECT id, freq, hits FROM detections WHERE scan_id = ? AND kind = ? AND last_seen > ? "
                      "AND ABS(freq - ?) < ? AND COALESCE(device, '') = ? ORDER BY last_seen DESC LIMIT 1",
                      (scan_id, kind, since, sig["freq"], MERGE_HZ, device or ""))
        if rows:
            did, freq, hits = rows[0]
            # refined frequency: average weighted by the number of occurrences
            freq = (freq * hits + sig["freq"]) / (hits + 1)
            self.q("UPDATE detections SET last_seen = ?, hits = hits + 1, freq = ?, snr = MAX(snr, ?), "
                   "score = MAX(score, ?), reason = ? WHERE id = ?",
                   (now, freq, sig["snr"], sig["score"], sig.get("reason"), did), True)
            return did, False
        # params: settings and measurements of the capture that created the row (the one of the audio clip)
        did = self.q("INSERT INTO detections (scan_id, freq, mode, label, first_seen, last_seen, hits, snr, score, "
                     "kind, reason, params, device) VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?, ?)",
                     (scan_id, sig["freq"], sig["mode"], band.label, now, now, sig["snr"], sig["score"], kind,
                      sig.get("reason"), json.dumps(sig.get("params")), device), True)
        return did, True

    def voice_count(self, freq):
        """Speech conversations heard on freq's channel (6.25 kHz key, ±1 key), over the whole history. Rows
        less than ACTIVE_HOLD_S apart are one conversation: rows merge per receiver only, and two receivers
        can take turns on a channel (one records, the other takes the hop next and hears the reply)."""
        n, end = 0, None
        for first, last in self.q("SELECT first_seen, last_seen FROM detections WHERE kind = 'voice' "
                                  "AND ABS(freq - ?) < ? ORDER BY first_seen", (freq, 1.5 * 6250)):
            if end is None or first - end > ACTIVE_HOLD_S:
                n += 1
            end = last if end is None else max(end, last)
        return n

    def last_voice(self, freq):
        """(last_seen, recording, audio) of the last speech conversation on freq's channel, else None."""
        rows = self.q("SELECT last_seen, recording, audio FROM detections WHERE kind = 'voice' AND ABS(freq - ?) < ? "
                      "ORDER BY last_seen DESC LIMIT 1", (freq, 1.5 * 6250))
        return rows[0] if rows else None

    def save_clip(self, did, audio, rate=2 * AUDIO_HALF_BW):
        """Writes the capture of the detection did; returns its path."""
        os.makedirs(CLIPS_DIR, exist_ok=True)
        path = os.path.join(CLIPS_DIR, "%d.wav" % did)
        write_wav(path, audio, rate)
        self.q("UPDATE detections SET audio = ? WHERE id = ?", (path, did), True)
        return path

    def purge(self, days):
        """Deletes the captures and recordings of the detections last heard more than days days ago (0:
        kept for good). The rows stay (history, statistics, transcripts). Returns the number of files
        deleted. Run once at start: no thread watching the files' age."""
        if days <= 0:
            return 0
        rows = self.q("SELECT id, audio, recording FROM detections WHERE last_seen < ? AND "
                      "(audio IS NOT NULL OR recording IS NOT NULL)", (time.time() - days * 86400,))
        gone, dids, clips = 0, [], []
        for did, audio, recording in rows:
            raw = raw_recording(recording)
            for path in (audio, recording, raw if raw != recording else None):
                try:
                    if path:
                        os.remove(path)
                        gone += 1
                except FileNotFoundError:
                    pass
                except OSError:
                    break              # kept (permissions...): its path stays, it is tried again next time
            else:
                dids.append((did,))
                clips.append((audio,))
        with self.lock:
            self.db.executemany("UPDATE detections SET audio = NULL, recording = NULL WHERE id = ?", dids)
            self.db.executemany("UPDATE freq_rules SET audio = NULL WHERE audio = ?", clips)
            self.db.executemany("DELETE FROM transcripts WHERE detection_id = ? AND status = 'pending'", dids)
            self.db.commit()
        return gone

    def save_recording(self, did, path, seconds):
        self.q("UPDATE detections SET recording = ?, rec_s = ? WHERE id = ?", (path, seconds, did), True)

    def request_transcript(self, did, lang=None):
        """Queues the transcription of detection did (lang: None = detected)."""
        self.q("INSERT INTO transcripts (detection_id, status, lang_request, requested) VALUES (?, 'pending', ?, ?) "
               "ON CONFLICT(detection_id) DO UPDATE SET status = 'pending', lang_request = excluded.lang_request, "
               "requested = excluded.requested, error = NULL", (did, lang, time.time()), True)

    def next_transcript(self):
        """(detection id, language asked, audio file) of the oldest pending transcription, marked running."""
        with self.lock:
            row = self.db.execute("SELECT t.detection_id, t.lang_request, COALESCE(d.recording, d.audio) FROM "
                                  "transcripts t JOIN detections d ON d.id = t.detection_id WHERE t.status = "
                                  "'pending' ORDER BY t.requested LIMIT 1").fetchone()
            if row:
                self.db.execute("UPDATE transcripts SET status = 'running' WHERE detection_id = ?", (row[0],))
                self.db.commit()
            return row

    def save_transcript(self, did, status, text=None, language=None, engine=None, error=None):
        self.q("UPDATE transcripts SET status = ?, text = ?, language = ?, engine = ?, error = ?, done = ? "
               "WHERE detection_id = ?", (status, text, language, engine, error, time.time(), did), True)
        if self.fts:
            self.q("DELETE FROM transcripts_fts WHERE rowid = ?", (did,), True)
            if text:
                self.q("INSERT INTO transcripts_fts (rowid, text) VALUES (?, ?)", (did, text), True)

    def search_transcripts(self, words):
        """Detection ids whose transcript has every word (prefixes: "avia" finds "aviation")."""
        words = [w for w in re.findall(r"\w+", words) if w]
        if not words:
            return None
        if self.fts:
            query = " ".join('"%s"*' % w for w in words)
            return {r[0] for r in self.q("SELECT rowid FROM transcripts_fts WHERE transcripts_fts MATCH ?", (query,))}
        where = " AND ".join("text LIKE ?" for _ in words)
        return {r[0] for r in self.q("SELECT detection_id FROM transcripts WHERE " + where,
                                     ["%%%s%%" % w for w in words])}


class FreqRules:
    """What is decided about a frequency, from one scan to the next (6.25 kHz key, ±1 key matches):
    banned after BAN_PARASITE listens in a row without speech (the survey never listens to it again),
    whitelisted by the user (never banned nor muted, captured as soon as it is above the threshold)."""

    def __init__(self, store):
        self.store = store
        self.lock = threading.Lock()
        self.rows = {k: {"parasite": p or 0, "banned": b, "whitelisted": w}
                     for k, p, b, w in store.q("SELECT key, parasite, banned, whitelisted FROM freq_rules")}

    @staticmethod
    def key(freq):
        return fav_key(freq)

    def _near(self, freq):
        k = self.key(freq)
        return next((j for j in (k, k - 1, k + 1) if j in self.rows), k)

    def _is(self, freq, field):
        with self.lock:
            return bool(self.rows.get(self._near(freq), {}).get(field))

    def banned(self, freq):
        return self._is(freq, "banned")

    def whitelisted(self, freq):
        return self._is(freq, "whitelisted")

    def _save(self, k, freq, band, row, reason=None, audio=None):
        self.store.q("INSERT INTO freq_rules (key, freq, label, mode, parasite, banned, whitelisted, last_seen, "
                     "reason, audio) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(key) DO UPDATE SET "
                     "freq = excluded.freq, label = COALESCE(excluded.label, label), "
                     "mode = COALESCE(excluded.mode, mode), parasite = excluded.parasite, banned = excluded.banned, "
                     "whitelisted = excluded.whitelisted, last_seen = excluded.last_seen, "
                     "reason = COALESCE(excluded.reason, reason), audio = COALESCE(excluded.audio, audio)",
                     (k, freq, band[0] if band else None, band[1] if band else None, row["parasite"], row["banned"],
                      row["whitelisted"], time.time(), reason, audio), True)

    def parasite(self, sig, band, audio=None, auto_ban=True):
        """A listen without speech at this frequency; True if it bans it. auto_ban (the setting,
        passed in like auto_favorite's settings): the threshold is still counted and persisted,
        but the ban is not applied while it is off."""
        with self.lock:
            k = self._near(sig["freq"])
            row = self.rows.setdefault(k, {"parasite": 0, "banned": None, "whitelisted": None})
            if row["whitelisted"]:
                return False
            row["parasite"] += 1
            ban = auto_ban and row["parasite"] >= BAN_PARASITE and not row["banned"]
            if ban:
                row["banned"] = time.time()
            row = dict(row)
        self._save(k, sig["freq"], (band.label or band.section, sig["mode"]), row, sig.get("reason"), audio)
        return ban

    def voice(self, freq):
        """Speech heard: the count of listens without speech starts again."""
        with self.lock:
            k = self._near(freq)
            row = self.rows.get(k)
            if not row or not row["parasite"] or row["banned"]:
                return
            row["parasite"] = 0
        self.store.q("UPDATE freq_rules SET parasite = 0 WHERE key = ?", (k,), True)

    def set_whitelisted(self, freq, on, label=None, mode=None):
        """Whitelists (and unbans) or removes from the whitelist; the count starts again either way."""
        with self.lock:
            k = self._near(freq)
            row = self.rows.setdefault(k, {"parasite": 0, "banned": None, "whitelisted": None})
            row.update(parasite=0, banned=None, whitelisted=time.time() if on else None)
            row = dict(row)
        self._save(k, freq, (label, mode) if label or mode else None, row)

    def ban(self, freq, label=None, mode=None, reason=None, audio=None):
        """Banned by the user (speech the test let through: data, a beacon...): never listened to again,
        off the whitelist. Unbanned from the Interference tab."""
        with self.lock:
            k = self._near(freq)
            row = self.rows.setdefault(k, {"parasite": 0, "banned": None, "whitelisted": None})
            row.update(parasite=max(row["parasite"], BAN_PARASITE), banned=time.time(), whitelisted=None)
            row = dict(row)
        self._save(k, freq, (label, mode), row, reason, audio)

    def forget(self, freq):
        """Unbans: the frequency is listened to again, its count starts from zero."""
        with self.lock:
            k = self._near(freq)
            self.rows.pop(k, None)
        self.store.q("DELETE FROM freq_rules WHERE key = ?", (k,), True)

    def clear_all_parasites(self):
        """Clears the whole interference list (banned and whitelisted)."""
        with self.lock:
            self.store.q("DELETE FROM freq_rules", commit=True)
            self.rows.clear()


class Recording:
    """Long recording of one conversation: starts with the capture that detected the speech, goes on
    while the channel transmits, ends after RECORD_SILENCE_S without a transmission. The pauses are kept,
    the final silence is not. One file per detection: a conversation heard again later (the same
    detection row, within ACTIVE_HOLD_S) is appended to it."""

    RATE = 2 * AUDIO_HALF_BW

    def __init__(self, store, sig, threshold):
        self.store, self.did, self.threshold = store, sig["id"], threshold
        NTFY_QUEUE.started(self.did)
        self.freq, self.kind = sig.get("center", sig["freq"]), sig["demod"] or "fm"
        self.peak, self.gain = sig.get("peak", sig["freq"]), sig.get("gain", 1.0)
        self.silent_s, self.live = 0.0, True
        self.squelch = recording_conf()[1]
        self.pending = []           # the pause since the last transmission: written if one follows, dropped
                                    # otherwise (zeros with the squelch, the audio as heard without it)
        os.makedirs(RECORDINGS_DIR, exist_ok=True)
        base = os.path.join(RECORDINGS_DIR, "%d" % self.did)
        self.path, self.raw = base + "_clean.wav", base + "_raw.wav"     # the row points to the clean one
        self.legacy = base + ".wav"                                       # a recording made before the clean copy
        self.parts = (base + "_raw.part.wav", base + "_clean.part.wav")
        self.writers = []
        for part in self.parts:
            w = wave.open(part, "wb")
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(self.RATE)
            self.writers.append(w)
        self.clean = CleanFilter(self.RATE, self.kind == "fm")
        self.frames = 0
        self.channel, self.last = None, None
        start = sig.get("audio_open")
        self.write(np.trim_zeros(sig["audio"], "b") if self.squelch or start is None else start)

    def write(self, audio):
        for block in self.pending + [audio]:
            self.writers[0].writeframes(pcm16(block))
            self.writers[1].writeframes(pcm16(self.clean.feed(block)))
            self.frames += len(block)
        self.pending = []

    def feed(self, iq, tuned, freqs, P, floor, rate=FS):
        """One block: iq its samples, P its spectrum frame by frame, floor the noise of each frame."""
        on = 10 * np.log10(P[:, np.abs(freqs - self.peak) <= RECORD_CHAN_HZ].mean(axis=1) / floor + 1e-12) \
            > self.threshold
        on = fill_gaps(on, int(HANG_S / FRAME_S))
        if self.channel is None:
            self.channel = Channel(self.freq - tuned, rate)
        z = self.channel.feed(iq)
        if self.kind == "fm" and len(z):
            # FM compares each sample with the previous one: the last one of the previous block
            z, self.last = (np.concatenate([[self.last], z]) if self.last is not None else z), z[-1]
        audio = demodulate(z, self.kind, self.RATE)
        step = int(FRAME_S * self.RATE)
        audio = np.resize(audio, len(on) * step) * self.gain
        for i, active in enumerate(on):
            if active:
                self.silent_s = 0.0
                self.write(audio[i * step:(i + 1) * step])
            else:
                self.silent_s += FRAME_S
                self.pending.append(np.zeros(step) if self.squelch else audio[i * step:(i + 1) * step])
                if self.silent_s >= RECORD_SILENCE_S:
                    self.live = False
                    break

    @property
    def seconds(self):
        return self.frames / self.RATE

    def close(self):
        self.live = False
        if not self.squelch and self.pending:     # the end of the last word, if it was under the threshold
            tail = np.concatenate(self.pending)[:int(REC_TAIL_S * self.RATE)]
            self.pending = []
            self.write(tail)
        self.writers[1].writeframes(pcm16(self.clean.flush()))
        for w in self.writers:
            w.close()
        if os.path.exists(self.legacy) and not os.path.exists(self.raw):
            # heard again right after an update: the older file starts both (unfiltered, as it was)
            shutil.copyfile(self.legacy, self.path)
            os.replace(self.legacy, self.raw)
        for path, part in ((self.raw, self.parts[0]), (self.path, self.parts[1])):
            if os.path.exists(path):     # the same conversation, heard again: appended
                append_wav(path, part, REC_GAP_S, self.RATE)
            else:
                os.replace(part, path)
        with wave.open(self.path, "rb") as w:
            total = w.getnframes() / self.RATE
        self.store.save_recording(self.did, self.path, total)
        if transcription_conf().get("auto", True) and transcription_conf().get("engine", "off") != "off":
            self.store.request_transcript(self.did)
        NTFY_QUEUE.closed(self.store, self.did)     # sent once the conversation is over, not per part
        return total


# --- Scan loop -----------------------------------------------------------------------------------

# --- Transcription (after the recording, in the background) -------------------------------------

TRANSCRIBE_LANGS = ("en", "fr", "de", "es", "it", "pt", "nl", "pl", "ru", "uk", "cs", "ro", "tr", "ar", "ja", "zh")
# OpenAI-compatible transcription APIs (POST <url>/audio/transcriptions): url and model to start from,
# both editable. Claude (Anthropic) does not take audio: not an option.
API_PRESETS = (("custom", "", ""), ("ollama", "http://localhost:11434/v1", "whisper"),
               ("openai", "https://api.openai.com/v1", "whisper-1"),
               ("scaleway", "https://api.scaleway.ai/v1", "whisper-large-v3"),
               ("mistral", "https://api.mistral.ai/v1", "voxtral-mini-latest"),
               ("groq", "https://api.groq.com/openai/v1", "whisper-large-v3-turbo"))
WHISPER_BINARIES = ("whisper-cli", "whisper-cpp", "whisper.cpp", "whisper-cpp-cli")
# The whisper.cpp models the Settings tab installs (multilingual, compressed: a third of the size, almost the
# same accuracy): name, file, size in MB
WHISPER_MODELS = (("tiny", "ggml-tiny-q5_1.bin", 32), ("base", "ggml-base-q5_1.bin", 60),
                  ("small", "ggml-small-q5_1.bin", 190), ("medium", "ggml-medium-q5_0.bin", 539),
                  ("large-v3-turbo", "ggml-large-v3-turbo-q5_0.bin", 574), ("large-v3", "ggml-large-v3-q5_0.bin", 1081))
WHISPER_DEFAULT = "base"
MODELS_DIR = os.path.join(DATA_DIR, "models")
MODEL_URL = "https://huggingface.co/ggerganov/whisper.cpp/resolve/main/%s"
TRANSCRIBE_MIN_S = 1.0     # shorter: Whisper invents more than it hears
# What Whisper writes on noise or silence (the subtitles of its training data): such a transcript is empty
HALLUCINATIONS = ("thank you for watching", "thanks for watching", "subtitles by the amara.org community",
                  "sous-titres réalisés par la communauté d'amara.org", "merci d'avoir regardé",
                  "sous-titrage st' 501", "untertitel im auftrag des zdf", "untertitel der amara.org-community",
                  "subtítulos realizados por la comunidad de amara.org", "gracias por ver el video",
                  "please subscribe", "abonnez-vous")
LANG_NAMES = {"english": "en", "french": "fr", "german": "de", "spanish": "es", "italian": "it",
              "portuguese": "pt", "dutch": "nl", "polish": "pl", "russian": "ru", "ukrainian": "uk",
              "czech": "cs", "romanian": "ro", "turkish": "tr", "arabic": "ar", "japanese": "ja", "chinese": "zh"}


def transcription_conf():
    """{engine: off | whisper | api, auto, whisper_bin, whisper_model, api_preset, api_url, api_model,
    api_key, language (None: detected)}."""
    return load_settings().get("transcription", {})


def whisper_binary(conf=None):
    conf = transcription_conf() if conf is None else conf
    import shutil
    if conf.get("whisper_bin"):
        return conf["whisper_bin"] if os.access(conf["whisper_bin"], os.X_OK) else None
    return next((shutil.which(b) for b in WHISPER_BINARIES if shutil.which(b)), None)


def download_model(filename, progress, finished, stop):
    """Downloads a whisper.cpp model into MODELS_DIR, in a thread: progress(bytes, total) along the way,
    finished(path, None) at the end, finished(None, error) if it fails, finished(None, None) if stop is
    set. Written to <file>.part, renamed when complete."""
    import urllib.error
    import urllib.request

    def run():
        os.makedirs(MODELS_DIR, exist_ok=True)
        path = os.path.join(MODELS_DIR, filename)
        part = path + ".part"
        try:
            with urllib.request.urlopen(MODEL_URL % filename, timeout=30) as r, open(part, "wb") as out:
                total, got = int(r.headers.get("Content-Length") or 0), 0
                while True:
                    if stop.is_set():
                        raise InterruptedError
                    chunk = r.read(1 << 20)
                    if not chunk:
                        break
                    out.write(chunk)
                    got += len(chunk)
                    progress(got, total)
            if (total and got != total) or got < 1_000_000:      # cut short, or an error page
                raise OSError(T("L_SCN_SET_TR_DL_INCOMPLETE"))
            os.replace(part, path)
            finished(path, None)
        except InterruptedError:
            finished(None, None)
        except (OSError, urllib.error.URLError) as e:
            finished(None, str(getattr(e, "reason", e)))
        finally:
            if os.path.exists(part):
                os.remove(part)
    threading.Thread(target=run, daemon=True).start()


def clean_transcript(text):
    """The text, or "" when it is only a known hallucination or one phrase repeated."""
    text = " ".join((text or "").split())
    low = text.lower().strip(" .!?…-")
    if not low or any(h in low and len(low) < len(h) + 12 for h in HALLUCINATIONS):
        return ""
    words = low.split()
    if len(words) >= 8 and len(set(words)) <= 2:
        return ""
    return text


def _transcribe_whisper(path, lang, conf):
    import tempfile
    exe = whisper_binary(conf)
    model = conf.get("whisper_model") or ""
    if not exe:
        raise RuntimeError(T("L_SCN_TR_ERR_NO_WHISPER"))
    if not os.path.isfile(model):
        raise RuntimeError(T("L_SCN_TR_ERR_NO_MODEL", model or "-"))
    with tempfile.TemporaryDirectory() as tmp:
        out = os.path.join(tmp, "t")
        cmd = [exe, "-m", model, "-f", path, "-l", lang or "auto", "-oj", "-of", out, "-np",
               "-t", str(max(1, (os.cpu_count() or 2) - 1))]
        # lowest priority: the scan (and its USB reads) comes first
        p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=900,
                           preexec_fn=lambda: os.nice(19))
        if p.returncode != 0 or not os.path.isfile(out + ".json"):
            raise RuntimeError(T("L_SCN_TR_ERR_WHISPER", p.returncode,
                                 " ".join(p.stderr.decode(errors="replace").strip().splitlines()[-1:])))
        data = json.load(open(out + ".json", encoding="utf-8", errors="replace"))
    text = " ".join(seg.get("text", "").strip() for seg in data.get("transcription", []))
    found = (data.get("result") or {}).get("language") or lang
    return text, found, "whisper-cli   " + os.path.basename(model)


def _transcribe_api(path, lang, conf):
    import urllib.error
    import urllib.request
    import uuid
    url = (conf.get("api_url") or "").rstrip("/")
    model = conf.get("api_model") or ""
    if not url or not model:
        raise RuntimeError(T("L_SCN_TR_ERR_API_CONF"))

    def post(fmt):
        boundary = uuid.uuid4().hex
        fields = [("model", model), ("response_format", fmt)] + ([("language", lang)] if lang else [])
        body = b"".join(b'--%s\r\nContent-Disposition: form-data; name="%s"\r\n\r\n%s\r\n'
                        % (boundary.encode(), k.encode(), v.encode()) for k, v in fields)
        body += (b'--%s\r\nContent-Disposition: form-data; name="file"; filename="%s"\r\nContent-Type: audio/wav'
                 b'\r\n\r\n' % (boundary.encode(), os.path.basename(path).encode())) + open(path, "rb").read() + \
            b"\r\n--%s--\r\n" % boundary.encode()
        req = urllib.request.Request(url + "/audio/transcriptions", data=body, method="POST",
                                     headers={"Content-Type": "multipart/form-data; boundary=" + boundary})
        if conf.get("api_key"):
            req.add_header("Authorization", "Bearer " + conf["api_key"])
        with urllib.request.urlopen(req, timeout=300) as r:
            return json.loads(r.read().decode("utf-8", "replace"))
    try:
        try:
            data = post("verbose_json")     # gives the detected language
        except urllib.error.HTTPError as e:
            if e.code not in (400, 415, 422):
                raise
            data = post("json")             # servers without verbose_json
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")[:200].strip()
        raise RuntimeError(T("L_SCN_TR_ERR_HTTP", e.code, detail))
    except (urllib.error.URLError, OSError) as e:
        raise RuntimeError(T("L_SCN_TR_ERR_NET", getattr(e, "reason", e)))
    found = data.get("language") or lang
    found = LANG_NAMES.get(str(found).lower(), found)
    return data.get("text", ""), found, "%s   %s" % (url.split("//")[-1].split("/")[0], model)


def transcribe(path, lang=None, conf=None):
    """(text, language, engine) of an audio file with the engine of the settings; RuntimeError if it fails."""
    conf = transcription_conf() if conf is None else conf
    engine = conf.get("engine", "off")
    if engine == "whisper":
        return _transcribe_whisper(path, lang, conf)
    if engine == "api":
        return _transcribe_api(path, lang, conf)
    raise RuntimeError(T("L_SCN_TR_ERR_OFF"))


TRANSCRIBING = threading.Event()    # a Transcriber runs (the window; not --cli): worth waiting for a transcript


class Transcriber(threading.Thread):
    """Transcribes the queued recordings one at a time, in the background (the engine of the moment's
    settings); on_done(detection id) after each one."""

    def __init__(self, store, on_done=None):
        super().__init__(daemon=True)
        self.store, self.on_done = store, on_done
        self.wake = threading.Event()
        self.stopped = False

    def run(self):
        TRANSCRIBING.set()
        try:
            self.work()
        finally:
            TRANSCRIBING.clear()

    def work(self):
        while not self.stopped:
            job = self.store.next_transcript() if transcription_conf().get("engine", "off") != "off" else None
            if job is None:
                self.wake.wait(5)
                self.wake.clear()
                continue
            did, lang, path = job
            path = raw_recording(path)        # whisper-cli does better on the unfiltered audio
            try:
                with wave.open(path, "rb") as w:
                    seconds = w.getnframes() / w.getframerate()
                if seconds < TRANSCRIBE_MIN_S:
                    self.store.save_transcript(did, "empty", error=T("L_SCN_TR_TOO_SHORT"))
                else:
                    text, found, engine = transcribe(path, lang)
                    text = clean_transcript(text)
                    self.store.save_transcript(did, "done" if text else "empty", text or None, found, engine)
            except (RuntimeError, OSError, ValueError, wave.Error, subprocess.SubprocessError) as e:
                self.store.save_transcript(did, "error", error=str(e))
            if self.on_done:
                self.on_done(did)


class ScanState:
    """What the receivers share and what survives a pause: the ranges, the sweep plan (each hop with its
    number of visits and the receiver working on it), the memory of the signals already listened to.

    Several receivers sweep the same plan: each one takes the free hop visited the least, among those
    the fewest receivers can tune (what only it reaches goes first: the HF for a Blog V4), then in the
    sweep order. A hop is worked on by one receiver at a time and the hops do not overlap, so two
    receivers never analyse the same frequency."""

    def __init__(self, bands, dwell=2.5, threshold=8.0, max_passes=0):
        self.dwell, self.max_passes = dwell, max_passes
        self.auto_ban = True          # settings["auto_ban"], set by the window at the start of the scan
        self.detector = Detector(threshold)
        self.scan_id = None
        self.done = 0
        self.stations = set()     # FM radios already recorded during this scan (100 kHz key)
        self.boosts = {}          # recency boost: 6.25 kHz key → {band, freq, until, due}
        self.lock = threading.RLock()
        self.bands = list(bands)
        self.hops = [h for b in self.bands for h in self._hops_of(b)]
        self._phases()
        self.claims = {}          # hop index → receiver working on it
        self.coverage = {}        # receiver → [(lo, hi)] it tunes
        self.running = set()      # receivers whose thread is alive
        self.errors = []
        self.paused = False

    @staticmethod
    def _hops_of(band):
        # weight: visits per pass (a favorite's hop FAVORITE_WEIGHT times); gone: its range was removed during
        # the scan (the hop keeps its index: claims and boosts hold indices)
        return [{"band": band, "c": c, "lo": lo, "hi": hi, "wide": wide, "visits": 0, "coverers": 0,
                 "weight": FAVORITE_WEIGHT if band.favorite else 1, "phase": 0.0, "gone": False}
                for c, lo, hi, wide in band.hops()]

    def _phases(self):
        """Place of each hop in a pass, in [0, 1): the ordinary hops in sweep order, the favorites spread
        between them, so a favorite's visits are a quarter of a pass apart, never back to back."""
        live = [h for h in self.hops if not h["gone"]]
        for group, offset in (([h for h in live if h["weight"] == 1], 0.0), ([h for h in live if h["weight"] > 1], 0.5)):
            for j, h in enumerate(group):
                h["phase"] = (j + offset) / len(group)

    def add_band(self, band):
        """A range added during the scan (a new favorite): its hops go at the end of the plan."""
        with self.lock:
            done, hops = self.passes, self._hops_of(band)
            for h in hops:             # it joins the current pass (from 0 visits, it took every pick until caught up)
                h["visits"] = done * h["weight"]
            self.bands.append(band)
            self.hops += hops
            self._phases()
            self._count()

    def remove_band(self, band):
        """A range removed during the scan: its hops are never picked again (a receiver on one finishes it)."""
        with self.lock:
            if band in self.bands:
                self.bands.remove(band)
            for h in self.hops:
                if h["band"] is band:
                    h["gone"] = True
            self._phases()

    @staticmethod
    def hop_passes(h):
        """Passes a hop has had: its visits over its weight."""
        return h["visits"] // h["weight"]

    @property
    def passes(self):
        """Complete passes: every hop visited that many times (a favorite FAVORITE_WEIGHT times per pass)."""
        return min((self.hop_passes(h) for h in self.hops if not h["gone"]), default=0)

    @staticmethod
    def tuned(h):
        # wide hops: every other visit 50 kHz lower, so the DC spike never hides the same channel (the
        # hop's own interval stays inside the capture either way)
        return h["c"] - 50_000 * (h["visits"] % 2) if h["wide"] else h["c"]

    @staticmethod
    def covers(segs, h):
        lo, hi = min(h["lo"], h["c"]), max(h["hi"], h["c"])
        return any(a <= lo and hi <= b for a, b in segs)

    def register(self, dev, segs):
        with self.lock:
            self.coverage[dev] = segs
            self._count()

    def unregister(self, dev):
        with self.lock:
            self.coverage.pop(dev, None)
            for i in [i for i, d in self.claims.items() if d == dev]:
                del self.claims[i]
            self._count()

    def _count(self):
        for h in self.hops:
            h["coverers"] = sum(self.covers(segs, h) for segs in self.coverage.values())

    def reachable(self, dev):
        """Hops this receiver can tune (whoever is on them now)."""
        segs = self.coverage.get(dev, [])
        return [i for i, h in enumerate(self.hops) if self.covers(segs, h)]

    def pick(self, dev):
        """The next hop for receiver dev, claimed for it; None if none is free for it right now, False if
        it has nothing left to do (nothing it can tune, or max_passes reached)."""
        with self.lock:
            segs = self.coverage.get(dev, [])
            best, left = None, False
            for i, h in enumerate(self.hops):
                if h["gone"] or not self.covers(segs, h) or \
                        self.max_passes and h["visits"] // h["weight"] >= self.max_passes:
                    continue
                left = True
                # the pass first, then what only this receiver reaches, then the place in the pass
                due = (h["visits"] + h["phase"]) / h["weight"]
                key = (int(due), h["coverers"], due, i)
                if i not in self.claims and (best is None or key < best):
                    best = key
            if best is None:
                return None if left else False
            self.claims[best[3]] = dev
            return best[3]

    def claim(self, i, dev):
        """Claims hop i (a recency-boost visit) if it is free and dev tunes it."""
        with self.lock:
            if i in self.claims or self.hops[i]["gone"] or not self.covers(self.coverage.get(dev, []), self.hops[i]):
                return False
            self.claims[i] = dev
            return True

    def release(self, i, visited):
        with self.lock:
            self.claims.pop(i, None)
            if visited:
                self.hops[i]["visits"] += 1

    def hop_of(self, band, freq):
        return next((i for i, h in enumerate(self.hops)
                     if h["band"] is band and not h["gone"] and h["lo"] <= freq < h["hi"]), None)

    def estimate(self):
        # + tuning (30 ms dropped) and the FFT; a favorite's hop counts FAVORITE_WEIGHT times
        return sum(h["weight"] for h in self.hops if not h["gone"]) * (SURVEY_S + 0.06)


def listen_windows(lo_bound, hi_bound, cands):
    """1 MHz listening windows covering the spotted frequencies, each starting just below the first one,
    inside [lo_bound, hi_bound] (the hop's own interval: another receiver may be on the next one)."""
    out, i = [], 0
    while i < len(cands):
        lo = max(lo_bound, cands[i] - 30_000)
        hi = min(hi_bound, lo + WINDOW)
        group = [f for f in cands[i:] if f < hi - 10_000] or [cands[i]]
        out.append((lo, hi, group))
        i += len(group)
    return out


class Scanner(threading.Thread):
    """One receiver sweeping the shared plan until stop() or pause(): quick survey of a hop, then a
    progressive listen (speech analysis) only where a narrow peak showed up. Callbacks on_start / on_tune
    / on_window / on_hit / on_record / on_end, each called with the receiver id first. After a pause, new
    Scanners on the same ScanState carry on with the hops visited the least.
    device: {"id", "index", "label", "gain" (None: SDR_GAIN), "hf" (None: automatic)}."""

    def __init__(self, state, store, device, callbacks=None):
        super().__init__(daemon=True)
        self.state, self.store, self.device = state, store, device
        self.dev = device["id"]
        self.stop_event = threading.Event()
        self.pausing = False
        self.cb = callbacks or {}
        self.hop_i = 0
        state.detector.rules = store.rules

    @property
    def scan_id(self):
        return self.state.scan_id

    def emit(self, name, *args):
        if name in self.cb:
            self.cb[name](self.dev, *args)

    def tune_event(self, band, lo, hi, phase):
        st = self.state
        self.emit("on_tune", band, lo, hi, self.hop_i, len(st.hops), st.passes, phase)

    def stop(self):
        self.stop_event.set()

    def pause(self):
        self.pausing = True
        self.state.paused = True
        self.stop_event.set()

    def record(self, sdr, band, lo, hi, tuned, signals):
        st = self.state
        now = time.time()
        for sig in signals:
            f = sig.get("features")
            sig["params"] = {
                "freq": round(sig["freq"]), "mode": sig["mode"], "demod": sig["demod"],
                "window": [lo, hi], "tuned": tuned, "rate": sdr.rate, "dwell": st.dwell,
                "threshold": st.detector.threshold, "gain": sdr.gain, "device": sdr.name, "device_id": self.dev,
                "direct": sdr.direct, "snr": round(sig["snr"], 1), "occupancy": round(sig["occupancy"], 2),
                "tx_s": round(sig["tx_s"], 1), "width_khz": round(sig["width"] / 1000, 1),
                "score": round(sig["score"], 2), "features": [round(v, 2) for v in f] if f else None}
            did, new = self.store.hit(st.scan_id, sig, band, now, self.dev)
            sig["id"] = did
            # every signal kept has its capture, interference too (to spot a false positive)
            clip = self.store.save_clip(did, sig["audio"]) if new and sig.get("audio") is not None else None
            if not sig["voice"] and not sig.get("station"):
                if self.store.rules.parasite(sig, band, clip, auto_ban=self.state.auto_ban):
                    sig["banned"] = True
                    sig["reason"] = T("L_SCN_REASON_BANNED", sig["reason"] or "", BAN_PARASITE)
                    self.store.q("UPDATE detections SET reason = ? WHERE id = ?", (sig["reason"], did), True)
                continue
            if sig["voice"]:
                self.store.rules.voice(sig["freq"])
            self.emit("on_hit", sig, band, new)

    def listen(self, sdr, band, lo, hi, tuned=None, group=None):
        """Listen of a window (and recording of what speaks there); None if paused / stopped meanwhile.
        group: the survey's candidates in the window, which the progressive verdict is about."""
        tuned = lo - DC_GAP if tuned is None else tuned
        self.tune_event(band, lo, hi, "listen")
        sdr.tune(tuned)
        sdr.start_stream()
        try:
            return self._listen(sdr, band, lo, hi, tuned, group)
        finally:
            sdr.stop_stream()

    @staticmethod
    def decided(signals, group, t):
        """Progressive listen: is the verdict already clear after t seconds?"""
        if t >= LISTEN_VOICE_S - 1e-9 and any(s["voice"] for s in signals):
            return True              # speech: the recording takes over
        if not group:
            return False
        near = [s for s in signals if any(abs(s.get("peak", s["freq"]) - f) <= 10_000 for f in group)]
        if any(s["voice"] for s in near):
            return False             # speech, but not confirmed yet
        # gone quiet (pulse, burst), or every candidate is a continuous carrier, wide, or far from speech
        return all(s["continuous"] or s["width"] > MAX_WIDTH_HZ or s["score"] < LISTEN_GIVE_UP for s in near)

    def _listen(self, sdr, band, lo, hi, tuned, group):
        st = self.state
        rate = sdr.rate
        total, step = int(rate * st.dwell), int(rate * LISTEN_STEP_S)
        cap, got = Capture(tuned, rate), 0
        while True:
            iq = sdr.read(min(step, total - got), self.stop_event)
            if iq is None:
                return None
            cap.add(iq)
            got += len(iq)
            t = got / rate
            if got < total and (band.mode == "WFM" or t < LISTEN_MIN_S - 1e-9):
                continue             # FM radio: the whole dwell (the clip of the stations)
            spectrum, signals = st.detector.analyze(cap, tuned, lo, hi, band)
            if got >= total or band.mode != "WFM" and self.decided(signals, group, t):
                break
        signals = [s for s in signals if not st.detector.banned(s["freq"])]    # banned: never again
        with st.lock:
            st.detector.track(signals)
            st.done += 1
        self.record(sdr, band, lo, hi, tuned, signals)
        with st.lock:
            st.detector.after_listen(signals, st.passes)
        self.emit("on_window", band, lo, hi, spectrum, signals, len(st.detector.ignored))
        voices = [s for s in signals if s["voice"] and s.get("audio") is not None and s.get("id")]
        if voices and not self.follow(sdr, band, lo, hi, tuned, voices):
            return None
        return signals

    def follow(self, sdr, band, lo, hi, tuned, voices):
        """Stays on the window and records the conversations just heard there, until each one has been
        silent for RECORD_SILENCE_S (RECORD_MAX_S at most). False if paused / stopped meanwhile (what was
        recorded is kept)."""
        st = self.state
        recs = [Recording(self.store, sig, st.detector.threshold) for sig in voices]
        rate = sdr.rate
        n = int(rate * RECORD_CHUNK_S)
        freqs = Grid.of(rate).freqs(tuned)
        keep = (freqs >= lo) & (freqs <= hi)
        start, stopped = time.time(), False
        self.tune_event(band, lo, hi, "record")
        try:
            while any(r.live for r in recs) and time.time() - start < RECORD_MAX_S:
                iq = sdr.read(n, self.stop_event)
                if iq is None:
                    stopped = True
                    break
                P = frame_spectra(iq, rate)
                nf = len(P)
                floor = np.median(P[:, keep], axis=1)
                for r in recs:
                    if r.live:
                        r.feed(iq, tuned, freqs, P, floor, rate)
                S = 10 * np.log10(P[:, keep] / floor[:, None] + 1e-12)
                self.emit("on_record", band, lo, hi, Detector._display(freqs[keep], S, np.ones(nf, bool)),
                          voices, [(r.freq, r.seconds, r.silent_s, r.live) for r in recs], False)
        finally:
            done = [(r.freq, r.close(), 0.0, False) for r in recs]
            self.emit("on_record", band, lo, hi, None, voices, done, True)
            now = time.time()
            with st.lock:
                for sig in voices:   # the reply often follows within seconds: come back to it
                    st.boosts[FreqRules.key(sig["freq"])] = {"band": band, "freq": sig["freq"],
                                                             "until": now + RECENCY_S, "due": now + RECENCY_EVERY_S}
        return not stopped

    def revisit(self, sdr):
        """Recency boost: the windows of the recent conversations, checked again between two hops (a short
        survey, a listen if the frequency is back) by a receiver that tunes them and when no other one is
        on that hop. False if paused / stopped meanwhile."""
        st = self.state
        with st.lock:
            now = time.time()
            for key in [k for k, b in st.boosts.items() if now >= b["until"]]:
                del st.boosts[key]
            due = [b for b in st.boosts.values() if now >= b["due"]]
        for b in due:
            i = st.hop_of(b["band"], b["freq"])
            if i is None or not st.claim(i, self.dev):
                continue
            b["due"] = time.time() + RECENCY_EVERY_S
            self.hop_i = i
            try:
                h = st.hops[i]
                for wlo, whi, _ in listen_windows(h["lo"], h["hi"], [b["freq"]]):
                    tuned = wlo - DC_GAP
                    self.tune_event(h["band"], wlo, whi, "revisit")
                    sdr.tune(tuned)
                    iq = sdr.read(int(sdr.rate * SURVEY_S), self.stop_event)
                    if iq is None:
                        return False
                    spectrum, cands = st.detector.survey(iq, tuned, wlo, whi, sdr.rate)
                    todo = [f for f, _ in cands if abs(f - b["freq"]) <= 10_000 and not st.detector.banned(f)]
                    if todo and self.listen(sdr, h["band"], wlo, whi, group=todo) is None:
                        return False
            finally:
                st.release(i, False)
        return True

    def hop(self, sdr, h):
        """Survey of hop h, then the listens; False if paused / stopped meanwhile."""
        st, det = self.state, self.state.detector
        band, lo, hi, tuned = h["band"], h["lo"], h["hi"], st.tuned(h)
        self.tune_event(band, lo, hi, "survey")
        sdr.tune(tuned)
        iq = sdr.read(int(sdr.rate * SURVEY_S), self.stop_event)
        if iq is None:
            return False
        if band.mode == "WFM":
            # FM radio: the stations show up at the survey; a listen only if there are new ones for this
            # scan (the audio clip)
            spectrum, found = det.analyze(iq, tuned, lo, hi, band, sdr.rate)
            self.emit("on_window", band, lo, hi, spectrum, found, 0)
            with st.lock:
                new = any(int(round(x["freq"] / 1e5)) not in st.stations for x in found)
            if new:
                if self.listen(sdr, band, lo, hi, tuned) is None:
                    return False
                with st.lock:
                    st.stations.update(int(round(x["freq"] / 1e5)) for x in found)
            else:
                self.record(sdr, band, lo, hi, tuned, found)
            return True
        spectrum, cands = det.survey(iq, tuned, lo, hi, sdr.rate)
        passes = st.hop_passes(h)      # in passes, as the mutes count (a favorite has 4 visits per pass)
        todo = [f for f, _ in cands if det.whitelisted(f) or not (det.banned(f) or det.is_quiet(f, passes))]
        marks = [{"freq": f, "snr": d, "voice": False, "continuous": False, "candidate": True,
                  "quiet": f not in todo, "banned": det.banned(f)} for f, d in cands]
        self.emit("on_window", band, lo, hi, spectrum, marks, len(det.ignored))
        for wlo, whi, group in listen_windows(lo, hi, todo):
            if self.listen(sdr, band, wlo, whi, group=group) is None:
                return False
        return True

    def run(self):
        st = self.state
        conf = read_conf()
        with st.lock:
            if st.scan_id is None:
                st.scan_id = self.store.start_scan(st.bands)
            st.running.add(self.dev)
        error = None
        sdr = None
        try:
            gain = self.device.get("gain")
            sdr = open_receiver(self.device, float(gain if gain is not None else conf["SDR_GAIN"] or 40),
                                conf["SDR_ASYNC"] != "0", self.device.get("hf"))
            learned = {"name": sdr.name, "tuner": sdr.tuner}
            if sdr.tuner is None:           # SoapySDR: what it tunes and its gain, for the receiver list
                learned.update(coverage=sdr.coverage(), gain_range=list(sdr.gain_range))
            update_device_conf(self.dev, **learned)
            st.register(self.dev, sdr.coverage())
            if not st.reachable(self.dev):
                raise RuntimeError(T("L_SCN_DEV_NOTHING", coverage_text(sdr.tuner, sdr.hf, sdr.coverage(), sdr.name)))
            self.emit("on_start", st.scan_id, sdr.name)
            last_passes = st.passes
            while not self.stop_event.is_set():
                if st.boosts and not self.revisit(sdr):
                    break
                i = st.pick(self.dev)
                if i is False:
                    break             # max_passes reached for what this receiver tunes
                if i is None:
                    self.stop_event.wait(0.05)     # the other receivers hold what is left for now
                    continue
                self.hop_i = i
                done = False
                try:
                    done = self.hop(sdr, st.hops[i])
                finally:
                    st.release(i, done)
                if not done:
                    break
                if st.passes != last_passes:
                    last_passes = st.passes
                    self.store.progress(st.scan_id, st.passes, st.done)
        except Exception as e:   # dongle missing, busy, unplugged...
            error = str(e)
        finally:
            if sdr:
                sdr.close()
            st.unregister(self.dev)
            with st.lock:
                st.running.discard(self.dev)
                if error:
                    st.errors.append("%s: %s" % (self.device.get("label") or self.dev, error))
                last = not st.running
            paused = self.pausing and error is None
            if last:                  # the last receiver out closes the scan (or keeps it for a resume)
                if st.paused:
                    self.store.progress(st.scan_id, st.passes, st.done)
                else:
                    self.store.end_scan(st.scan_id, st.passes, st.done, "; ".join(st.errors) or None)
            self.emit("on_end", error, paused)


# --- GQRX ----------------------------------------------------------------------------------------

GQRX_MODES = {"AM": ("AM", "AM", -5000, 5000), "NFM": ("Narrow FM", "FM", -5000, 5000),
              "FM": ("Narrow FM", "FM", -5000, 5000), "USB": ("USB", "USB", 100, 2800),
              "LSB": ("LSB", "LSB", -2800, -100), "WFM": ("WFM (stereo)", "WFM_ST", -80000, 80000)}


def ini_set(text, section, key, value):
    """Replaces (or adds) key=value in [section] of a Qt INI file, without touching the rest."""
    lines = text.splitlines()
    start = next((i for i, l in enumerate(lines) if l.strip() == "[%s]" % section), None)
    if start is None:
        return text.rstrip("\n") + "\n\n[%s]\n%s=%s\n" % (section, key, value)
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("[")), len(lines))
    for i in range(start + 1, end):
        if lines[i].split("=", 1)[0] == key:
            lines[i] = "%s=%s" % (key, value)
            return "\n".join(lines) + "\n"
    lines.insert(end if end == len(lines) or lines[end - 1].strip() else end - 1, "%s=%s" % (key, value))
    return "\n".join(lines) + "\n"


def open_gqrx(freq, mode, device=None):
    """GQRX tuned to freq (mode of the range), DSP started, on that receiver: a gqrx_input() string, or a
    dongle's index (None: the one GQRX already uses, else SDR_DEVICE). The receiver must be free."""
    conf = read_conf()
    gdir = os.path.expanduser("~/.config/gqrx")
    os.makedirs(gdir, exist_ok=True)
    try:
        text = open(os.path.join(gdir, "default.conf")).read()
    except OSError:
        text = "[General]\nconfigversion=4\n"
    label, remote_mode, low, high = GQRX_MODES.get(mode, GQRX_MODES["NFM"])
    offset = 200_000   # the channel 200 kHz from the centre, far from the DC spike
    if device is not None or "device=" not in text:
        dev = device if device is not None else conf["SDR_DEVICE"]
        text = ini_set(text, "input", "device", '"%s"' % (dev if "=" in str(dev) else "rtl=%s" % dev))
    for section, key, value in (("General", "crashed", "false"), ("input", "frequency", int(freq - offset)),
                                ("receiver", "offset", offset), ("receiver", "demod", label),
                                ("receiver", "filter_low_cut", low), ("receiver", "filter_high_cut", high),
                                ("remote_control", "enabled", "true"),
                                ("remote_control", "allowed_hosts", "127.0.0.1")):
        text = ini_set(text, section, key, value)
    path = os.path.join(gdir, "archangesdr.conf")
    open(path, "w").write(text)

    run_quiet(["pkill", "-x", "gqrx"])
    for _ in range(25):
        if run_quiet(["pgrep", "-x", "gqrx"]):
            break
        time.sleep(0.2)
    if not launch(["gqrx", "-c", path]):
        return False

    # The file sets the frequency and the filter; the remote control (port 7356) sets the mode and
    # starts the DSP, which the configuration cannot do.
    def remote():
        for _ in range(60):
            time.sleep(0.5)
            try:
                with socket.create_connection(("127.0.0.1", 7356), timeout=2) as s:
                    for cmd in ("F %d" % int(freq), "M %s %d" % (remote_mode, high - low), "U DSP 1"):
                        s.sendall((cmd + "\n").encode())
                        s.recv(64)
                return
            except OSError:
                continue
    threading.Thread(target=remote, daemon=True).start()
    return True


def run_quiet(argv):
    """Runs a helper command (pkill, pgrep...); its return code, 127 if it is not installed (procps is
    missing from some minimal installs and containers)."""
    try:
        return subprocess.run(argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode
    except FileNotFoundError:
        return 127


def launch(argv):
    """Starts a program detached (the window manager places its window). False if it is not installed."""
    if not shutil.which(argv[0]):
        return False
    subprocess.Popen(argv, start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return True


def notify(title, body):
    try:
        subprocess.Popen(["notify-send", "-a", T("L_SCN_NOTIFY_APP"), "-i", "network-wireless", title, body],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except FileNotFoundError:   # no libnotify: the in-app banner and the active list are enough
        pass


# --- "Join" in another program ------------------------------------------------------------------

# The programs "Join" knows (id, name, executable). GQRX: its configuration file and remote control (port
# 7356) set the frequency, mode and filter. SDR++: started, then tuned through its Rigctl Server module
# (port 4532: to enable in SDR++, "Listen on startup"). rtl_fm: listens in the terminal (aplay plays it),
# no window. Anything else: the user's own commands, as templates.
JOIN_PROGRAMS = (("gqrx", "GQRX", "gqrx"), ("sdrpp", "SDR++", "sdrpp"), ("rtl_fm", "rtl_fm + aplay", "rtl_fm"))
RTL_MODES = {"NFM": "fm", "FM": "fm", "AM": "am", "USB": "usb", "LSB": "lsb", "WFM": "wbfm"}
RTL_FM_COMMAND = ("rtl_fm -d <device> -f <frequency> -M <rtl_mode> -s <rtl_rate> -r <audio_rate> -g <gain> - "
                  "| aplay -q -t raw -f S16_LE -c 1 -r <audio_rate>")
RIGCTL_MODES = {"NFM": ("FM", 12500), "FM": ("FM", 12500), "WFM": ("WFM", 150000), "AM": ("AM", 10000),
                "USB": ("USB", 2800), "LSB": ("LSB", 2800)}
JOIN_TOKENS = ("frequency", "frequency_khz", "frequency_mhz", "mode", "mode_lower", "rtl_mode", "rtl_rate",
               "audio_rate", "device", "serial", "gain")


def join_values(freq, mode, device=None, serial=None, gain=None):
    """The values of a command template: <frequency> (Hz), <frequency_khz>, <frequency_mhz>, <mode> (NFM, AM,
    USB, LSB, WFM, FM), <mode_lower>, <rtl_mode> (fm, am, usb, lsb, wbfm), <rtl_rate>, <audio_rate>,
    <device> (USB index), <serial>, <gain> (dB)."""
    rtl = RTL_MODES.get(mode, "fm")
    return {"frequency": "%d" % round(freq), "frequency_khz": "%.3f" % (freq / 1e3),
            "frequency_mhz": "%.6f" % (freq / 1e6), "mode": mode, "mode_lower": mode.lower(), "rtl_mode": rtl,
            "rtl_rate": "200000" if rtl == "wbfm" else "24000", "audio_rate": "48000" if rtl == "wbfm" else "24000",
            "device": "%s" % (device if device is not None else CONF["SDR_DEVICE"]), "serial": serial or "",
            "gain": "%g" % float(gain if gain is not None else CONF["SDR_GAIN"] or 40)}


def fill_template(template, values):
    """<name> replaced by its value, quoted for the shell; an unknown <name> stays as it is."""
    return re.sub(r"<([a-z_]+)>", lambda m: shlex.quote(values[m.group(1)]) if m.group(1) in values else m.group(0),
                  template)


def run_command(command):
    """A user command through the shell (pipes allowed), in its own process group (stopped with the scan's
    resume). The Popen, or None if it cannot start."""
    try:
        return subprocess.Popen(["sh", "-c", command], start_new_session=True, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL)
    except OSError:
        return None


def open_sdrpp(freq, mode):
    """SDR++ started, then tuned through its Rigctl Server (127.0.0.1:4532) once it answers."""
    if not launch(["sdrpp"]):
        return False
    name, width = RIGCTL_MODES.get(mode, RIGCTL_MODES["NFM"])

    def remote():
        for _ in range(60):
            time.sleep(0.5)
            try:
                with socket.create_connection(("127.0.0.1", 4532), timeout=2) as s:
                    for cmd in ("F %d" % int(freq), "M %s %d" % (name, width)):
                        s.sendall((cmd + "\n").encode())
                        s.recv(64)
                return
            except OSError:
                continue
    threading.Thread(target=remote, daemon=True).start()
    return True


# --- Push notifications (ntfy) -------------------------------------------------------------------

NTFY_MAX_ATTACH = 2_000_000      # bytes: ntfy.sh's attachment limit on its free plan
MP3_KBPS = 32                    # kbit/s for the attachments: clear speech at 16 kHz mono, ~8 min in 2 MB
NTFY_TRANSCRIPT_WAIT_S = 180     # a notification waits this long at most for its transcript (queued or running)
NTFY_TRANSCRIPT_MAX = 1000       # characters of transcript in the message (it rides in the URL with an attachment)


def ntfy_conf():
    """{enabled, url (https://ntfy.sh/<topic> or a server of one's own), token, min_score_on, min_score,
    freqs_on, freqs, attach}."""
    return load_settings().get("ntfy", {})


def parse_freqs(text):
    """'145.5, 446.0-446.2' (MHz) → [(lo, hi)] in Hz; a single frequency counts ±MERGE_HZ."""
    out = []
    for tok in re.split(r"[;\s]+|,(?!\d)", text or ""):     # "145,5": a decimal comma, not a separator
        m = re.fullmatch(r"(\d+(?:[.,]\d+)?)(?:-(\d+(?:[.,]\d+)?))?", tok)
        if m:
            a = float(m.group(1).replace(",", ".")) * 1e6
            b = float(m.group(2).replace(",", ".")) * 1e6 if m.group(2) else None
            out.append((min(a, b), max(a, b)) if b else (a - MERGE_HZ, a + MERGE_HZ))
    return out


def ntfy_wanted(conf, freq, score):
    """Does this recording pass the notification conditions (none ticked: every one)?"""
    if conf.get("min_score_on") and (score or 0) < float(conf.get("min_score", 1.0)):
        return False
    if conf.get("freqs_on"):
        return any(lo <= freq <= hi for lo, hi in parse_freqs(conf.get("freqs")))
    return True


def ntfy_send(conf, title, message, attach=None):
    """Publishes on the ntfy topic (POST, or PUT with the file attached); RuntimeError if it fails."""
    import urllib.error
    import urllib.parse
    import urllib.request
    url = (conf.get("url") or "").strip()
    if not re.match(r"https?://[^/]+/.+", url):
        raise RuntimeError(T("L_SCN_NTFY_ERR_URL"))
    params = {"title": title, "tags": "radio"}
    if attach:
        params.update(message=message, filename=os.path.basename(attach))
        with open(attach, "rb") as f:
            data, method = f.read(), "PUT"
    else:
        data, method = message.encode("utf-8"), "POST"
    req = urllib.request.Request(url + ("&" if "?" in url else "?") + urllib.parse.urlencode(params), data=data,
                                 method=method)
    if conf.get("token"):
        req.add_header("Authorization", "Bearer " + conf["token"])
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            r.read()
    except urllib.error.HTTPError as e:
        raise RuntimeError(T("L_SCN_TR_ERR_HTTP", e.code, e.read().decode("utf-8", "replace")[:200].strip()))
    except (urllib.error.URLError, OSError) as e:
        raise RuntimeError(T("L_SCN_TR_ERR_NET", getattr(e, "reason", e)))


def to_mp3(wav, out):
    """wav encoded to MP3 at out (lame, else ffmpeg; both optional); out, or None without an encoder."""
    for cmd in (["lame", "--quiet", "-m", "m", "-b", str(MP3_KBPS), wav, out],
                ["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-i", wav, "-ac", "1", "-codec:a", "libmp3lame",
                 "-b:a", "%dk" % MP3_KBPS, out]):
        try:
            if subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              timeout=300).returncode == 0 and os.path.getsize(out) > 0:
                return out
        except (OSError, subprocess.SubprocessError):
            continue
    return None


def ntfy_attachment(recording, preview, tmp, name, fm=True):
    """(file, is_preview) to attach: the whole recording if it fits in NTFY_MAX_ATTACH, else its preview;
    always the clean audio (a preview or an older recording is filtered into tmp first); in MP3 when an
    encoder is there (a fifth of the WAV's size), else the WAV. (None, False) if none fits."""
    for path, is_preview in ((recording, False), (preview, True)):
        if not path or not os.path.exists(path):
            continue
        if not path.endswith("_clean.wav"):
            os.makedirs(os.path.join(tmp, "clean"), exist_ok=True)      # same name, so the phone shows it
            path = clean_copy(path, os.path.join(tmp, "clean", os.path.basename(path)), fm) or path
        mp3 = to_mp3(path, os.path.join(tmp, "%s%s.mp3" % (name, "-preview" if is_preview else "")))
        f = mp3 or path
        if os.path.getsize(f) < NTFY_MAX_ATTACH:
            return f, is_preview
    return None, False


NTFY_LAST = {}    # the last sending: {"time", "error"} (shown in the settings)
NTFY_HURRY = threading.Event()   # set when the program quits: a notification stops waiting for its transcript


def ntfy_transcript(store, did, wait=None):
    """The transcript of detection did for its notification, cut at NTFY_TRANSCRIPT_MAX characters; None
    if there is none. While it is queued or running and a Transcriber works, waits for it (at most wait
    seconds, NTFY_TRANSCRIPT_WAIT_S by default; not at all once NTFY_HURRY is set)."""
    end = time.time() + (NTFY_TRANSCRIPT_WAIT_S if wait is None else wait)
    while True:
        rows = store.q("SELECT status, text FROM transcripts WHERE detection_id = ?", (did,))
        status, text = rows[0] if rows else (None, None)
        if (status not in ("pending", "running") or not TRANSCRIBING.is_set() or time.time() >= end
                or transcription_conf().get("engine", "off") == "off"):
            break
        if NTFY_HURRY.wait(min(1.0, max(0.0, end - time.time()))):
            break
    text = " ".join((text or "").split()) if status == "done" else ""
    if len(text) > NTFY_TRANSCRIPT_MAX:
        text = text[:NTFY_TRANSCRIPT_MAX - 1].rstrip() + "…"
    return text or None


def notify_recording(store, did):
    """A finished recording, on the phone (ntfy) if the settings want it. Runs in a thread of its own."""
    conf = ntfy_conf()
    if not conf.get("enabled") or not conf.get("url"):
        return
    rows = store.q("SELECT freq, mode, label, score, snr, rec_s, recording, audio, device FROM detections "
                   "WHERE id = ?", (did,))
    if not rows:
        return
    freq, mode, lbl, score, snr, rec_s, recording, preview, device = rows[0]
    if not ntfy_wanted(conf, freq, score):
        return
    dev = load_device_conf().get(device or "", {})
    message = T("L_SCN_NTFY_MSG", fmt_secs(rec_s or 0), score or 0, snr or 0, mode,
                dev.get("label") or dev.get("name") or device or "RTL-SDR", fmt_time(time.time(), CLOCK_FMT))
    tmp = tempfile.mkdtemp(prefix="archangesdr-ntfy-")
    try:
        attach, is_preview = ntfy_attachment(recording, preview, tmp, did, mode in ("NFM", "FM")) if conf.get("attach") else (None, False)
        if is_preview:
            message += "\n" + T("L_SCN_NTFY_PREVIEW", NTFY_MAX_ATTACH // 1_000_000)
        text = ntfy_transcript(store, did)
        if text:
            message += "\n\n" + T("L_SCN_NTFY_TRANSCRIPT", text)
        ntfy_send(conf, "%s   %s" % (fmt_mhz(freq), lbl or mode), message, attach)
        NTFY_LAST.update(time=time.time(), error=None)
    except (RuntimeError, OSError) as e:
        NTFY_LAST.update(time=time.time(), error=str(e))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


class NtfyQueue:
    """One notification per capture, once it is over. A detection row takes the speech heard on its
    frequency within ACTIVE_HOLD_S of the last one (the replies), each part appended to the same
    recording: the notification waits ACTIVE_HOLD_S after the last part is closed (a part that starts
    meanwhile cancels the wait), or goes at the end of the scan, when no part can join any more."""

    def __init__(self, delay=ACTIVE_HOLD_S):
        self.delay, self.lock = delay, threading.Lock()
        self.waiting = {}       # did: (generation, timer, store)
        self.recording = set()  # dids with a part being recorded
        self.gen = 0
        self.sending = []       # the sending threads (the program waits for them before it exits)

    def started(self, did):
        with self.lock:
            self.recording.add(did)
            item = self.waiting.pop(did, None)
        if item:
            item[1].cancel()

    def closed(self, store, did):
        with self.lock:
            self.gen += 1
            timer = threading.Timer(self.delay, self._due, (did, self.gen))
            timer.daemon = True
            self.recording.discard(did)
            old = self.waiting.get(did)
            self.waiting[did] = (self.gen, timer, store)
        if old:
            old[1].cancel()
        timer.start()

    def _due(self, did, gen):
        with self.lock:
            item = self.waiting.get(did)
            if not item or item[0] != gen or did in self.recording:
                return              # replaced by a newer part, or a part is being recorded
            del self.waiting[did]
        self._send(item[2], did)

    def flush(self):
        """End of the scan: what waits goes now."""
        with self.lock:
            items, self.waiting = self.waiting, {}
        for did, (_, timer, store) in items.items():
            timer.cancel()
            self._send(store, did)

    def _send(self, store, did):
        th = threading.Thread(target=notify_recording, args=(store, did), daemon=True)
        with self.lock:
            self.sending = [t for t in self.sending if t.is_alive()] + [th]
        th.start()

    def wait(self, timeout=40):
        """Before the program exits or restarts: the sendings under way finish (30 s timeout each), without
        waiting any more for the transcripts."""
        NTFY_HURRY.set()
        end = time.time() + timeout
        with self.lock:
            threads = list(self.sending)
        for th in threads:
            th.join(max(0.0, end - time.time()))


NTFY_QUEUE = NtfyQueue()


# --- Terminal mode -------------------------------------------------------------------------------

def cli(args):
    m = re.match(r"([\d.]+)-([\d.]+)$", args[0]) if args else None
    if not m:
        print(T("L_SCN_USAGE"))
        sys.exit(1)
    lo, hi = float(m.group(1)) * 1e6, float(m.group(2)) * 1e6
    known = [b for b in load_ranges() if b.lo <= lo < b.hi]
    mode = known[0].mode if known else "NFM"
    passes = int(args[args.index("--passes") + 1]) if "--passes" in args else 1
    band = Band(lo, hi, "%s - %s MHz" % (m.group(1), m.group(2)), mode, "")
    # --device a,b: these receivers (index, serial or id), else the enabled ones of the receivers file
    devs = receivers()
    if "--device" in args:
        wanted = args[args.index("--device") + 1].split(",")
        devs = [d for d in devs if wanted and {str(d["index"]), d["serial"], d["id"]} & set(wanted)]
    else:
        devs = [d for d in devs if d["enabled"]] or devs[:1]
    if not devs:
        print(T("L_SCN_ERR_NO_DONGLE"))
        sys.exit(1)
    labels = {d["id"]: d["label"] for d in devs}
    out_lock = threading.Lock()

    def say(dev, text):
        with out_lock:
            print(("[%s] " % labels[dev] if len(devs) > 1 else "") + text)

    def on_window(dev, band, lo, hi, spectrum, signals, ignored):
        lines = [T("L_SCN_CLI_WINDOW", fmt_mhz(lo, 3), fmt_mhz(hi, 3), len(signals),
                   T("L_SCN_CLI_CONTINUOUS", ignored) if ignored else "")]
        for s in signals:
            if s.get("candidate"):
                lines.append(T("L_SCN_CLI_CANDIDATE", fmt_mhz(s["freq"]), s["snr"], T("L_SCN_CLI_BANNED")
                               if s["banned"] else T("L_SCN_CLI_MUTED") if s["quiet"] else ""))
                continue
            f = s.get("features") or (0, 0, 0, 0)
            lines.append(T("L_SCN_CLI_SIGNAL",
                           fmt_mhz(s["freq"]), s["snr"], 100 * s["occupancy"], s["demod"] or "-", s["score"], *f,
                           T("L_SCN_CLI_WHITE") if s.get("whitelisted") else
                           T("L_SCN_CLI_VOICE") if s["voice"] else T("L_SCN_CLI_STATION") if s.get("station")
                           else T("L_SCN_CLI_PARASITE", s.get("reason") or "")))
        say(dev, "\n".join(lines))

    def on_record(dev, band, lo, hi, spectrum, signals, recs, done):
        if done:
            for f, seconds, _, _ in recs:
                say(dev, T("L_SCN_CLI_RECORDED", fmt_mhz(f), fmt_secs(seconds)))

    state = ScanState([band], dwell=float(os.environ.get("SCAN_DWELL", 2.5)),
                      threshold=float(os.environ.get("SCAN_THRESHOLD", 8)), max_passes=passes)
    store = Store()
    scanners = [Scanner(state, store, d, callbacks={
        "on_window": on_window, "on_record": on_record,
        "on_start": lambda dev, i, n: say(dev, T("L_SCN_CLI_START", n, i)),
        "on_end": lambda dev, e, paused: say(dev, e or T("L_SCN_CLI_END"))}) for d in devs]
    signal.signal(signal.SIGINT, lambda *a: [sc.stop() for sc in scanners])
    for sc in scanners:
        sc.start()
    while any(sc.is_alive() for sc in scanners):
        for sc in scanners:
            sc.join(0.2)
    NTFY_QUEUE.flush()
    NTFY_QUEUE.wait()


# --- GTK interface -------------------------------------------------------------------------------

def page_numbers(page, pages):
    """The page buttons (0-based, None: an ellipsis): the first, the last and the neighbours of the
    current one, e.g. 1 … 5 6 7 … 12. A gap of a single page shows that page rather than an ellipsis."""
    keep = sorted({0, pages - 1, page - 1, page, page + 1} & set(range(pages)))
    out = []
    for p in keep:
        if out and p - out[-1] == 2:
            out.append(p - 1)
        elif out and p - out[-1] > 2:
            out.append(None)
        out.append(p)
    return out


def gui():
    # GTK 4 can hang at start waiting for the XDG desktop portal (none under i3, a stuck one seen under
    # Hyprland); the scanner does not need it
    os.environ.setdefault("GDK_DEBUG", "no-portals")
    # "Dark" and "Light" draw GTK's own theme (and icons) with the app's colours. A desktop theme installed as
    # ~/.config/gtk-4.0/gtk.css (Rose-Pine, Catppuccin...) outranks any app style and is often dark only:
    # GTK starts with a config folder of its own (the desktop's fonts and icons, not its gtk.css), then the
    # environment is put back for the programs the app launches. "The desktop's" keeps that theme.
    own_theme = load_settings().get("theme", "dark") in ("dark", "light")
    previous = os.environ.get("XDG_CONFIG_HOME")
    if own_theme:
        iso = os.path.join(DATA_DIR, "gtk-config")
        os.makedirs(os.path.join(iso, "gtk-4.0"), exist_ok=True)
        try:
            keep = [l for l in open(os.path.join(_CONFIG, "gtk-4.0", "settings.ini"), encoding="utf-8")
                    if not re.match(r"\s*(gtk-theme-name|gtk-icon-theme-name|gtk-application-prefer-dark-theme|\[)",
                                    l)]   # the fonts stay; GTK's icons go with GTK's theme
        except OSError:
            keep = []
        with open(os.path.join(iso, "gtk-4.0", "settings.ini"), "w", encoding="utf-8") as f:
            f.write("[Settings]\n" + "".join(keep))
        os.environ["XDG_CONFIG_HOME"] = iso
    import gi
    gi.require_version("Gtk", "4.0")
    gi.require_version("Gdk", "4.0")
    gi.require_version("Pango", "1.0")
    from gi.repository import Gdk, Gio, GLib, Gtk, Pango
    if own_theme:
        Gtk.Settings.get_default()            # GTK has read its config folder (GLib keeps it): put it back
        if previous is None:
            del os.environ["XDG_CONFIG_HOME"]
        else:
            os.environ["XDG_CONFIG_HOME"] = previous
    # An icon theme named in the settings but not installed: GTK picks icons here and there (some in
    # colour, from other apps' hicolor icons). GTK's own then.
    settings = Gtk.Settings.get_default()
    icon_theme = Gtk.IconTheme.get_for_display(Gdk.Display.get_default())
    # the app's own symbolic icons (bug, journal, chart, settings): Adwaita has none of them, or not in every
    # version (no gear in Adwaita 48, Debian 13)
    icon_theme.add_search_path(os.path.join(APP_DIR, "icons"))
    icons = settings.get_property("gtk-icon-theme-name") or ""
    search = icon_theme.get_search_path() or []
    if icons and not any(os.path.isfile(os.path.join(d, icons, "index.theme")) for d in search):
        settings.set_property("gtk-icon-theme-name", "Adwaita")
    # Scrollbars always shown (not overlaid, appearing only once the pointer moves over the content): on the
    # uConsole's trackball, finding a hidden bar was a chore. The setting (GTK 4.6+) also reaches GTK's own
    # scrolled windows (drop-down lists); scrolled() covers ours on older versions.
    if settings.find_property("gtk-overlay-scrolling"):
        settings.set_property("gtk-overlay-scrolling", False)

    def scrolled(**kw):
        return Gtk.ScrolledWindow(overlay_scrolling=False, **kw)

    UI_LANGS = {"en": "English", "fr": "Français", "de": "Deutsch", "es": "Español"}
    LANG_LABELS = {"en": "English", "fr": "Français", "de": "Deutsch", "es": "Español", "it": "Italiano",
                   "pt": "Português", "nl": "Nederlands", "pl": "Polski", "ru": "Русский", "uk": "Українська",
                   "cs": "Čeština", "ro": "Română", "tr": "Türkçe", "ar": "العربية", "ja": "日本語", "zh": "中文"}
    REGION_LABELS = {"eu": "Europe", "fr": "France", "uk": "United Kingdom", "de": "Deutschland", "es": "España",
                     "us": "USA", "ca": "Canada", "br": "Brasil", "ar": "Argentina", "cl": "Chile",
                     "co": "Colombia", "sa": "South America", "jp": "日本   Japan", "cn": "中国   China",
                     "ru": "Россия   Russia", "au": "Australia"}
    BUCKETS = (1e3, 2e3, 5e3, 12.5e3, 25e3, 50e3, 100e3, 500e3, 1e6)

    # The app's colours on a dark and on a light background (the score colours keep their contrast)
    PALETTES = {True: {"good": "4CC38A", "ok": "D9C441", "weak": "F0954B", "bad": "E5534B", "danger": "C9443C",
                       "on_accent": "191724"},
                False: {"good": "1B8A4B", "ok": "8F7300", "weak": "B85A10", "bad": "BF2F28", "danger": "B8352E",
                        "on_accent": "191724"}}

    # Under a desktop theme: drop-downs and menu buttons in its own colours in every state (some paint them
    # white on white in an inactive window, or with black text once open)
    DESKTOP_FIX = """
        dropdown > button, dropdown > button:checked, dropdown > button:backdrop,
        menubutton > button, menubutton > button:checked, menubutton > button:backdrop {
            color: @theme_fg_color; background-image: none; background-color: alpha(@theme_fg_color, 0.08); }
        dropdown > button:hover, menubutton > button:hover { background-color: alpha(@theme_fg_color, 0.15); }
        dropdown > button label, menubutton > button label,
        dropdown > button:checked label, menubutton > button:checked label { color: @theme_fg_color; }
        """

    def css(accent_hex, dark):
        # white text needs a darker accent on a light page (a pastel pink would be 2:1)
        colors = dict(PALETTES[dark], a=accent_hex,
                      primary="#" + accent_hex if dark else "shade(#%s, 0.72)" % accent_hex)
        return ("" if own_theme else DESKTOP_FIX) + """
        .freq { font-family: monospace; font-size: 1.25em; font-weight: bold; }
        /* a wider slider: easier to grab with a trackball */
        scrollbar.vertical slider { min-width: 10px; }
        scrollbar.horizontal slider { min-height: 10px; }
        .active-freq { color: #%(a)s; }
        .score-good { color: #%(good)s; }
        .score-ok { color: #%(ok)s; }
        .score-weak { color: #%(weak)s; }
        .score-bad { color: #%(bad)s; }
        /* an open drop-down / menu button keeps the text colour (some desktop themes paint it black) */
        dropdown > button:checked, dropdown > button:checked label, menubutton > button:checked,
        menubutton > button:checked label { color: inherit; }
        .badge { color: #%(a)s; font-weight: bold; }
        .dim { opacity: 0.65; }
        .status-title { font-size: 1.1em; font-weight: bold; }
        .card { padding: 10px 12px; border-radius: 8px; background: alpha(currentColor, 0.05); }
        .chip { padding: 2px 6px; border-radius: 8px; background: alpha(currentColor, 0.06); }
        .banner { padding: 8px 12px; border-radius: 8px; border: 1px solid #%(a)s; background: alpha(#%(a)s, 0.12); }
        button.listen { background-image: none; background-color: #%(a)s; color: #%(on_accent)s; font-weight: bold; }
        button.listen:hover { background-color: shade(#%(a)s, 1.1); }
        button.primary { background-image: none; background-color: %(primary)s; color: #FFFFFF; font-weight: bold; }
        button.primary:hover { background-color: shade(%(primary)s, 1.1); }
        button.danger { background-image: none; background-color: #%(danger)s; color: #FFFFFF; font-weight: bold; }
        button.danger:hover { background-color: shade(#%(danger)s, 1.1); }
        button.plain { background-image: none; background-color: alpha(currentColor, 0.12); color: inherit; }
        button.plain:hover { background-color: alpha(currentColor, 0.2); }
        /* greyed out when it cannot be used (Previous on the first page...): the colours above hid it */
        button.plain:disabled, button.primary:disabled, button.danger:disabled { opacity: 0.35; }
        .parasite { opacity: 0.6; }
        .params { font-family: monospace; font-size: 0.85em; }
        .transcript { font-style: italic; }
        .section { font-weight: bold; font-size: 1.05em; margin-top: 10px; }
        /* the playback progress, under the play button's text. No negative margin anywhere: GTK warns of
           a negative size ("reported min height -2"); the theme's -1 px side margins on the progress
           too. min-width 0: GTK's 150 px default, wider than a "Stop" button, left it undrawn */
        progressbar.play-progress { margin: 0; min-width: 0; min-height: 3px; }
        progressbar.play-progress > trough { margin: 0; min-width: 0; min-height: 3px; border: none;
                                             box-shadow: none; background-color: alpha(currentColor, 0.15); }
        progressbar.play-progress > trough > progress { margin: 0; min-width: 0; min-height: 3px;
                                                       background-image: none; border: none; box-shadow: none;
                                                       outline: none; border-radius: 2px;
                                                       background-color: #%(a)s; }
        .card-title { font-size: 1.15em; margin-top: 0; padding-bottom: 6px;
                      border-bottom: 1px solid alpha(currentColor, 0.15); }
        /* the spectra's fold arrow: a thin strip between the cards and the scan bar */
        button.fold { min-height: 0; padding: 0 24px; margin: -4px 0; }
        """ % colors

    def ago(t):
        d = int(time.time() - t)
        if d < 60:
            return T("L_SCN_AGO_S", d)
        if d < 3600:
            return T("L_SCN_AGO_MIN", d // 60)
        return fmt_time(t, DAY_FMT + " " + CLOCK_FMT)

    def duration(a, b):
        return fmt_secs((b or time.time()) - a)

    _durations = {}

    def wav_seconds(path):
        """Length of a WAV file, cached by path and size (a recording grows when a conversation resumes)."""
        try:
            key = (path, os.path.getsize(path))
        except OSError:
            return 0.0
        if key not in _durations:
            try:
                with wave.open(path, "rb") as w:
                    _durations[key] = w.getnframes() / w.getframerate()
            except (OSError, EOFError, wave.Error):
                _durations[key] = 0.0
        return _durations[key]

    def size_text(mb):
        """'60 MB', '1.1 GB' (the decimal separator of the language)."""
        if mb < 1000:
            return T("L_SCN_MB", round(mb))
        return T("L_SCN_GB", ("%.1f" % (mb / 1000)).replace(".", T("L_SCN_DECIMAL")))

    def short_secs(d):
        """'1,5 s' below 10 s (the decimal separator of the language), else as fmt_secs."""
        if d >= 10:
            return fmt_secs(d)
        return T("L_SCN_DUR_S_DEC", ("%.1f" % d).replace(".", T("L_SCN_DECIMAL")))

    def fmt_freq(f):
        """145.500 MHz / 531 kHz with the decimals the value needs (axis labels)."""
        unit, div = ("MHz", 1e6) if f >= 1e6 else ("kHz", 1e3)
        v = f / div
        d = next((d for d in range(7) if abs(round(v, d) - v) < 1e-9), 6)
        return "%.*f %s" % (d, v, unit)

    def describe_params(raw):
        """(short line, full detail) of the capture parameters stored as JSON."""
        try:
            p = json.loads(raw) if raw else None
        except ValueError:
            p = None
        if not p:
            return None, None
        demod = {"fm": "FM", "am": "AM", "ssb": "SSB"}.get(p.get("demod"), "-")
        gain = "%.1f dB" % p["gain"] if p.get("gain") is not None else T("L_SCN_GAIN_AUTO")
        lo, hi = p["window"]
        short = T("L_SCN_PARAMS_SHORT",
                  p["mode"], demod, lo / 1e6, hi / 1e6, p["tuned"] / 1e6, p["rate"] / 1e6, p["dwell"], gain,
                  p["threshold"], p["snr"], p["tx_s"], p["score"])
        lines = [
            T("L_SCN_PARAMS_FREQ", fmt_mhz(p["freq"]), p["mode"], demod),
            T("L_SCN_PARAMS_WINDOW", lo / 1e6, hi / 1e6, p["tuned"] / 1e6,
              T("L_SCN_PARAMS_DIRECT") if p.get("direct") else ""),
            T("L_SCN_PARAMS_DONGLE", p.get("device") or "?", p["rate"] / 1e6, gain, p["dwell"]),
            T("L_SCN_PARAMS_DETECT", p["threshold"], p["snr"], 100 * p["occupancy"], p["tx_s"], p["width_khz"]),
        ]
        if p.get("features"):
            dyn, mod, band = p["features"][:3]
            line = T("L_SCN_PARAMS_VOICE", p["score"], dyn, VOICE_DYN_DB, mod, VOICE_MOD_RATIO,
                     band, VOICE_BAND_RATIO)
            if len(p["features"]) > 3:
                line += T("L_SCN_PARAMS_VOICED", p["features"][3], VOICE_PITCH_RATIO)
            lines.append(line)
        return short, "\n".join(lines)

    def label(text, css=(), xalign=0.0, **kw):
        lb = Gtk.Label(label=text, xalign=xalign, **kw)
        for c in css:
            lb.add_css_class(c)
        return lb

    def fg_color(widget):
        """The widget's text colour: get_color() from GTK 4.10, the style context before (Debian 12: 4.8)."""
        if hasattr(widget, "get_color"):
            return widget.get_color()
        return widget.get_style_context().get_color()

    def check_label(cb, text, **kw):
        """A check button with a two-line, ellipsized label: set_child() from GTK 4.8, a plain label before
        (Ubuntu 22.04: 4.6)."""
        if hasattr(cb, "set_child"):
            cb.set_child(label(text, ellipsize=Pango.EllipsizeMode.END, **kw))
        else:
            cb.set_label(text)

    def icon_label(icon, text):
        box = Gtk.Box(spacing=6)
        box.append(Gtk.Image.new_from_icon_name(icon))
        if text:
            box.append(Gtk.Label(label=text))
        return box

    def icon_button(icon, text, tip=None, css="plain"):
        """A button with an icon before its text (the text hides on a narrow list: see App.set_compact)."""
        bt = Gtk.Button(valign=Gtk.Align.CENTER, tooltip_text=tip or text)
        bt.set_child(icon_label(icon, text))
        if css:
            bt.add_css_class(css)
        return bt

    def dropdown(items, selected=0, on_change=None):
        dd = Gtk.DropDown.new_from_strings(list(items))
        dd.set_selected(max(0, min(selected, len(items) - 1)))
        if on_change:
            dd.connect("notify::selected", lambda *_: on_change())
        return dd

    def color_button(hex_color, on_change):
        """A colour picker ('RRGGBB' in and out): ColorDialogButton on GTK >= 4.10, ColorButton before."""
        rgba = Gdk.RGBA()
        rgba.parse("#" + hex_color)
        to_hex = lambda c: "%02X%02X%02X" % tuple(int(round(v * 255)) for v in (c.red, c.green, c.blue))
        if hasattr(Gtk, "ColorDialogButton"):
            bt = Gtk.ColorDialogButton(dialog=Gtk.ColorDialog(with_alpha=False), valign=Gtk.Align.CENTER)
            bt.set_rgba(rgba)
            bt.connect("notify::rgba", lambda w, _p: on_change(to_hex(w.get_rgba())))
        else:
            bt = Gtk.ColorButton(rgba=rgba, use_alpha=False, valign=Gtk.Align.CENTER)
            bt.connect("color-set", lambda w: on_change(to_hex(w.get_rgba())))
        return bt

    def modal(parent, title, child):
        dlg = Gtk.Window(title=title, transient_for=parent, modal=True)
        dlg.set_child(child)
        return dlg

    def clear(box):
        while (child := box.get_first_child()) is not None:
            box.remove(child)

    def children(widget):
        child = widget.get_first_child()
        while child is not None:
            yield child
            child = child.get_next_sibling()

    class App(Gtk.Application):
        def __init__(self):
            super().__init__(application_id="io.github.bt0r.archangesdr",
                             flags=Gio.ApplicationFlags.DEFAULT_FLAGS)
            self.store = Store()
            self.bands = load_ranges()
            self.settings = load_settings()
            self.scanners = []         # one Scanner per receiver of the scan running
            self.scan_devs = []        # the receivers of the scan running or paused
            self.state = None          # ScanState of the scan running or paused
            self.player = None         # (process, file) of the capture being played
            self.play_t0, self.play_len, self.play_timer = 0.0, 1.0, None   # its progress (play_progress)
            self.cards = {}            # receiver id (None: no scan) → its "current scan" card
            self.devices = []
            self.after_stop = []
            self.win = None
            self.banner_timer = None   # GLib source that hides the "active frequency" banner
            self.ranges_dialog = None
            self.transcriber = None
            self.last_journal = 0
            self.list_rows = {}        # ListBox → {key: (signature, row)} (sync)
            self.play_buttons = []     # (button, file, text): their ▶ / ■ follows the player
            self.join_found = None     # {program id: installed}, looked up again at each refresh_lists
            self.fill_until, self.fill_done = 0, True   # sync: end of the time slice, every row built
            self.fill_more = None      # GLib source of the next slice
            self.log_page, self.rules_page_n, self.fav_page_n = 0, 0, 0     # the page shown of each list (0-based)
            self.log_filter = None     # the journal's filters: a change goes back to the first page
            self.rules_filter = None   # the interference's filters (its own, the journal's are not shared)
            self.compact = False       # action buttons as icons only (a narrow list)
            self.pagers = {}           # ListBox → (its pager, its scrolled window)

        FILL_SLICE_S = 0.1         # s of row building per refresh: shorter, GTK lays the list out again more often

        # Settings, theme -----------------------------------------------------------------------------
        def save(self, **fields):
            self.settings.update(fields)
            save_settings(self.settings)

        def tr_conf(self):
            return self.settings.setdefault("transcription", {})

        def save_tr(self, **fields):
            self.tr_conf().update(fields)
            save_settings(self.settings)
            if self.transcriber:
                self.transcriber.wake.set()

        def accent_hex(self):
            mode = self.settings.get("accent_mode", "pink")
            if mode == "custom" and re.fullmatch(r"[0-9A-Fa-f]{6}", self.settings.get("accent", "")):
                return self.settings["accent"]
            return DEFAULT_ACCENT

        def is_dark(self):
            theme = self.settings.get("theme", "dark")
            if theme in ("dark", "light"):
                return theme == "dark"
            # the desktop's: its prefer-dark setting, else the GNOME colour scheme
            st = Gtk.Settings.get_default()
            if st.get_property("gtk-application-prefer-dark-theme"):
                return True
            try:
                out = subprocess.run(["gsettings", "get", "org.gnome.desktop.interface", "color-scheme"],
                                     capture_output=True, text=True, timeout=2).stdout
                return "light" not in out
            except (OSError, subprocess.SubprocessError):
                return True

        def apply_theme(self):
            st = Gtk.Settings.get_default()
            theme = self.settings.get("theme", "dark")
            if st.find_property("gtk-interface-color-scheme"):     # GTK >= 4.20
                schemes = Gtk.InterfaceColorScheme
                st.set_property("gtk-interface-color-scheme", {"dark": schemes.DARK, "light": schemes.LIGHT}
                                .get(theme, getattr(schemes, "DEFAULT", schemes.DARK)))
            elif theme == "system":
                st.reset_property("gtk-application-prefer-dark-theme")
            else:
                st.set_property("gtk-application-prefer-dark-theme", theme == "dark")
            hx = self.accent_hex()
            self.accent = tuple(int(hx[k:k + 2], 16) / 255 for k in (0, 2, 4))
            self.css.load_from_data(css(hx, self.is_dark()).encode())
            for c in self.cards.values():
                c.area.queue_draw()
            if hasattr(self, "stats_area"):
                self.stats_area.queue_draw()

        def do_activate(self):
            if self.win:
                self.win.present()
                return
            self.css = Gtk.CssProvider()
            add = getattr(Gtk, "style_context_add_provider_for_display", None) or \
                Gtk.StyleContext.add_provider_for_display   # GTK < 4.10
            # above the user's gtk.css (USER priority): the app's own colours are not repainted by it
            add(Gdk.Display.get_default(), self.css, Gtk.STYLE_PROVIDER_PRIORITY_USER + 1)
            self.apply_theme()
            self.win = Gtk.ApplicationWindow(application=self, title=T("L_SCN_TITLE"))
            self.win.set_decorated(False)   # no title bar: i3 manages the window
            self.win.set_default_size(1280, 680)
            self.build()
            self.win.present()
            GLib.timeout_add_seconds(1, self.tick)
            try:    # GLib >= 2.80 moved it to GLibUnix; the old name is deprecated
                gi.require_version("GLibUnix", "2.0")
                from gi.repository import GLibUnix
                GLibUnix.signal_add(GLib.PRIORITY_DEFAULT, signal.SIGUSR1, self.on_usr1)
            except (ImportError, ValueError, AttributeError):
                GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGUSR1, self.on_usr1)
            self.transcriber = Transcriber(self.store, on_done=lambda did: GLib.idle_add(
                lambda: self.refresh_lists() and False))
            self.transcriber.start()
            # the lists are filled once the window has drawn itself: built before, their hundreds of rows
            # kept it black for seconds on a Raspberry Pi (CM4). A low-priority idle runs after the redraw.
            GLib.idle_add(lambda: self.refresh_lists() and False, priority=GLib.PRIORITY_LOW)
            threading.Thread(target=self.purge, daemon=True).start()

        def purge(self):
            """Retention: the old captures and recordings go once, at start (a thread: many files on an SD card)."""
            if self.store.purge(recording_conf()[0]):
                GLib.idle_add(lambda: self.refresh_lists() and False)

        # Construction --------------------------------------------------------------------------------
        @staticmethod
        def scroll_column(child):
            """A column that scrolls when the window is shorter than its content (a tiling window manager
            imposes the height of its tile; GTK would otherwise complain at every frame and cut it off)."""
            sw = scrolled(hscrollbar_policy=Gtk.PolicyType.NEVER, propagate_natural_width=True,
                                    vexpand=True)
            sw.set_child(child)
            return sw

        def build(self):
            root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin_top=10, margin_bottom=10,
                           margin_start=10, margin_end=10)
            # In-app alert of a new active frequency: notify-send often has no notification daemon to
            # talk to on the uConsole
            self.banner = Gtk.Revealer(transition_type=Gtk.RevealerTransitionType.SLIDE_DOWN, reveal_child=False)
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            box.add_css_class("banner")
            self.banner_title = label("", ["status-title", "active-freq"])
            self.banner_body = label("", ["dim"], ellipsize=Pango.EllipsizeMode.END, width_chars=10)
            box.append(self.banner_title)
            box.append(self.banner_body)
            self.banner.set_child(box)
            root.append(self.banner)

            # 1. The scan: one card per receiver, the whole width
            self.cards_grid = Gtk.Grid(column_spacing=8, row_spacing=8, column_homogeneous=True)
            root.append(self.cards_grid)
            # the spectra fold away (the status lines stay): room for the lists on a short screen
            self.graphs_btn = Gtk.Button(halign=Gtk.Align.CENTER)
            self.graphs_btn.add_css_class("flat")
            self.graphs_btn.add_css_class("fold")
            self.graphs_btn.connect("clicked", lambda *_: self.show_graphs(self.settings.get("graphs_hidden", False)))
            root.append(self.graphs_btn)
            self.set_cards([])
            self.show_graphs(not self.settings.get("graphs_hidden", False))
            self.substatus.set_text(T("L_SCN_IDLE_HINT"))

            # 2. The scan bar, in reading order: receivers, ranges / listen, threshold, Start
            bar = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
            bar.add_css_class("card")
            row1 = Gtk.Box(spacing=12)
            self.dev_box = Gtk.Box(spacing=6)
            row1.append(self.dev_box)
            self.ranges_btn = icon_button("view-list-symbolic", " ", T("L_SCN_RANGES_BTN_TIP"))
            self.ranges_btn.connect("clicked", lambda *_: self.open_ranges())
            row1.append(self.ranges_btn)
            bar.append(row1)
            row2 = Gtk.Box(spacing=12)
            self.dwell = Gtk.SpinButton.new_with_range(1.0, 10.0, 0.5)
            self.dwell.set_value(float(self.settings.get("dwell", 2.5)))
            self.dwell.set_digits(1)
            self.dwell.connect("value-changed", lambda w: (self.save(dwell=w.get_value()), self.update_estimate()))
            self.threshold = Gtk.SpinButton.new_with_range(4, 30, 1)
            self.threshold.set_value(float(self.settings.get("threshold", 8)))
            self.threshold.connect("value-changed", lambda w: self.save(threshold=w.get_value()))
            for text, w in ((T("L_SCN_DWELL"), self.dwell), (T("L_SCN_THRESHOLD"), self.threshold)):
                b = Gtk.Box(spacing=6)
                b.append(label(text, valign=Gtk.Align.CENTER))
                b.append(w)
                row2.append(b)
            self.estimate = label("", ["dim"], wrap=True, hexpand=True, valign=Gtk.Align.CENTER)
            row2.append(self.estimate)
            self.end_btn = Gtk.Button(label=T("L_SCN_FINISH"), valign=Gtk.Align.CENTER, visible=False)
            self.end_btn.add_css_class("plain")
            self.end_btn.set_tooltip_text(T("L_SCN_FINISH_TIP"))
            self.end_btn.connect("clicked", lambda *_: self.finish_paused())
            row2.append(self.end_btn)
            self.toggle = Gtk.Button(valign=Gtk.Align.CENTER)
            self.toggle.connect("clicked", self.on_toggle)
            self.set_button("start")
            row2.append(self.toggle)
            bar.append(row2)
            root.append(bar)
            self.rebuild_devices()

            # 3. The tabs
            self.tabs = Gtk.Notebook(vexpand=True)
            self.tabs.set_size_request(-1, 220)
            def tab(icon, text):
                box = Gtk.Box(spacing=6)
                box.append(Gtk.Image.new_from_icon_name(icon))
                box.text = Gtk.Label(label=text)
                box.append(box.text)
                return box
            log_tab, rules_tab = tab("archangesdr-journal-symbolic", T("L_SCN_TAB_LOG")), \
                tab("archangesdr-bug-symbolic", T("L_SCN_TAB_RULES"))
            self.journal_page = self.tabs.append_page(self.build_journal(), log_tab)
            self.rules_list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
            page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
            bar = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, max_children_per_line=12, column_spacing=8,
                              row_spacing=4, margin_start=8, margin_end=8, margin_top=6)
            self.rf_search = Gtk.SearchEntry(width_chars=26)
            if self.rf_search.find_property("placeholder-text"):
                self.rf_search.set_property("placeholder-text", T("L_SCN_F_SEARCH"))
            self.rf_search.connect("search-changed", lambda *_: self.refresh_lists())
            self.rf_dur = dropdown([T("L_SCN_F_DUR_ALL")] + [T("L_SCN_F_AT_LEAST", fmt_secs(d)) for d in DURATIONS[1:]],
                                  on_change=self.refresh_lists)
            self.rf_range = dropdown([T("L_SCN_F_RANGE_ALL")], on_change=self.refresh_lists)
            self.rf_snr = dropdown([T("L_SCN_F_SNR_ALL")] + [T("L_SCN_F_AT_LEAST", "%d dB" % v) for v in SNRS[1:]],
                                   on_change=self.refresh_lists)
            self.rf_score = dropdown([T("L_SCN_F_SCORE_ALL")] + [T("L_SCN_F_AT_LEAST", "%.1f" % v) for v in SCORES[1:]],
                                     on_change=self.refresh_lists)
            self.rf_scan = dropdown([T("L_SCN_F_SCAN_ALL")], on_change=self.refresh_lists)
            self.rf_scan_ids = []
            for w in (self.rf_search, self.rf_dur, self.rf_range, self.rf_snr, self.rf_score, self.rf_scan):
                bar.append(w)
            for c in children(bar):
                c.set_focusable(False)
            page.append(bar)
            hint_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            hint_box.append(label(T("L_SCN_RULES_HINT", BAN_PARASITE), ["dim"], wrap=True, margin_start=8,
                              margin_end=8, margin_top=6, margin_bottom=4))
            purge_btn = icon_button("user-trash-symbolic", T("L_SCN_RULES_PURGE"))
            purge_btn.connect("clicked", self.purge_parasites)
            hint_box.append(purge_btn)
            page.append(hint_box)
            page.append(self.paged(self.rules_list, self.set_rules_page))
            self.rf_range_items = []
            self.rebuild_rules_range()
            self.rules_page = self.tabs.append_page(page, rules_tab)
            fav_tab = tab("starred-symbolic", T("L_SCN_TAB_FAV"))
            self.fav_list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
            page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
            page.append(label(T("L_SCN_FAV_HINT", FAVORITE_WEIGHT), ["dim"], wrap=True, margin_start=8,
                              margin_end=8, margin_top=6, margin_bottom=4))
            page.append(self.paged(self.fav_list, self.set_fav_page))
            self.fav_page = self.tabs.append_page(page, fav_tab)
            self.stats_page = self.tabs.append_page(self.build_stats(), tab("archangesdr-chart-symbolic",
                                                                            T("L_SCN_TAB_STATS")))
            self.tabs.append_page(self.build_settings(), tab("archangesdr-settings-symbolic", T("L_SCN_TAB_SETTINGS")))
            self.tabs.connect("switch-page", lambda _n, _p, i: i == self.stats_page and
                              GLib.idle_add(lambda: self.refresh_stats(devices=True) and False))
            self.tabs.connect("switch-page", lambda _n, _p, i: i in (self.rules_page, self.fav_page) and
                              GLib.idle_add(lambda: self.refresh_lists() and False))
            self.journal_tab_label, self.rules_tab_label = log_tab.text, rules_tab.text
            self.fav_tab_label = fav_tab.text
            root.append(self.tabs)
            self.win.set_child(self.scroll_column(root))
            self.update_ranges_btn()

        def set_button(self, kind):
            """The Start / Stop / Resume button: icon, text, colour (white text on the accent)."""
            icon, key, cls = {"start": ("system-search-symbolic", "L_SCN_START", "primary"),
                              "stop": ("media-playback-stop-symbolic", "L_SCN_STOP", "danger"),
                              "resume": ("media-playback-start-symbolic", "L_SCN_RESUME", "primary")}[kind]
            for c in ("primary", "danger"):
                self.toggle.remove_css_class(c)
            self.toggle.add_css_class(cls)
            box = Gtk.Box(spacing=6)
            box.append(Gtk.Image.new_from_icon_name(icon))
            box.append(Gtk.Label(label=T(key)))
            self.toggle.set_child(box)

        def update_estimate(self):
            bands = [b for b in self.bands if b.enabled]
            n = sum(sum(1 for _ in b.hops()) for b in bands)
            k = max(1, sum(1 for d in self.devices if d["enabled"]))
            self.estimate.set_text(P("L_SCN_ESTIMATE", n, n, duration(0, ScanState(bands).estimate() / k)) +
                                   (T("L_SCN_ESTIMATE_DEVS", k) if k > 1 else "")
                                   if n else T("L_SCN_NO_RANGE_CHECKED"))

        def update_ranges_btn(self):
            n = sum(1 for b in self.bands if b.enabled)
            self.ranges_btn.get_child().get_last_child().set_label(P("L_SCN_RANGES_BTN", n, n))
            self.update_estimate()
            if hasattr(self, "f_range"):
                self.rebuild_range_filters()
            if hasattr(self, "rf_range"):
                self.rebuild_rules_range()

        def lock_ranges(self, locked):
            for w in (self.ranges_btn, self.dwell, self.threshold, self.dev_box, self.preset_btn):
                w.set_sensitive(not locked)

        # Receivers ----------------------------------------------------------------------------------
        def rebuild_devices(self):
            self.devices = receivers()
            box = self.dev_box
            clear(box)
            if not self.devices:
                box.append(label(T("L_SCN_NO_DEVICE"), ["dim"]))
            for d in self.devices:
                chip = Gtk.Box(spacing=2)
                chip.add_css_class("chip")
                cb = Gtk.CheckButton()
                hf = d["hf"] if d["hf"] is not None else d["tuner"] == 6 or "Blog V3" in d["label"]
                cov = coverage_text(d["tuner"], hf, d["coverage"], d["chip"]) or T("L_SCN_DEV_TUNER_UNKNOWN")
                check_label(cb, "%s\n%s" % (d["label"], cov), css=["dim"] if not d["enabled"] else [],
                            max_width_chars=28)
                cb.set_active(d["enabled"])
                cb.set_tooltip_text(T("L_SCN_DEV_TIP") + "\n" + T("L_SCN_DEV_LINE", d["serial"] or "-", cov))
                cb.connect("toggled", lambda w, d=d: self.toggle_device(d, w.get_active()))
                chip.append(cb)
                bt = Gtk.Button(icon_name="document-edit-symbolic", valign=Gtk.Align.CENTER,
                                tooltip_text=T("L_SCN_EDIT"))
                bt.add_css_class("flat")
                bt.connect("clicked", lambda _w, d=d: self.edit_device(d))
                chip.append(bt)
                box.append(chip)
            refresh = Gtk.Button(icon_name="view-refresh-symbolic", valign=Gtk.Align.CENTER,
                                 tooltip_text=T("L_SCN_DEVICES_REFRESH"))
            refresh.add_css_class("flat")
            refresh.connect("clicked", lambda *_: self.rebuild_devices())
            box.append(refresh)
            self.update_estimate()

        def toggle_device(self, d, active):
            d["enabled"] = active
            update_device_conf(d["id"], enabled=active)
            self.rebuild_devices()

        def edit_device(self, d):
            """Window for a receiver's name, gain and HF."""
            grid = Gtk.Grid(column_spacing=10, row_spacing=8, margin_top=14, margin_bottom=14, margin_start=14,
                            margin_end=14)
            dlg = modal(self.win, T("L_SCN_DEV_DIALOG"), grid)
            dlg.set_resizable(False)
            soapy_dev = d.get("backend") == "soapy"
            name = Gtk.Entry(text=d["label"], hexpand=True)
            # a SoapySDR receiver: its whole gain range (HackRF: 0 - 116 dB), learned at its first opening
            gain = Gtk.SpinButton.new_with_range(*((d["gain_range"] or (0, 120)) if soapy_dev else (0, 50)), 0.5)
            gain.set_value(float(d["gain"] if d["gain"] is not None else CONF["SDR_GAIN"] or 40))
            hf = dropdown([T("L_SCN_DEV_HF_AUTO"), T("L_SCN_DEV_HF_YES"), T("L_SCN_DEV_HF_NO")],
                          {None: 0, True: 1, False: 2}[d["hf"]])
            rows = [(T("L_SCN_DEV_NAME"), name), (T("L_SCN_DEV_GAIN"), gain)]
            if not soapy_dev:         # direct sampling / upconverter: a dongle's matter
                rows.append((T("L_SCN_DEV_HF"), hf))
            for i, (txt, w) in enumerate(rows):
                grid.attach(label(txt), 0, i, 1, 1)
                grid.attach(w, 1, i, 1, 1)
            hint = T("L_SCN_DEV_ID_SOAPY", d["id"], d["chip"]) if soapy_dev else \
                T("L_SCN_DEV_HF_HINT") + "\n" + T("L_SCN_DEV_ID", d["id"], d["index"])
            grid.attach(label(hint, ["dim"], wrap=True, max_width_chars=44), 0, 3, 2, 1)
            buttons = Gtk.Box(spacing=8, halign=Gtk.Align.END)
            cancel = Gtk.Button(label=T("L_SCN_CANCEL"))
            cancel.add_css_class("plain")
            ok = Gtk.Button(label=T("L_SCN_SAVE"))
            ok.add_css_class("primary")
            buttons.append(cancel)
            buttons.append(ok)
            grid.attach(buttons, 0, 4, 2, 1)

            def save(*_):
                update_device_conf(d["id"], label=name.get_text().strip() or None, gain=gain.get_value(),
                                   hf=None if soapy_dev else [None, True, False][hf.get_selected()])
                self.rebuild_devices()
                dlg.close()
            ok.connect("clicked", save)
            cancel.connect("clicked", lambda *_: dlg.close())
            dlg.present()

        # Ranges (modal) -----------------------------------------------------------------------------
        def open_ranges(self):
            """The ranges: tick the ones to scan, their colour in the statistics, add, edit, delete, reset."""
            outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin_top=12, margin_bottom=12,
                            margin_start=12, margin_end=12)
            dlg = modal(self.win, T("L_SCN_RANGES_DIALOG"), outer)
            dlg.set_default_size(620, 560)
            outer.append(label(T("L_SCN_RANGES_HINT"), ["dim"], wrap=True))
            self.range_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            sw = scrolled(vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER, min_content_height=200)
            sw.set_child(self.range_box)
            outer.append(sw)
            tools = Gtk.Box(spacing=8)
            add = icon_button("list-add-symbolic", T("L_SCN_ADD_RANGE").lstrip("+ "))
            add.connect("clicked", lambda *_: self.edit_range(None, dlg))
            reset = icon_button("view-refresh-symbolic", T("L_SCN_RESET"), T("L_SCN_RESET_TIP"))
            reset.connect("clicked", lambda *_: self.confirm_preset(dlg, CONF["REGION"]))
            close = Gtk.Button(label=T("L_SCN_CLOSE"), hexpand=True, halign=Gtk.Align.END)
            close.add_css_class("primary")
            close.connect("clicked", lambda *_: dlg.close())
            for w in (add, reset, close):
                tools.append(w)
            outer.append(tools)
            self.ranges_dialog = dlg
            dlg.connect("close-request", lambda *_: setattr(self, "ranges_dialog", None) or False)
            self.rebuild_ranges()
            dlg.present()

        def rebuild_ranges(self):
            self.update_ranges_btn()
            if not self.ranges_dialog:
                return
            box = self.range_box
            clear(box)
            # grouped by group (in order of appearance), then by frequency
            # favorites: the group's name of the current language, whatever the file says
            group = lambda b: T("L_SCN_FAV_GROUP") if b.favorite else b.section
            sections = list(dict.fromkeys([group(b) for b in self.bands if b.favorite] +   # favorites first
                                          [group(b) for b in self.bands]))
            section = None
            for b in sorted(self.bands, key=lambda b: (sections.index(group(b)), b.lo)):
                if group(b) != section:
                    section = group(b)
                    box.append(label(section.capitalize(), ["dim"], margin_top=8))
                row = Gtk.Box(spacing=6)
                n = sum(1 for _ in b.hops())
                cb = Gtk.CheckButton(hexpand=True)
                check_label(cb, "%s\n%s" % (b.label or b.section,
                                             P("L_SCN_RANGE_LINE", n, fmt_mhz(b.lo, 3), fmt_mhz(b.hi, 3), b.mode, n)),
                            width_chars=10)
                cb.set_active(b.enabled)
                cb.set_tooltip_text(T("L_SCN_RANGE_TIP", b.mode, T("L_SCN_RANGE_TIP_HF") if b.lo < 24e6 else ""))
                cb.connect("toggled", lambda w, b=b: self.toggle_range(b, w.get_active()))
                row.append(cb)
                colour = color_button(self.colors()[b.label], lambda hx, b=b: self.set_range_color(b, hx))
                colour.set_tooltip_text(T("L_SCN_RANGE_COLOR_TIP"))
                row.append(colour)
                for icon, tip, fn in (("document-edit-symbolic", T("L_SCN_EDIT"), self.edit_range),
                                      ("user-trash-symbolic", T("L_SCN_DELETE"), self.delete_range)):
                    bt = Gtk.Button(icon_name=icon, valign=Gtk.Align.CENTER, tooltip_text=tip)
                    bt.add_css_class("flat")
                    bt.connect("clicked", lambda _w, b=b, fn=fn: fn(b, self.ranges_dialog))
                    row.append(bt)
                box.append(row)
            if not self.bands:
                box.append(label(T("L_SCN_NO_RANGES", default_ranges_path()), ["dim"], wrap=True))

        def toggle_range(self, band, active):
            band.enabled = active
            save_ranges(self.bands)
            self.update_ranges_btn()

        def set_range_color(self, band, hx):
            band.color = hx
            save_ranges(self.bands)
            self.refresh_stats()

        def delete_range(self, band, _parent=None):
            if band.favorite:
                remove_favorite(self.bands, self.settings, band)
                self.favorites_changed(removed=band)
                return
            self.bands.remove(band)
            save_ranges(self.bands)
            self.rebuild_ranges()

        def confirm(self, parent, text, action_text, then):
            """A yes / no window; then() on yes."""
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin_top=14, margin_bottom=14,
                          margin_start=14, margin_end=14)
            dlg = modal(parent, T("L_SCN_TITLE"), box)
            dlg.set_resizable(False)
            box.append(label(text, wrap=True, max_width_chars=50))
            buttons = Gtk.Box(spacing=8, halign=Gtk.Align.END)
            no = Gtk.Button(label=T("L_SCN_CANCEL"))
            no.add_css_class("plain")
            yes = Gtk.Button(label=action_text)
            yes.add_css_class("danger")
            no.connect("clicked", lambda *_: dlg.close())
            yes.connect("clicked", lambda *_: (dlg.close(), then()))
            buttons.append(no)
            buttons.append(yes)
            box.append(buttons)
            dlg.present()

        def confirm_preset(self, parent, region, lang=None):
            bands = load_default_ranges(region, lang)
            if not bands:
                self.substatus.set_text(T("L_SCN_SHEET_MISSING", default_ranges_path(region, lang)))
                return

            def apply():
                self.bands = bands = with_favorites(bands, self.bands)     # a preset never wipes the favorites
                save_ranges(self.bands)
                self.rebuild_ranges()
                self.set_status.set_text(P("L_SCN_SET_PRESET_DONE", len(bands), len(bands)))
            self.confirm(parent, T("L_SCN_SET_PRESET_CONFIRM", len(self.bands), REGION_LABELS.get(region, region)),
                         T("L_SCN_SET_PRESET_REPLACE"), apply)

        def edit_range(self, band, parent=None):
            """Window to add / edit a range."""
            grid = Gtk.Grid(column_spacing=10, row_spacing=8, margin_top=14, margin_bottom=14, margin_start=14,
                            margin_end=14)
            dlg = modal(parent or self.win, T("L_SCN_RANGE_DIALOG"), grid)
            dlg.set_resizable(False)
            name = Gtk.Entry(text=band.label if band else "", hexpand=True,
                             placeholder_text=T("L_SCN_NAME_PLACEHOLDER"))
            lo = Gtk.SpinButton.new_with_range(0.1, 1766, 0.0125)
            hi = Gtk.SpinButton.new_with_range(0.1, 1766, 0.0125)
            for sb, v in ((lo, band.lo / 1e6 if band else 144.0), (hi, band.hi / 1e6 if band else 146.0)):
                sb.set_digits(4)
                sb.set_value(v)
            mode = dropdown(MODES, MODES.index(band.mode) if band and band.mode in MODES else 0)
            section = Gtk.Entry(text=band.section if band else T("L_SCN_MY_RANGES"))
            err = label("", ["dim"], wrap=True)
            for i, (txt, w) in enumerate(((T("L_SCN_NAME"), name), (T("L_SCN_FROM"), lo), (T("L_SCN_TO"), hi),
                                          (T("L_SCN_MODE"), mode), (T("L_SCN_GROUP"), section))):
                grid.attach(label(txt), 0, i, 1, 1)
                grid.attach(w, 1, i, 1, 1)
            grid.attach(label(T("L_SCN_MODES_HINT"), ["dim"], wrap=True, max_width_chars=40), 0, 5, 2, 1)
            grid.attach(err, 0, 6, 2, 1)
            buttons = Gtk.Box(spacing=8, halign=Gtk.Align.END)
            cancel = Gtk.Button(label=T("L_SCN_CANCEL"))
            cancel.add_css_class("plain")
            ok = Gtk.Button(label=T("L_SCN_SAVE"))
            ok.add_css_class("primary")
            buttons.append(cancel)
            buttons.append(ok)
            grid.attach(buttons, 0, 7, 2, 1)

            def save(*_):
                a, b = lo.get_value() * 1e6, hi.get_value() * 1e6
                if b <= a:
                    err.set_text(T("L_SCN_ERR_END"))
                    return
                if not name.get_text().strip():
                    err.set_text(T("L_SCN_ERR_NAME"))
                    return
                new = Band(a, b, name.get_text().strip(), MODES[mode.get_selected()],
                           section.get_text().strip() or T("L_SCN_MY_RANGES"), band.enabled if band else True,
                           band.color if band else None, band.favorite if band else None)
                if band:
                    self.bands[self.bands.index(band)] = new
                else:
                    self.bands.append(new)
                save_ranges(self.bands)
                self.rebuild_ranges()
                dlg.close()

            ok.connect("clicked", save)
            cancel.connect("clicked", lambda *_: dlg.close())
            dlg.present()

        # Cards ---------------------------------------------------------------------------------------
        def set_cards(self, devs):
            """One "current scan" card per receiver; a single one, without a title, when idle."""
            grid = self.cards_grid
            clear(grid)
            self.cards = {}
            cols = 1 if len(devs) <= 1 else 2
            for i, d in enumerate(devs or [None]):
                c = types.SimpleNamespace(spectrum=None, signals=[], dev=d["id"] if d else None)
                box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, hexpand=True)
                box.add_css_class("card")
                if len(devs) > 1:
                    box.append(label(d["label"], ["dim", "params"], ellipsize=Pango.EllipsizeMode.END, width_chars=10))
                c.status = label(T("L_SCN_STOPPED"), ["status-title"], ellipsize=Pango.EllipsizeMode.END,
                                 width_chars=10)
                c.substatus = label("", ["dim"], wrap=True)
                c.progress = Gtk.ProgressBar()
                c.area = Gtk.DrawingArea(content_height=150 if len(devs) <= 2 else 100, hexpand=True,
                                         visible=not self.settings.get("graphs_hidden", False))
                c.area.set_draw_func(lambda a, cr, w, h, c=c: self.draw_spectrum(c, a, cr, w, h))
                for w in (c.status, c.substatus, c.progress, c.area):
                    box.append(w)
                grid.attach(box, i % cols, i // cols, 1, 1)
                self.cards[c.dev] = c
            first = next(iter(self.cards.values()))
            self.status, self.substatus, self.progress = first.status, first.substatus, first.progress

        def card(self, dev):
            return self.cards.get(dev) or next(iter(self.cards.values()))

        def show_graphs(self, shown):
            if shown == self.settings.get("graphs_hidden", False):
                self.save(graphs_hidden=not shown)
            for c in self.cards.values():
                c.area.set_visible(shown)
            self.graphs_btn.set_icon_name("pan-up-symbolic" if shown else "pan-down-symbolic")
            self.graphs_btn.set_tooltip_text(T("L_SCN_GRAPHS_HIDE") if shown else T("L_SCN_GRAPHS_SHOW"))

        # Scan ----------------------------------------------------------------------------------------
        def running(self):
            return any(sc.is_alive() for sc in self.scanners)

        def on_toggle(self, *_):
            if self.running():
                self.stop_scan()
            elif self.state is not None:
                self.run_scanner()          # resume after "Join"
            else:
                self.start_scan()

        def start_scan(self):
            bands = [b for b in self.bands if b.enabled]
            if not bands:
                self.substatus.set_text(T("L_SCN_CHECK_ONE"))
                return
            self.rebuild_devices()
            if not self.devices:
                self.substatus.set_text(T("L_SCN_ERR_NO_DONGLE"))
                return
            self.scan_devs = [d for d in self.devices if d["enabled"]]
            if not self.scan_devs:
                self.substatus.set_text(T("L_SCN_CHECK_DEVICE"))
                return
            self.state = ScanState(bands, dwell=self.dwell.get_value(), threshold=self.threshold.get_value())
            self.state.auto_ban = self.settings.get("auto_ban", True)     # the scan thread reads it
            self.run_scanner()

        def run_scanner(self):
            # The dongles serve only one app at a time: free what the SDR menu or "Join" started
            for p in ("gqrx", "sdrpp", "rtl_fm", "rtl_power", "rtl_433", "rtl_airband", "acarsdec", "dumpvdl2",
                      "AIS-catcher", "direwolf", "welle-io", "satdump", "satdump-ui"):
                run_quiet(["pkill", "-x", p])
            # Python programs: their process name is python3, match the command line (neither pattern
            # appears in this script's own command line)
            self.stop_joined()
            for pattern in ("auto_rx.py", "scripts/band-scan"):
                run_quiet(["pkill", "-f", pattern])
            time.sleep(0.5)
            # a dongle plugged in another port since the pause has another index: found again by its id
            plugged = {d["id"]: d for d in receivers()}
            devs = [dict(d, index=plugged[d["id"]]["index"], args=plugged[d["id"]].get("args"))
                    for d in self.scan_devs if d["id"] in plugged]
            missing = [d["label"] for d in self.scan_devs if d["id"] not in plugged]
            if not devs:
                self.substatus.set_text(T("L_SCN_DEV_MISSING", ", ".join(missing)))
                return
            self.state.paused = False
            self.state.errors = []
            self.set_cards(devs)
            idle = lambda fn: (lambda *a: GLib.idle_add(lambda: fn(*a) and False))
            self.scanners = [Scanner(self.state, self.store, d, callbacks={
                "on_start": idle(self.on_start), "on_tune": idle(self.on_tune), "on_window": idle(self.on_window),
                "on_hit": idle(self.on_hit), "on_record": idle(self.on_record), "on_end": idle(self.on_end)})
                for d in devs]
            for sc in self.scanners:
                sc.start()
                self.card(sc.dev).status.set_text(T("L_SCN_OPENING"))
            if missing:
                self.substatus.set_text(T("L_SCN_DEV_MISSING", ", ".join(missing)))
            self.set_button("stop")
            self.end_btn.set_visible(False)
            self.lock_ranges(True)

        def stop_scan(self):
            for sc in self.scanners:
                if sc.is_alive():
                    sc.stop()
                    self.card(sc.dev).status.set_text(T("L_SCN_STOPPING"))

        def pause_scan(self, then=None):
            """Frees the dongles while keeping the sweep plan; then() is called once they are free."""
            if then:
                self.after_stop.append(then)
            if self.running():
                for sc in self.scanners:
                    if sc.is_alive():
                        sc.pause()
                        self.card(sc.dev).status.set_text(T("L_SCN_PAUSING"))
            else:
                todo, self.after_stop = self.after_stop, []
                for fn in todo:
                    fn()

        def finish_paused(self):
            st = self.state
            if st is not None and not self.running():
                self.store.end_scan(st.scan_id, st.passes, st.done)
            self.state = None
            self.scanners = []
            self.end_scan_ui(None)

        def on_usr1(self):
            self.pause_scan()     # another app needs the dongle: the scan can be resumed
            return True

        def on_start(self, dev, scan_id, name):
            self.card(dev).substatus.set_text(T("L_SCN_SCAN_DONGLE", scan_id, name or "RTL-SDR"))
            self.refresh_lists()

        def on_tune(self, dev, band, lo, hi, i, n, passes, phase):
            c = self.card(dev)
            c.status.set_markup('<span foreground="#%s">●</span> %s %s – %s     %s' % (
                self.accent_hex(), GLib.markup_escape_text(T({"survey": "L_SCN_PHASE_SURVEY",
                                                              "record": "L_SCN_PHASE_RECORD",
                                                              "revisit": "L_SCN_PHASE_REVISIT"}
                                                             .get(phase, "L_SCN_PHASE_LISTEN"))),
                fmt_mhz(lo, 3), fmt_mhz(hi, 3), GLib.markup_escape_text(band.label or band.section)))
            c.progress.set_fraction(i / n)
            c.progress.set_text(T("L_SCN_PROGRESS", passes + 1, i + 1, n))
            c.progress.set_show_text(True)

        def on_window(self, dev, band, lo, hi, spectrum, signals, ignored):
            c = self.card(dev)
            c.spectrum, c.signals = (spectrum, lo, hi), signals
            voice = sum(s["voice"] for s in signals)
            n = len(signals)
            sid = self.state.scan_id if self.state else 0
            if band.mode == "WFM":
                c.substatus.set_text(P("L_SCN_SUB_STATIONS", n, sid, n))
            elif signals and signals[0].get("candidate"):
                todo = sum(not x["quiet"] for x in signals)
                c.substatus.set_text(P("L_SCN_SUB_SPOTTED", n, sid, n) + T("L_SCN_SUB_TODO", todo) +
                                     P("L_SCN_SUB_MUTED", n - todo, n - todo))
            else:
                c.substatus.set_text(P("L_SCN_SUB_SIGNALS", n, sid, n, voice) +
                                     P("L_SCN_SUB_IGNORED", ignored, ignored))
            c.area.queue_draw()
            if self.f_parasites.get_active() and n > voice and not signals[0].get("candidate"):
                self.refresh_lists()

        def on_hit(self, dev, sig, band, new):
            if new and not sig.get("station"):     # no alert for every FM radio
                title = T("L_SCN_NOTIFY_TITLE", fmt_mhz(sig["freq"]))
                body = "%s   %s   +%.0f dB" % (band.label or band.section, sig["mode"], sig["snr"])
                if len(self.scanners) > 1:
                    body += "   " + next((d["label"] for d in self.scan_devs if d["id"] == dev), dev)
                notify(title, body)
                self.show_banner(title, body)
                if sig["voice"] and sig.get("audio") is not None and recording_conf()[2]:
                    self.play_alert(sig["audio"])
            if new and sig["voice"] and not sig.get("station"):
                fav = auto_favorite(self.store, self.bands, self.settings, sig["freq"], band.label, sig["mode"])
                if fav is not None:
                    self.favorites_changed(added=fav)        # scanned more often from now on
                    self.show_banner(T("L_SCN_FAV_ADDED", fmt_mhz(sig["freq"])),
                                     T("L_SCN_FAV_ADDED_BODY", FAVORITE_AUTO_N))
            self.refresh_lists()

        def play_alert(self, preview):
            """New activity: a chime, then its 2.5 s preview; nothing if something is already playing (never
            cut what the user listens to, nor the alert of another receiver)."""
            if self.player and self.player[0].poll() is None:
                return
            self.player = None
            path = os.path.join(DATA_DIR, "alert.wav")
            try:
                write_wav(path, alert_audio(preview))
            except OSError:
                return
            self.play_clip(path)

        def on_record(self, dev, band, lo, hi, spectrum, signals, recs, done):
            if done:
                self.refresh_lists()      # the "Play recording" buttons
                return
            c = self.card(dev)
            c.spectrum, c.signals = (spectrum, lo, hi), signals
            c.substatus.set_text("   ".join(
                T("L_SCN_SUB_RECORDING", fmt_mhz(f), fmt_secs(seconds)) +
                (T("L_SCN_SUB_REC_SILENT", silent, RECORD_SILENCE_S) if silent >= 1 else "")
                if live else T("L_SCN_SUB_REC_DONE", fmt_mhz(f), fmt_secs(seconds))
                for f, seconds, silent, live in recs))
            c.area.queue_draw()

        def show_banner(self, title, body):
            """Shows the latest new active frequency at the top of the window for 15 s."""
            self.banner_title.set_text(title)
            self.banner_body.set_text(body)
            self.banner.set_reveal_child(True)
            if self.banner_timer:
                GLib.source_remove(self.banner_timer)

            def hide():
                self.banner_timer = None
                self.banner.set_reveal_child(False)
                return False
            self.banner_timer = GLib.timeout_add_seconds(15, hide)

        def on_end(self, dev, error, paused):
            c = self.card(dev)
            if error:                 # this receiver stops, the others carry on
                c.status.set_text(T("L_SCN_DEV_STOPPED"))
                c.substatus.set_text(T("L_SCN_ERROR", error))
            if self.running():
                return
            st = self.state
            if st is not None and st.paused and not (st.errors and len(st.errors) == len(self.scanners)):
                self.set_button("resume")
                self.end_btn.set_visible(True)
                for c in self.cards.values():
                    if not c.status.get_text().startswith(T("L_SCN_DEV_STOPPED")):
                        c.status.set_text(T("L_SCN_PAUSED", st.scan_id))
                        c.substatus.set_text(T("L_SCN_RESUME_HINT", st.passes + 1))
                self.refresh_lists()
            else:
                self.state = None
                self.end_scan_ui(error)
            todo, self.after_stop = self.after_stop, []
            for fn in todo:
                fn()

        def end_scan_ui(self, error):
            self.set_button("start")
            self.end_btn.set_visible(False)
            for c in self.cards.values():
                c.progress.set_fraction(0)
                c.progress.set_show_text(False)
                if not c.status.get_text().startswith(T("L_SCN_DEV_STOPPED")):
                    c.status.set_text(T("L_SCN_STOPPED"))
            self.lock_ranges(False)
            self.refresh_lists()

        def tick(self):
            # playback ends; every 15 s the journal is checked (an "active" badge goes; redrawn only if changed)
            if self.player and self.player[0].poll() is not None:
                self.player = None
                self.update_play_buttons()
            elif time.time() - self.last_journal > 15:
                self.refresh_lists()
            return True

        # Join / play back ----------------------------------------------------------------------------
        def join_conf(self):
            return self.settings.setdefault("join", {})

        def join_programs(self):
            """[(id, name, available)]: the built-in ones, then the user's commands ("cmd:<n>"). Which programs
            are installed is looked up once per refresh of the lists (PATH searched for each row otherwise)."""
            if self.join_found is None:
                self.join_found = {pid: bool(shutil.which(exe)) for pid, _, exe in JOIN_PROGRAMS}
            out = [(pid, name, self.join_found[pid]) for pid, name, _ in JOIN_PROGRAMS]
            for i, c in enumerate(self.join_conf().get("commands", [])):
                if c.get("command"):
                    out.append(("cmd:%d" % i, c.get("name") or T("L_SCN_JOIN_CMD_N", i + 1), True))
            return out

        def join_default(self):
            ids = [p[0] for p in self.join_programs()]
            pid = self.join_conf().get("program", "gqrx")
            return pid if pid in ids else "gqrx"

        def join(self, freq, mode, device=None, program=None):
            """Pauses the scan (the dongle is freed) and opens the frequency in the program chosen, on the
            receiver that heard it (its index now)."""
            self.stop_clip()
            program = program or self.join_default()
            name = dict((p[0], p[1]) for p in self.join_programs()).get(program, program)
            if self.running():
                self.substatus.set_text(T("L_SCN_JOINING", fmt_mhz(freq), mode, name))
            dev = next((d for d in list_devices() if d["id"] == device), None)
            index = dev["index"] if dev else None
            gain = load_device_conf().get(device or "", {}).get("gain")
            values = join_values(freq, mode, index, dev["serial"] if dev else None, gain)

            def start():
                ok = True
                if program == "gqrx":
                    ok = open_gqrx(freq, mode, gqrx_input(dev) if dev else None)
                elif program == "sdrpp":
                    ok = open_sdrpp(freq, mode)
                else:
                    if program == "rtl_fm":
                        command = RTL_FM_COMMAND
                    else:
                        cmds = self.join_conf().get("commands", [])
                        k = int(program.split(":")[1])
                        command = cmds[k]["command"] if k < len(cmds) else ""
                    self.join_proc = run_command(fill_template(command, values)) if command else None
                    ok = self.join_proc is not None
                if not ok:
                    self.substatus.set_text(T("L_SCN_JOIN_FAILED", name))
            self.pause_scan(then=start)

        def stop_joined(self):
            """The command "Join" started (rtl_fm, a user command) stops when the scan resumes: the dongle."""
            proc, self.join_proc = getattr(self, "join_proc", None), None
            if proc and proc.poll() is None:
                try:
                    os.killpg(proc.pid, signal.SIGTERM)
                except OSError:
                    pass

        def join_button(self, r):
            """Join (the default program) and ▾ for another one."""
            box = Gtk.Box(valign=Gtk.Align.CENTER)
            box.add_css_class("linked")
            name = dict((p[0], p[1]) for p in self.join_programs()).get(self.join_default(), "")
            bt = Gtk.Button(label=T("L_SCN_JOIN"))
            bt.add_css_class("listen")
            bt.set_tooltip_text(T("L_SCN_JOIN_TIP", fmt_mhz(r["freq"]), r["mode"], name))
            bt.connect("clicked", lambda *_: self.join(r["freq"], r["mode"], r["device"]))
            box.append(bt)

            def menu(more):
                """The ▾ menu, built at its first opening: one popover per row cost half of the log's building."""
                if more.get_popover() is not None:
                    return
                items = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, margin_top=6, margin_bottom=6,
                                margin_start=6, margin_end=6)
                pop = Gtk.Popover(child=items)
                for pid, pname, available in self.join_programs():
                    item = Gtk.Button(label=pname if available else T("L_SCN_JOIN_MISSING", pname),
                                      sensitive=available)
                    item.add_css_class("flat")
                    item.get_child().set_xalign(0)
                    item.connect("clicked", lambda _w, pid=pid: (pop.popdown(),
                                                                 self.join(r["freq"], r["mode"], r["device"], pid)))
                    items.append(item)
                more.set_popover(pop)
            more = Gtk.MenuButton(icon_name="pan-down-symbolic", tooltip_text=T("L_SCN_JOIN_WITH"))
            more.set_create_popup_func(menu)
            more.get_first_child().add_css_class("listen")      # the button inside the menu button
            box.append(more)
            return box

        def stop_clip(self):
            if self.player:
                self.player[0].terminate()
                self.player = None

        def play_clip(self, path):
            playing = self.player and self.player[1] == path
            self.stop_clip()
            if not playing:
                for cmd in (["pw-play"], ["paplay"], ["aplay", "-q"]):
                    try:
                        self.player = (subprocess.Popen(cmd + [path], stdout=subprocess.DEVNULL,
                                                        stderr=subprocess.DEVNULL), path)
                        break
                    except FileNotFoundError:
                        continue
            if self.player:
                # the players say nothing of their position: the time elapsed over the file's length
                self.play_t0, self.play_len = time.monotonic(), max(wav_seconds(path), 0.1)
                if not self.play_timer:
                    self.play_timer = GLib.timeout_add(100, self.play_progress)
            self.update_play_buttons()

        def play_progress(self):
            """The progress bar of the button(s) of the file playing, every 100 ms while it plays."""
            if self.player and self.player[0].poll() is not None:
                self.player = None
                self.update_play_buttons()
            if not self.player:
                self.play_timer = None
                return False
            frac = min(1.0, (time.monotonic() - self.play_t0) / self.play_len)
            for bt, path, _ in self.play_buttons:
                if path == self.player[1] and getattr(bt, "bar", None) is not None:
                    bt.bar.set_fraction(frac)
            return True

        def play_button(self, path, text, tip, icon="media-playback-start-symbolic"):
            """<icon> <text>, or ■ Stop while that file plays."""
            bt = icon_button(icon, text, tip)
            bt.connect("clicked", lambda *_: self.play_clip(path))
            bt.playing, bt.idle_icon, bt.bar = False, icon, None
            bt.icon = bt.get_child().get_first_child()
            bt.text = bt.icon.get_next_sibling()
            self.play_buttons.append((bt, path, text))
            self.set_play_icon(bt, path, text)
            return bt

        def set_play_icon(self, bt, path, text):
            """▶ / ■ changed in place: a new child per button doubled the cost of the rows (seconds on a CM4)."""
            playing = bool(self.player and self.player[1] == path)
            if bt.playing == playing:
                return
            bt.playing = playing
            bt.icon.set_from_icon_name("media-playback-stop-symbolic" if playing else bt.idle_icon)
            bt.text.set_text(T("L_SCN_PLAYING_STOP") if playing else text)
            if playing and bt.bar is None:
                # the progress bar, under the text, added at the first playing (one per row built in
                # advance would cost the rows)
                content = bt.get_child()
                bt.set_child(None)
                column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
                column.append(content)
                bt.bar = Gtk.ProgressBar(can_target=False)
                bt.bar.add_css_class("play-progress")
                column.append(bt.bar)
                bt.set_child(column)
                bt.content = content
            if bt.bar is not None:
                bt.bar.set_fraction(0)
                bt.bar.set_visible(playing)

        def update_play_buttons(self):
            """The play buttons follow the player in place: rebuilding their rows would take the focus (and
            the scroll position) away from the button just clicked."""
            for bt, path, text in self.play_buttons:
                self.set_play_icon(bt, path, text)

        def reveal(self, path):
            """Opens the file manager on the file, selected (FileManager1 over D-Bus: Nautilus, Dolphin,
            Thunar, Nemo, PCManFM...), else its folder with xdg-open."""
            def fallback():
                if not launch(["xdg-open", os.path.dirname(path)]):
                    self.substatus.set_text(T("L_SCN_NO_FILE_MANAGER", path))

            def done(bus, res):
                try:
                    bus.call_finish(res)
                except GLib.Error:
                    fallback()
            try:
                bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
            except GLib.Error:
                return fallback()
            bus.call("org.freedesktop.FileManager1", "/org/freedesktop/FileManager1", "org.freedesktop.FileManager1",
                     "ShowItems", GLib.Variant("(ass)", ([Gio.File.new_for_path(path).get_uri()], "")), None,
                     Gio.DBusCallFlags.NONE, 5000, None, done)

        def reveal_button(self, *paths):
            """'Open' for the first existing file of paths (the long recording, else the capture)."""
            path = next((f for f in paths if f and os.path.exists(f)), None)
            if not path:
                return None
            bt = icon_button("folder-open-symbolic", T("L_SCN_OPEN"), T("L_SCN_REVEAL_TIP", path))
            bt.connect("clicked", lambda *_: self.reveal(path))
            return bt

        def transcribe_button(self, did, again):
            """'Transcribe' and its popover: the language (or detected), then go."""
            mb = Gtk.MenuButton(valign=Gtk.Align.CENTER,
                                tooltip_text=T("L_SCN_TR_AGAIN") if again else T("L_SCN_TR_BTN"))
            mb.set_child(icon_label("insert-text-symbolic", T("L_SCN_TR_BTN")))
            mb.add_css_class("plain")

            def menu(mb):
                """Built at its first opening (a drop-down of 17 languages per row otherwise)."""
                if mb.get_popover() is not None:
                    return
                box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin_top=8, margin_bottom=8,
                              margin_start=8, margin_end=8)
                box.append(label(T("L_SCN_TR_LANG")))
                langs = [None] + list(TRANSCRIBE_LANGS)
                dd = dropdown([T("L_SCN_TR_AUTO")] + [LANG_LABELS.get(l, l) for l in TRANSCRIBE_LANGS])
                box.append(dd)
                go = icon_button("media-playback-start-symbolic", T("L_SCN_TR_GO"), css="primary")
                box.append(go)
                pop = Gtk.Popover(child=box)

                def start(*_):
                    pop.popdown()
                    self.store.request_transcript(did, langs[dd.get_selected()])
                    if self.transcriber:
                        self.transcriber.wake.set()
                    self.refresh_lists()
                go.connect("clicked", start)
                mb.set_popover(pop)
            mb.set_create_popup_func(menu)
            return mb

        # Journal -------------------------------------------------------------------------------------
        def build_journal(self):
            page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            bar = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, max_children_per_line=12, column_spacing=8,
                              row_spacing=4, margin_start=8, margin_end=8, margin_top=6)
            self.f_search = Gtk.SearchEntry(width_chars=26)
            if self.f_search.find_property("placeholder-text"):     # not on every GTK 4 version
                self.f_search.set_property("placeholder-text", T("L_SCN_F_SEARCH"))
            self.f_search.connect("search-changed", lambda *_: self.refresh_lists())
            self.f_parasites = Gtk.CheckButton(label=T("L_SCN_SHOW_PARASITES"))
            self.f_parasites.set_tooltip_text(T("L_SCN_PARASITES_TIP"))
            self.f_parasites.connect("toggled", lambda *_: self.refresh_lists())
            self.f_dur = dropdown([T("L_SCN_F_DUR_ALL")] + [T("L_SCN_F_AT_LEAST", fmt_secs(d)) for d in DURATIONS[1:]],
                                  on_change=self.refresh_lists)
            self.f_dur.set_tooltip_text(T("L_SCN_F_DUR_TIP"))
            self.f_range = dropdown([T("L_SCN_F_RANGE_ALL")], on_change=self.refresh_lists)
            self.f_snr = dropdown([T("L_SCN_F_SNR_ALL")] + [T("L_SCN_F_AT_LEAST", "%d dB" % v) for v in SNRS[1:]],
                                  on_change=self.refresh_lists)
            self.f_score = dropdown([T("L_SCN_F_SCORE_ALL")] + [T("L_SCN_F_AT_LEAST", "%.1f" % v) for v in SCORES[1:]],
                                    on_change=self.refresh_lists)
            self.f_score.set_tooltip_text(T("L_SCN_F_SCORE_TIP"))
            self.f_scan = dropdown([T("L_SCN_F_SCAN_ALL")], on_change=self.refresh_lists)
            self.f_scan_ids = []
            for w in (self.f_search, self.f_parasites, self.f_dur, self.f_range, self.f_snr, self.f_score, self.f_scan):
                bar.append(w)
            for c in children(bar):
                c.set_focusable(False)
            page.append(bar)
            self.journal_summary = label("", ["dim"], margin_start=10)
            page.append(self.journal_summary)
            self.log_list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
            page.append(self.paged(self.log_list, self.set_log_page))
            self.f_range_items = []
            self.rebuild_range_filters()
            return page

        def paged(self, listbox, on_page):
            """The list in its scrolled window, its pager below (outside the scrolled window: always in
            sight), and a probe of its width (the DrawingArea's resize signal, GTK 4.0+: no window-size
            signal fits a tiling window manager)."""
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
            probe = Gtk.DrawingArea(hexpand=True, content_height=1)
            probe.connect("resize", lambda _w, width, _h: self.set_compact(width < COMPACT_W))
            box.append(probe)
            pager = self.pager(on_page)
            sw = scrolled(vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER)
            sw.set_child(listbox)
            box.append(sw)
            box.append(pager)
            self.pagers[listbox] = (pager, sw)
            return box

        def pager(self, on_page):
            """‹ Previous  1 … 4 5 6 … 12  Next ›, hidden while everything fits on one page."""
            box = Gtk.Box(spacing=4, halign=Gtk.Align.CENTER, margin_top=4, margin_bottom=4, visible=False)
            box.prev = icon_button("go-previous-symbolic", T("L_SCN_PAGE_PREV"))
            box.next = icon_button("go-next-symbolic", T("L_SCN_PAGE_NEXT"))
            box.nums = Gtk.Box(spacing=2)
            box.state = (0, 1)
            box.prev.connect("clicked", lambda *_: on_page(box.state[0] - 1))
            box.next.connect("clicked", lambda *_: on_page(box.state[0] + 1))
            for w in (box.prev, box.nums, box.next):
                box.append(w)
            self.apply_compact(box)
            return box

        def update_pagers(self, listbox, page, pages):
            box = self.pagers[listbox][0]
            box.set_visible(pages > 1)
            if box.state != (page, pages):
                box.state = (page, pages)
                box.prev.set_sensitive(page > 0)
                box.next.set_sensitive(page < pages - 1)
                while (c := box.nums.get_first_child()) is not None:
                    box.nums.remove(c)
                for p in page_numbers(page, pages):
                    if p is None:
                        box.nums.append(label("…", ["dim"], valign=Gtk.Align.CENTER))
                        continue
                    bt = Gtk.Button(label=str(p + 1), valign=Gtk.Align.CENTER)
                    bt.add_css_class("primary" if p == page else "plain")
                    bt.connect("clicked", lambda _w, p=p: self.go_page(listbox, p))
                    box.nums.append(bt)

        def go_page(self, listbox, page):
            {self.log_list: self.set_log_page, self.rules_list: self.set_rules_page,
             self.fav_list: self.set_fav_page}[listbox](page)

        def set_log_page(self, page):
            self.log_page = max(0, page)
            self.refresh_lists()
            self.pagers[self.log_list][1].get_vadjustment().set_value(0)     # the new page from its top

        def set_rules_page(self, page):
            self.rules_page_n = max(0, page)
            self.refresh_lists()
            self.pagers[self.rules_list][1].get_vadjustment().set_value(0)

        def set_fav_page(self, page):
            self.fav_page_n = max(0, page)
            self.refresh_lists()
            self.pagers[self.fav_list][1].get_vadjustment().set_value(0)

        def set_compact(self, compact):
            if compact == self.compact:
                return
            self.compact = compact
            for listbox, (pager, _) in self.pagers.items():
                for w in (listbox, pager):
                    self.apply_compact(w)

        def apply_compact(self, widget):
            """The action buttons under widget: icon and text, or the icon alone on a narrow list."""
            stack = [widget]
            while stack:
                w = stack.pop()
                if isinstance(w, (Gtk.Button, Gtk.MenuButton)) and w.has_css_class("plain") or \
                        isinstance(w, Gtk.Button) and w.has_css_class("primary"):
                    box = w.get_child()
                    box = getattr(w, "content", None) or box  # a play button that has played: its row
                    if isinstance(box, Gtk.Box) and isinstance(box.get_first_child(), Gtk.Image):
                        text = box.get_first_child().get_next_sibling()
                        if text is not None:
                            text.set_visible(not self.compact)
                        continue
                c = w.get_first_child()
                while c is not None:
                    stack.append(c)
                    c = c.get_next_sibling()

        def rebuild_range_filters(self):
            """The ranges of the range filter (journal) follow the ranges list."""
            items = [(b.label, b.lo, b.hi) for b in self.bands]
            if items == self.f_range_items:
                return
            keep = self.f_range_items[self.f_range.get_selected() - 1] if self.f_range.get_selected() > 0 else None
            self.f_range_items = items
            self.f_range.set_model(Gtk.StringList.new([T("L_SCN_F_RANGE_ALL")] + [b[0] for b in items]))
            self.f_range.set_selected(items.index(keep) + 1 if keep in items else 0)

        def rebuild_scan_filter(self):
            scans = self.store.q("SELECT id, started, ended FROM scans ORDER BY id DESC LIMIT 100")
            ids = [r[0] for r in scans]
            if ids == self.f_scan_ids:
                return
            keep = self.f_scan_ids[self.f_scan.get_selected() - 1] if self.f_scan.get_selected() > 0 else None
            self.f_scan_ids = ids
            self.f_scan.set_model(Gtk.StringList.new([T("L_SCN_F_SCAN_ALL")] + [
                T("L_SCN_F_SCAN", sid, fmt_time(a, DAY_FMT + " " + CLOCK_FMT), duration(a, b)) for sid, a, b in scans]))
            self.f_scan.set_selected(ids.index(keep) + 1 if keep in ids else 0)

        def rebuild_rules_range(self):
            """The ranges of the interference's range filter follow the ranges list (as the journal's)."""
            items = [(b.label, b.lo, b.hi) for b in self.bands]
            if items == self.rf_range_items:
                return
            keep = self.rf_range_items[self.rf_range.get_selected() - 1] if self.rf_range.get_selected() > 0 else None
            self.rf_range_items = items
            self.rf_range.set_model(Gtk.StringList.new([T("L_SCN_F_RANGE_ALL")] + [b[0] for b in items]))
            self.rf_range.set_selected(items.index(keep) + 1 if keep in items else 0)

        def rebuild_rules_scan(self):
            """The scans of the interference's scan filter follow the scans (as the journal's)."""
            scans = self.store.q("SELECT id, started, ended FROM scans ORDER BY id DESC LIMIT 100")
            ids = [r[0] for r in scans]
            if ids == self.rf_scan_ids:
                return
            keep = self.rf_scan_ids[self.rf_scan.get_selected() - 1] if self.rf_scan.get_selected() > 0 else None
            self.rf_scan_ids = ids
            self.rf_scan.set_model(Gtk.StringList.new([T("L_SCN_F_SCAN_ALL")] + [
                T("L_SCN_F_SCAN", sid, fmt_time(a, DAY_FMT + " " + CLOCK_FMT), duration(a, b)) for sid, a, b in scans]))
            self.rf_scan.set_selected(ids.index(keep) + 1 if keep in ids else 0)

        def rules_rows(self):
            """(the rows of the page shown, the number of rows the filters keep). The interference's
            filters are its own (self.rf_*): range on the rule itself, the rest on any detection of the
            rule (freq within MERGE_HZ) meeting the predicates, the same predicates as the journal's."""
            cond, args = rules_query(self.store,
                                     range_sel=self.rf_range.get_selected(),
                                     range_items=self.rf_range_items,
                                     dur_sel=self.rf_dur.get_selected(),
                                     snr_sel=self.rf_snr.get_selected(),
                                     score_sel=self.rf_score.get_selected(),
                                     scan_sel=self.rf_scan.get_selected(),
                                     scan_ids=self.rf_scan_ids,
                                     search=self.rf_search.get_text())
            if (cond, args) != self.rules_filter:
                self.rules_filter, self.rules_page_n = (cond, args), 0
            total = self.store.q("SELECT COUNT(*) FROM freq_rules r " + cond, args)[0][0]
            self.rules_page_n = min(self.rules_page_n, max(0, (total - 1) // PAGE_ROWS))
            rows = self.store.q("SELECT r.freq, r.mode, r.label, r.parasite, r.banned, r.whitelisted, "
                                "r.last_seen, r.reason, r.audio FROM freq_rules r " + cond +
                                " ORDER BY r.banned IS NULL, r.whitelisted IS NULL, r.parasite DESC, "
                                "r.last_seen DESC LIMIT ? OFFSET ?", args + [PAGE_ROWS, self.rules_page_n * PAGE_ROWS])
            return rows, total

        @staticmethod
        def score_class(kind, score):
            """The colour of the frequency: green for clear speech, then yellow, orange, red."""
            if kind == "station":
                return "active-freq"
            score = score or 0
            return "score-good" if score >= 1.6 else "score-ok" if score >= 1.25 else \
                "score-weak" if score >= 1.0 else "score-bad"

        def det_row(self, r, now):
            """A detection of the journal (r: a row dict)."""
            row = Gtk.Box(spacing=12, margin_top=6, margin_bottom=6, margin_start=8, margin_end=8)
            parasite = r["kind"] == "parasite"
            if parasite:
                row.add_css_class("parasite")
            f = label(fmt_mhz(r["freq"]), ["freq", self.score_class(r["kind"], r["score"])])
            f.set_size_request(170, -1)
            f.set_tooltip_text(T("L_SCN_SCORE_TIP", r["score"] or 0))
            row.append(f)
            txt = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, hexpand=True)
            head = Gtk.Box(spacing=8)
            head.append(label(T("L_SCN_PARASITE_ROW", r["reason"] or T("L_SCN_REJECTED")) if parasite
                              else "%s   %s" % (r["label"], r["mode"]), ellipsize=Pango.EllipsizeMode.END,
                              width_chars=10))
            hold = ACTIVE_HOLD_S if r["kind"] == "voice" else STATION_HOLD_S
            if not parasite and now - r["last_seen"] < hold:
                badge = label(T("L_SCN_ACTIVE_BADGE"), ["badge"])
                badge.set_tooltip_text(ago(r["last_seen"]))
                head.append(badge)
            txt.append(head)
            line2 = P("L_SCN_LOG_LINE", r["hits"], fmt_time(r["first_seen"], DAY_FMT + " " + CLOCK_S_FMT),
                      fmt_time(r["last_seen"], CLOCK_S_FMT), r["hits"], r["snr"], r["scan_id"]) + \
                self.dev_suffix(r["device"])
            if parasite:
                line2 = "%s   %s" % (r["label"], line2)
            lb = label(line2, ["dim"], ellipsize=Pango.EllipsizeMode.END, width_chars=10)
            lb.set_tooltip_text(line2)
            txt.append(lb)
            short, detail = describe_params(r["params"])
            if short:
                lb = label(T("L_SCN_CAPTURE", short), ["dim", "params"], wrap=True,
                           wrap_mode=Pango.WrapMode.WORD_CHAR, width_chars=10)
                lb.set_tooltip_text(detail)   # the full detail on hover
                txt.append(lb)
            status = r["t_status"]
            if status:
                text = {"pending": T("L_SCN_TR_PENDING"), "running": T("L_SCN_TR_RUNNING"),
                        "empty": T("L_SCN_TR_EMPTY"), "error": T("L_SCN_TR_FAILED", r["t_error"] or "?")
                        }.get(status) or T("L_SCN_TR_TEXT", r["t_text"])
                lb = label(text, ["transcript"] + (["dim"] if status != "done" else []), wrap=True, lines=3,
                           ellipsize=Pango.EllipsizeMode.END, width_chars=10)
                lb.set_tooltip_text((r["t_text"] or text) + ("\n%s   %s" % (LANG_LABELS.get(r["t_language"],
                                    r["t_language"] or "?"), r["t_engine"] or "") if status == "done" else ""))
                txt.append(lb)
            row.append(txt)
            if (bt := self.row_play_button(r["recording"], r["audio"])) is not None:
                row.append(bt)
            if (bt := self.reveal_button(r["recording"], r["audio"])) is not None:
                row.append(bt)
            if self.tr_conf().get("engine", "off") != "off" and not parasite and r["kind"] != "station" and \
                    any(x and os.path.exists(x) for x in (r["recording"], r["audio"])):
                row.append(self.transcribe_button(r["id"], bool(status)))
            if parasite:
                row.append(self.white_button(r["freq"], r["label"], r["mode"]))
            elif r["kind"] == "voice":
                bug = Gtk.Button(icon_name="archangesdr-bug-symbolic", valign=Gtk.Align.CENTER,
                                 tooltip_text=T("L_SCN_MARK_PARASITE_TIP", fmt_mhz(r["freq"])))
                bug.add_css_class("plain")
                bug.connect("clicked", lambda *_: self.mark_parasite(r))
                row.append(bug)
                row.append(self.star_button(r["freq"], r["label"], r["mode"]))
            row.append(self.join_button(r))
            return row

        def row_play_button(self, recording, audio):
            """The one play button of a row: Preview (2.5 s) until the recording is complete, then Listen."""
            choice = play_choice(recording, audio)
            if choice is None:
                return None
            path, kind = choice
            if kind == "listen":
                return self.play_button(path, T("L_SCN_LISTEN", short_secs(wav_seconds(path))), T("L_SCN_REC_TIP", path))
            return self.play_button(path, T("L_SCN_PREVIEW", short_secs(wav_seconds(path))), T("L_SCN_CLIP_TIP"),
                                    PREVIEW_ICON)

        def star_button(self, freq, lbl, mode):
            """Adds freq to the favorites (scanned FAVORITE_WEIGHT times per pass) or removes it."""
            fav = favorite_of(self.bands, freq)
            bt = Gtk.Button(icon_name="starred-symbolic" if fav else "non-starred-symbolic", valign=Gtk.Align.CENTER,
                            tooltip_text=T("L_SCN_FAV_REMOVE_TIP", fmt_mhz(freq)) if fav else
                            T("L_SCN_FAV_ADD_TIP", fmt_mhz(freq), FAVORITE_WEIGHT))
            bt.add_css_class("plain")
            bt.connect("clicked", lambda *_: self.toggle_favorite(freq, lbl, mode))
            return bt

        def toggle_favorite(self, freq, lbl, mode):
            fav = favorite_of(self.bands, freq)
            if fav:
                remove_favorite(self.bands, self.settings, fav)
                self.favorites_changed(removed=fav)
            else:
                self.favorites_changed(added=add_favorite(self.bands, self.settings, freq, lbl, mode))

        def favorites_changed(self, added=None, removed=None):
            """Saves the ranges and the refused list, and tells the scan running (a favorite counts at once)."""
            save_ranges(self.bands)
            save_settings(self.settings)
            if self.state is not None:
                if added is not None and added.enabled:
                    self.state.add_band(added)
                if removed is not None:
                    self.state.remove_band(removed)
            self.rebuild_ranges()
            self.refresh_lists()

        def mark_parasite(self, r):
            """A capture the speech test let through: its frequency banned (the scan never listens to it
            again) and the row moved to the interference (shown with "Show interference")."""
            reason = T("L_SCN_REASON_MARKED")
            self.store.rules.ban(r["freq"], r["label"], r["mode"], reason, r["audio"])
            self.store.q("UPDATE detections SET kind = 'parasite', reason = ? WHERE id = ?", (reason, r["id"]), True)
            self.refresh_lists()

        def purge_parasites(self, *_):
            """Purge the whole interference list (banned and whitelisted), with a confirmation."""
            self.confirm(self.win, T("L_SCN_RULES_PURGE_CONFIRM"), T("L_SCN_RULES_PURGE"),
                         lambda: (self.store.rules.clear_all_parasites(), self.refresh_lists()))

        def journal_rows(self):
            """(the rows of the page shown, the number of rows the filters keep)."""
            where, args = [], []
            if not self.f_parasites.get_active():
                where.append("d.kind != 'parasite'")
            if self.f_dur.get_selected() > 0:
                where.append("COALESCE(d.rec_s, 0) >= ?")
                args.append(DURATIONS[self.f_dur.get_selected()])
            if 0 < self.f_range.get_selected() <= len(self.f_range_items):
                lbl, lo, hi = self.f_range_items[self.f_range.get_selected() - 1]
                where.append("(d.label = ? OR d.freq BETWEEN ? AND ?)")
                args += [lbl, lo, hi]
            if self.f_snr.get_selected() > 0:
                where.append("d.snr >= ?")
                args.append(SNRS[self.f_snr.get_selected()])
            if self.f_score.get_selected() > 0:
                where.append("d.score >= ?")
                args.append(SCORES[self.f_score.get_selected()])
            if 0 < self.f_scan.get_selected() <= len(self.f_scan_ids):
                where.append("d.scan_id = ?")
                args.append(self.f_scan_ids[self.f_scan.get_selected() - 1])
            found = self.store.search_transcripts(self.f_search.get_text())
            if found is not None:
                where.append("d.id IN (%s)" % (",".join(str(int(i)) for i in found) or "NULL"))
            cond = "WHERE " + " AND ".join(where) if where else ""
            if (cond, args) != self.log_filter:
                self.log_filter, self.log_page = (cond, args), 0
            total = self.store.q("SELECT COUNT(*) FROM detections d " + cond, args)[0][0]
            self.log_page = min(self.log_page, max(0, (total - 1) // PAGE_ROWS))
            cols = ("id", "freq", "mode", "label", "first_seen", "last_seen", "hits", "snr", "score", "scan_id",
                    "kind", "reason", "audio", "params", "recording", "rec_s", "device")
            rows = self.store.q("SELECT %s, t.status, t.text, t.language, t.engine, t.error FROM detections d "
                                "LEFT JOIN transcripts t ON t.detection_id = d.id %s ORDER BY d.last_seen DESC "
                                "LIMIT ? OFFSET ?" % (", ".join("d." + c for c in cols), cond),
                                args + [PAGE_ROWS, self.log_page * PAGE_ROWS])
            keys = cols + ("t_status", "t_text", "t_language", "t_engine", "t_error")
            return [dict(zip(keys, r)) for r in rows], total

        def refresh_lists(self, *_):
            if not hasattr(self, "journal_tab_label"):     # still being built
                return
            now = time.time()
            self.last_journal = now
            self.join_found = None
            self.fill_until = time.perf_counter() + self.FILL_SLICE_S
            self.fill_done = True
            self.rebuild_scan_filter()
            self.rebuild_rules_scan()
            rows, total = self.journal_rows()
            active_ids = {r["id"] for r in rows if now - r["last_seen"] < (ACTIVE_HOLD_S if r["kind"] == "voice"
                                                                          else STATION_HOLD_S)}
            common = (self.tr_conf().get("engine"), len(load_device_conf()) > 1)
            self.sync(self.log_list, [(r["id"], (tuple(r.values()), r["id"] in active_ids,
                                                 favorite_of(self.bands, r["freq"]) is not None) + common,
                                       lambda r=r: self.det_row(r, now)) for r in rows], T("L_SCN_NO_DETECTIONS"))
            self.update_pagers(self.log_list, self.log_page, max(1, -(-total // PAGE_ROWS)))
            active = self.store.q("SELECT COUNT(*) FROM detections WHERE kind = 'voice' AND last_seen > ?",
                                  (now - ACTIVE_HOLD_S,))[0][0]
            self.journal_tab_label.set_text(T("L_SCN_TAB_LOG_N", active) if active else T("L_SCN_TAB_LOG"))
            self.journal_summary.set_text(P("L_SCN_F_COUNT", total, total))
            if self.tabs.get_current_page() == self.rules_page:     # its rows are built once it is shown
                rules, n_rules = self.rules_rows()
                self.sync(self.rules_list, [(r[0], r, lambda r=r: self.rule_row(*r)) for r in rules],
                          T("L_SCN_NO_RULES"))
                self.update_pagers(self.rules_list, self.rules_page_n, max(1, -(-n_rules // PAGE_ROWS)))
            n = self.store.q("SELECT COUNT(*) FROM freq_rules WHERE banned IS NOT NULL")[0][0]
            self.rules_tab_label.set_text(T("L_SCN_TAB_RULES_N", n) if n else T("L_SCN_TAB_RULES"))
            favs = sorted((b for b in self.bands if b.favorite), key=lambda b: b.lo)
            if self.tabs.get_current_page() == self.fav_page:      # its rows are built once it is shown
                self.fav_page_n = min(self.fav_page_n, max(0, (len(favs) - 1) // PAGE_ROWS))
                items = []
                for b in favs[self.fav_page_n * PAGE_ROWS:(self.fav_page_n + 1) * PAGE_ROWS]:
                    centre = (b.lo + b.hi) / 2
                    info = (self.store.voice_count(centre), self.store.last_voice(centre))
                    items.append((b.key, (b.label, b.mode, b.enabled, b.favorite) + info,
                                  lambda b=b, info=info: self.fav_row(b, *info)))
                self.sync(self.fav_list, items, T("L_SCN_NO_FAV"))
                self.update_pagers(self.fav_list, self.fav_page_n, max(1, -(-len(favs) // PAGE_ROWS)))
            self.fav_tab_label.set_text(T("L_SCN_TAB_FAV_N", len(favs)) if favs else T("L_SCN_TAB_FAV"))
            if self.tabs.get_current_page() == self.stats_page:
                self.refresh_stats()
            if not self.fill_done and self.fill_more is None:      # the rest at the next idle moment
                def more():
                    self.fill_more = None
                    self.refresh_lists()
                    return False
                self.fill_more = GLib.idle_add(more, priority=GLib.PRIORITY_LOW)

        def dev_label(self, dev):
            if not dev:
                return T("L_SCN_STATS_DEV_NONE")
            c = load_device_conf().get(dev, {})
            return c.get("label") or c.get("name") or dev

        def dev_suffix(self, dev):
            """'   <receiver>' on the rows, once several receivers have been used."""
            if dev is None or len(load_device_conf()) < 2:
                return ""
            return "   " + self.dev_label(dev)

        def sync(self, listbox, items, empty):
            """Shows items [(key, signature, build)] in listbox, in that order, building only the rows that
            are new or whose signature changed. Rebuilding every row took seconds on a Raspberry Pi, took
            away the button being clicked, and GTK then moved the focus to the first row and scrolled the
            list back to the top.
            The rows are built for FILL_SLICE_S at most per refresh (a row costs ~20 ms on a CM4): the
            others keep their old version, or wait, until the next slice (refresh_lists asks for it), so
            the window stays responsive while a long list fills."""
            old = self.list_rows.setdefault(listbox, {})
            if not items:
                items = [(None, empty, lambda: label(empty, ["dim"], wrap=True, margin_top=20, margin_start=12,
                                                     margin_end=12))]
            focus = self.win.get_focus()
            rows, order, refocus = {}, [], None
            for i, (key, sig, build) in enumerate(items):
                if key in rows:            # two items with the same key: the second gets its own
                    key = (key, i)
                had = old.get(key)
                if had and had[0] == sig:
                    row = had[1]
                elif order and time.perf_counter() > self.fill_until:
                    self.fill_done = False
                    if not had:
                        continue
                    sig, row = had             # stale until the next slice rebuilds it
                else:
                    row = Gtk.ListBoxRow(child=build())
                    if self.compact:
                        self.apply_compact(row)
                    if had and focus is not None and (focus == had[1] or focus.is_ancestor(had[1])):
                        refocus = row
                rows[key] = (sig, row)
                order.append(row)
            for i, row in enumerate(order):
                if listbox.get_row_at_index(i) is not row:
                    if row.get_parent() is not None:
                        listbox.remove(row)
                    listbox.insert(row, i)
            if refocus is not None:        # before the old row goes: the focus never falls to the first row
                refocus.grab_focus()
            while (extra := listbox.get_row_at_index(len(order))) is not None:
                listbox.remove(extra)
            self.list_rows[listbox] = rows
            self.play_buttons = [b for b in self.play_buttons if b[0].get_root() is not None]

        # Interference (banned / not interference) ------------------------------------------------------
        def white_button(self, freq, lbl, mode):
            """'Not interference': this frequency is never banned nor muted and is captured as soon as it is
            above the threshold (a false positive of the speech test)."""
            white = self.store.rules.whitelisted(freq)
            bt = icon_button("object-select-symbolic",
                             T("L_SCN_NOT_PARASITE_ON") if white else T("L_SCN_NOT_PARASITE"),
                             T("L_SCN_UNWHITELIST_TIP") if white else T("L_SCN_WHITELIST_TIP", fmt_mhz(freq)))
            bt.connect("clicked", lambda *_: self.set_whitelisted(freq, not white, lbl, mode))
            return bt

        def set_whitelisted(self, freq, on, lbl=None, mode=None):
            self.store.rules.set_whitelisted(freq, on, lbl, mode)
            self.refresh_lists()

        def unban(self, freq):
            self.store.rules.forget(freq)
            self.refresh_lists()

        def rule_row(self, freq, mode, lbl, n, banned, white, last, reason, audio):
            row = Gtk.Box(spacing=12, margin_top=6, margin_bottom=6, margin_start=8, margin_end=8)
            f = label(fmt_mhz(freq), ["freq"] + (["active-freq"] if white else []))
            f.set_size_request(170, -1)
            row.append(f)
            status = T("L_SCN_RULE_BANNED", fmt_time(banned, DAY_FMT + " " + CLOCK_FMT)) if banned else \
                T("L_SCN_RULE_WHITE", fmt_time(white, DAY_FMT + " " + CLOCK_FMT)) if white else \
                P("L_SCN_RULE_COUNT", n, n, BAN_PARASITE)
            txt = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, hexpand=True)
            for text, css in (("%s   %s" % (lbl or "?", mode or "?"), []),
                              (status + ("   " + reason if reason and not white else ""), ["dim"])):
                lb = label(text, css, ellipsize=Pango.EllipsizeMode.END, width_chars=10)
                lb.set_tooltip_text(text)
                txt.append(lb)
            row.append(txt)
            if audio and os.path.exists(audio):
                row.append(self.play_button(audio, T("L_SCN_PREVIEW", short_secs(wav_seconds(audio))),
                                            T("L_SCN_CLIP_TIP"), PREVIEW_ICON))
            if (bt := self.reveal_button(audio)) is not None:
                row.append(bt)
            if banned:
                bt = icon_button("edit-undo-symbolic", T("L_SCN_UNBAN"), T("L_SCN_UNBAN_TIP"))
                bt.connect("clicked", lambda *_: self.unban(freq))
                row.append(bt)
            row.append(self.white_button(freq, lbl, mode))
            return row

        def fav_row(self, band, n, last):
            """A favorite: its frequency, range, how often it talked, its last conversation, the star to remove it."""
            freq = (band.lo + band.hi) / 2
            row = Gtk.Box(spacing=12, margin_top=6, margin_bottom=6, margin_start=8, margin_end=8)
            f = label(fmt_mhz(freq), ["freq"])
            f.set_size_request(170, -1)
            row.append(f)
            heard = P("L_SCN_FAV_LINE", n, n, fmt_time(last[0], DAY_FMT + " " + CLOCK_FMT)) if last else \
                T("L_SCN_FAV_NEVER")
            marks = ([T("L_SCN_FAV_AUTO")] if band.favorite == "auto" else []) + \
                ([T("L_SCN_FAV_PAUSED")] if not band.enabled else [])
            txt = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, hexpand=True)
            for text, css in (("%s   %s" % (band.label or "?", band.mode), []),
                              ("   ".join([heard] + marks), ["dim"])):
                lb = label(text, css, ellipsize=Pango.EllipsizeMode.END, width_chars=10)
                lb.set_tooltip_text(text)
                txt.append(lb)
            row.append(txt)
            if last and (bt := self.row_play_button(last[1], last[2])) is not None:
                row.append(bt)
            row.append(self.star_button(freq, band.label, band.mode))
            return row

        # Statistics ---------------------------------------------------------------------------------
        STATS_BAR = 24           # px per frequency bucket
        STATS_PAD = (12, 96)     # top, bottom (the diagonal frequency labels)
        STATS_X0 = 72            # the first bar's label leans left of it
        STATS_H = 280            # px: the chart's minimum height (the whole column scrolls on a short screen)

        def build_stats(self):
            page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, margin_top=6, margin_start=8,
                           margin_end=8, margin_bottom=6)
            bar = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, max_children_per_line=12, column_spacing=8,
                              row_spacing=4)
            self.stats_period = dropdown([T("L_SCN_STATS_ALL"), T("L_SCN_STATS_TODAY"), T("L_SCN_STATS_7D"),
                                          T("L_SCN_STATS_30D"), T("L_SCN_STATS_CUSTOM")],
                                         on_change=self.refresh_stats)
            bar.append(self.stats_period)
            self.stats_dates = []
            for key in ("L_SCN_STATS_FROM", "L_SCN_STATS_TO"):
                cal = Gtk.Calendar()
                mb = Gtk.MenuButton(popover=Gtk.Popover(child=cal))
                cal.connect("day-selected", lambda *_: self.refresh_stats())
                self.stats_dates.append((key, mb, cal))
                bar.append(mb)
            self.stats_devices = dropdown([T("L_SCN_STATS_ALL_DEVICES")], on_change=self.refresh_stats)
            self.stats_dev_ids = []
            bar.append(self.stats_devices)
            self.stats_ranges = dropdown([T("L_SCN_STATS_RANGE_ALL")], on_change=self.refresh_stats)
            self.stats_range_ids = []
            bar.append(self.stats_ranges)
            default = float(self.settings.get("stats_bucket", 5e3))
            self.stats_bucket = dropdown([T("L_SCN_STATS_BUCKET", fmt_freq(b)) for b in BUCKETS],
                                         BUCKETS.index(default) if default in BUCKETS else 2, self.refresh_stats)
            bar.append(self.stats_bucket)
            self.stats_parasites = Gtk.CheckButton(label=T("L_SCN_STATS_PARASITES"))
            self.stats_parasites.connect("toggled", lambda *_: self.refresh_stats())
            bar.append(self.stats_parasites)
            for c in children(bar):
                c.set_focusable(False)
            page.append(bar)
            self.stats_summary = label("", ["dim"], wrap=True)
            page.append(self.stats_summary)
            self.stats_legend = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, max_children_per_line=20,
                                            column_spacing=12)
            page.append(self.stats_legend)
            # A fixed axis, the bars in a horizontal scroll
            chart = Gtk.Box(vexpand=True)
            self.stats_axis = Gtk.DrawingArea(content_width=56, content_height=self.STATS_H, vexpand=True)
            self.stats_axis.set_draw_func(self.draw_stats_axis)
            chart.append(self.stats_axis)
            # without a vertical scrollbar, the height asked is the drawing's own (min-content-height only
            # applies to a scrolling one): a short window squeezed the chart to a few pixels
            sw = scrolled(hexpand=True, vexpand=True, vscrollbar_policy=Gtk.PolicyType.NEVER)
            self.stats_area = Gtk.DrawingArea(content_height=self.STATS_H, vexpand=True)
            self.stats_area.set_draw_func(self.draw_stats)
            self.stats_area.set_has_tooltip(True)
            self.stats_area.connect("query-tooltip", self.stats_tooltip)
            sw.set_child(self.stats_area)
            chart.append(sw)
            page.append(chart)
            self.stats_rows = []
            self.stats_labels = []
            self.stats_top = 1
            self.stats_ticks = 1
            self.stats_step = 5e3
            return page

        def stats_range(self):
            """(since, until) of the period chosen."""
            now = time.time()
            midnight = time.mktime(time.localtime(now)[:3] + (0, 0, 0, 0, 0, -1))
            i = self.stats_period.get_selected()
            custom = i == 4
            day = lambda d: time.mktime((d.get_year(), d.get_month(), d.get_day_of_month(), 0, 0, 0, 0, 0, -1))
            for key, mb, cal in self.stats_dates:
                mb.set_sensitive(custom)
                mb.set_label(T(key, fmt_time(day(cal.get_date()), DAY_FMT)))
            if i == 1:
                return midnight, now
            if i in (2, 3):
                return now - (7 if i == 2 else 30) * 86400, now
            if custom:
                start = [day(cal.get_date()) for _, _, cal in self.stats_dates]
                return min(start), max(start) + 86400
            return 0, now + 86400

        def colors(self):
            """Each range's colour: its own, else the palette in the ranges' order (distinct colours for
            the first ten, where a hash of the name would give two ranges the same one)."""
            return {b.label: b.color or PALETTE[i % len(PALETTE)] for i, b in enumerate(self.bands)}

        def refresh_stats(self, devices=False):
            if not hasattr(self, "stats_area"):
                return
            if devices:               # the receivers and ranges seen in the history, for the filters
                for attr, dd, all_key, sql, name in (
                        ("stats_dev_ids", self.stats_devices, "L_SCN_STATS_ALL_DEVICES",
                         "SELECT DISTINCT device FROM detections WHERE kind IN ('voice', 'parasite') "
                         "ORDER BY device IS NULL, device", self.dev_label),
                        ("stats_range_ids", self.stats_ranges, "L_SCN_STATS_RANGE_ALL",
                         "SELECT DISTINCT label FROM detections WHERE kind IN ('voice', 'parasite') AND label "
                         "IS NOT NULL ORDER BY label", lambda x: x)):
                    ids = [r[0] for r in self.store.q(sql)]
                    old = getattr(self, attr)
                    if ids != old:
                        keep = old[dd.get_selected() - 1] if 0 < dd.get_selected() <= len(old) else ""
                        setattr(self, attr, ids)
                        dd.set_model(Gtk.StringList.new([T(all_key)] + [name(x) for x in ids]))
                        dd.set_selected(ids.index(keep) + 1 if keep in ids else 0)
            step = BUCKETS[self.stats_bucket.get_selected()]
            if step != self.settings.get("stats_bucket"):
                self.save(stats_bucket=step)
            self.stats_step = step
            since, until = self.stats_range()
            kinds = "('voice', 'parasite')" if self.stats_parasites.get_active() else "('voice')"
            where, args = "kind IN %s AND last_seen >= ? AND first_seen <= ?" % kinds, [since, until]
            sel = self.stats_devices.get_selected()
            if 0 < sel <= len(self.stats_dev_ids):
                dev = self.stats_dev_ids[sel - 1]
                where += " AND device IS NULL" if dev is None else " AND device = ?"
                args += [] if dev is None else [dev]
            sel = self.stats_ranges.get_selected()
            if 0 < sel <= len(self.stats_range_ids):
                where += " AND label = ?"
                args.append(self.stats_range_ids[sel - 1])
            raw = self.store.q("SELECT CAST(freq / ? AS INTEGER), label, kind, SUM(hits) FROM detections WHERE " +
                               where + " GROUP BY 1, 2, 3 ORDER BY 1", [step] + args)
            buckets = {}
            for b, lbl, kind, hits in raw:     # stacked: the ranges heard there, then the interference
                v = buckets.setdefault(b, {"ranges": {}, "noise": 0})
                if kind == "parasite":
                    v["noise"] += hits
                else:
                    v["ranges"][lbl or "?"] = v["ranges"].get(lbl or "?", 0) + hits
            self.stats_rows = [(b * step, v["ranges"], v["noise"]) for b, v in sorted(buckets.items())]
            order = [b.label for b in self.bands]
            self.stats_labels = sorted({l for _, r, _ in self.stats_rows for l in r},
                                       key=lambda l: (order.index(l) if l in order else len(order), l))
            voice = sum(sum(r.values()) for _, r, _ in self.stats_rows)
            noise = sum(n for _, _, n in self.stats_rows)
            n = len(self.stats_rows)
            text = P("L_SCN_STATS_SUMMARY", n, n, voice, noise) if n else T("L_SCN_STATS_EMPTY")
            if noise:
                worst = max(self.stats_rows, key=lambda r: r[2])
                text += T("L_SCN_STATS_TOP", fmt_freq(worst[0]), worst[2])
            self.stats_summary.set_text(text)
            clear(self.stats_legend)
            colors = self.colors()
            for lbl in self.stats_labels + ([T("L_SCN_STATS_PARASITE_LEGEND")] if noise else []):
                hx = colors.get(lbl) or (band_color(lbl) if lbl in self.stats_labels else "808080")
                lb = Gtk.Label()
                lb.set_markup('<span foreground="#%s">■</span> %s' % (hx, GLib.markup_escape_text(lbl)))
                self.stats_legend.append(lb)
            top = max([sum(r.values()) + nz for _, r, nz in self.stats_rows] or [1])
            # round graduations: a step of 1, 2 or 5 x 10^k, at most 6 of them
            step = next(m * 10 ** k for k in range(12) for m in (1, 2, 5) if -(-top // (m * 10 ** k)) <= 6)
            self.stats_ticks = max(1, -(-top // step))
            self.stats_top = self.stats_ticks * step
            self.stats_area.set_content_width(max(200, self.STATS_X0 + n * self.STATS_BAR + 24))
            self.stats_area.queue_draw()
            self.stats_axis.queue_draw()

        def stats_y(self, h, v):
            top, bottom = self.STATS_PAD
            return h - bottom - v / self.stats_top * (h - top - bottom)

        def draw_stats_axis(self, area, cr, w, h):
            fg = fg_color(area)
            cr.set_font_size(10)
            for k in range(self.stats_ticks + 1):        # the values, right-aligned against the bars
                v = self.stats_top * k / self.stats_ticks
                text = ("%d" % v) if v == int(v) else "%.1f" % v
                cr.set_source_rgba(fg.red, fg.green, fg.blue, 0.7)
                cr.move_to(w - 4 - cr.text_extents(text).x_advance, self.stats_y(h, v) + 4)
                cr.show_text(text)
            cr.save()
            cr.move_to(12, h - self.STATS_PAD[1] - 4)
            cr.rotate(-np.pi / 2)
            cr.set_source_rgba(fg.red, fg.green, fg.blue, 0.5)
            cr.show_text(T("L_SCN_STATS_AXIS"))
            cr.restore()

        def draw_stats(self, area, cr, w, h):
            fg = fg_color(area)
            for k in range(self.stats_ticks + 1):        # grid
                y = self.stats_y(h, self.stats_top * k / self.stats_ticks)
                cr.set_source_rgba(fg.red, fg.green, fg.blue, 0.08 if k else 0.3)
                cr.move_to(0, y)
                cr.line_to(w, y)
                cr.stroke()
            bw = self.STATS_BAR
            colors = self.colors()
            cr.set_font_size(10)
            for i, (f, ranges, noise) in enumerate(self.stats_rows):
                x = self.STATS_X0 + i * bw
                base = 0
                for lbl in self.stats_labels + [None]:      # stacked: each range, the interference on top
                    v = noise if lbl is None else ranges.get(lbl, 0)
                    if not v:
                        continue
                    y0, y1 = self.stats_y(h, base), self.stats_y(h, base + v)
                    if lbl is None:
                        cr.set_source_rgba(fg.red, fg.green, fg.blue, 0.35)
                    else:
                        hx = colors.get(lbl) or band_color(lbl)
                        cr.set_source_rgba(*(int(hx[k:k + 2], 16) / 255 for k in (0, 2, 4)), 0.9)
                    cr.rectangle(x + 3, y1, bw - 6, y0 - y1)
                    cr.fill()
                    base += v
                # the frequency under the bar, at 45°, its end under the bar's centre
                text = fmt_freq(f)
                ext = cr.text_extents(text)
                cr.save()
                cr.set_source_rgba(fg.red, fg.green, fg.blue, 0.75)
                cr.translate(x + bw / 2 + 3, self.stats_y(h, 0) + 8)
                cr.rotate(-np.pi / 4)
                cr.move_to(-ext.x_advance, 0)
                cr.show_text(text)
                cr.restore()

        def stats_tooltip(self, area, x, y, keyboard, tooltip):
            i = int((x - self.STATS_X0) // self.STATS_BAR)
            if not 0 <= i < len(self.stats_rows):
                return False
            f, ranges, noise = self.stats_rows[i]
            lines = ["%s – %s" % (fmt_freq(f), fmt_freq(f + self.stats_step))]
            lines += ["%s: %d" % (lbl, v) for lbl, v in sorted(ranges.items(), key=lambda kv: -kv[1])]
            if noise:
                lines.append("%s: %d" % (T("L_SCN_STATS_PARASITE_LEGEND"), noise))
            tooltip.set_text("\n".join(lines))
            return True

        # Settings -----------------------------------------------------------------------------------
        def build_settings(self):
            page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin_top=8, margin_start=12,
                           margin_end=12, margin_bottom=12)
            grid, row = None, [0]
            # the first column lines up from one card to the next
            name_column = Gtk.SizeGroup(mode=Gtk.SizeGroupMode.HORIZONTAL)

            def section(text):
                """A card of its own per section: titles alone between rows of one grid did not say where a
                section ended. The rows that follow go into its grid."""
                nonlocal grid
                card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
                card.add_css_class("card")
                card.append(label(text, ["section", "card-title"]))
                grid = Gtk.Grid(column_spacing=12, row_spacing=8)
                card.append(grid)
                page.append(card)
                row[0] = 0

            def line(text, widget, extra=None):
                if not isinstance(widget, (Gtk.Entry, Gtk.PasswordEntry)):
                    widget.set_halign(Gtk.Align.START)       # a drop-down as wide as its choices
                name = label(text, valign=Gtk.Align.CENTER)
                name_column.add_widget(name)
                grid.attach(name, 0, row[0], 1, 1)
                grid.attach(widget, 1, row[0], 1, 1)
                if extra:
                    grid.attach(extra, 2, row[0], 1, 1)
                row[0] += 1
                return widget

            def hint(text):
                lb = label(text, ["dim"], wrap=True, max_width_chars=90)
                grid.attach(lb, 1, row[0], 2, 1)
                row[0] += 1
                return lb

            # Language, region, ranges
            section(T("L_SCN_SET_GENERAL"))
            langs = list(UI_LANGS)
            lang = dropdown([UI_LANGS[l] for l in langs], langs.index(CONF["LANG"]) if CONF["LANG"] in langs else 0)
            regs = regions()
            region = dropdown(["%s   %s" % (r, REGION_LABELS.get(r, r)) for r in regs],
                              regs.index(CONF["REGION"]) if CONF["REGION"] in regs else 0)
            restart = icon_button("view-refresh-symbolic", T("L_SCN_SET_RESTART"), css="primary")
            restart.set_visible(False)
            restart.connect("clicked", lambda *_: self.restart())
            line(T("L_SCN_SET_LANG"), lang)
            line(T("L_SCN_SET_REGION"), region, restart)
            self.preset_btn = icon_button("document-open-symbolic", T("L_SCN_SET_PRESET"), T("L_SCN_SET_PRESET_TIP"))
            self.preset_btn.connect("clicked", lambda *_: self.confirm_preset(
                self.win, regs[region.get_selected()] if regs else CONF["REGION"], langs[lang.get_selected()]))
            line(T("L_SCN_SET_RANGES"), self.preset_btn)
            self.set_status = hint(T("L_SCN_SET_RESTART_HINT"))

            def changed(*_):
                self.save(lang=langs[lang.get_selected()], region=regs[region.get_selected()] if regs else None)
                restart.set_visible(langs[lang.get_selected()] != CONF["LANG"] or
                                    (regs and regs[region.get_selected()] != CONF["REGION"]))
            lang.connect("notify::selected", changed)
            region.connect("notify::selected", changed)

            # Look
            section(T("L_SCN_SET_LOOK"))
            modes = ["pink", "custom"]
            names = {"pink": T("L_SCN_SET_ACCENT_PINK"), "custom": T("L_SCN_SET_ACCENT_CUSTOM")}
            mode = self.settings.get("accent_mode", "pink")
            accent = dropdown([names[m] for m in modes], modes.index(mode) if mode in modes else 0)
            picker = color_button(self.settings.get("accent") or DEFAULT_ACCENT,
                                  lambda hx: (self.save(accent=hx, accent_mode="custom"), self.apply_theme()))
            picker.set_visible(mode == "custom")

            def accent_changed(*_):
                m = modes[accent.get_selected()]
                picker.set_visible(m == "custom")
                self.save(accent_mode=m)
                self.apply_theme()
            accent.connect("notify::selected", accent_changed)
            line(T("L_SCN_SET_ACCENT"), accent, picker)
            themes = ["dark", "light", "system"]
            theme = dropdown([T("L_SCN_SET_THEME_DARK"), T("L_SCN_SET_THEME_LIGHT"), T("L_SCN_SET_THEME_SYSTEM")],
                             themes.index(self.settings.get("theme", "dark")) if self.settings.get("theme") in themes
                             else 0)
            theme_restart = icon_button("view-refresh-symbolic", T("L_SCN_SET_RESTART"), css="primary")
            theme_restart.set_visible(False)
            theme_restart.connect("clicked", lambda *_: self.restart())

            def theme_changed(*_):
                t = themes[theme.get_selected()]
                self.save(theme=t)
                # the desktop's theme is loaded (or not) when GTK starts: switching to / from it restarts
                theme_restart.set_visible((t == "system") == own_theme)
                if (t == "system") != own_theme:
                    self.apply_theme()
            theme.connect("notify::selected", theme_changed)
            line(T("L_SCN_SET_THEME"), theme, theme_restart)
            hint(T("L_SCN_SET_THEME_HINT"))
            bucket = dropdown([fmt_freq(b) for b in BUCKETS], BUCKETS.index(self.settings.get("stats_bucket", 5e3))
                              if self.settings.get("stats_bucket", 5e3) in BUCKETS else 2)
            bucket.connect("notify::selected", lambda *_: self.stats_bucket.set_selected(bucket.get_selected()))
            line(T("L_SCN_SET_BUCKET"), bucket)

            # Recordings
            section(T("L_SCN_SET_REC"))
            keep_box = Gtk.Box(spacing=8)
            keep = Gtk.SpinButton.new_with_range(0, 3650, 1)
            keep.set_value(recording_conf()[0])
            keep.connect("value-changed", lambda w: self.save(retention_days=int(w.get_value())))
            keep_box.append(keep)
            keep_box.append(label(T("L_SCN_SET_REC_DAYS"), valign=Gtk.Align.CENTER))
            line(T("L_SCN_SET_REC_KEEP"), keep_box)
            hint(T("L_SCN_SET_REC_KEEP_HINT"))
            squelch = Gtk.CheckButton(label=T("L_SCN_SET_REC_SQUELCH"), active=recording_conf()[1])
            squelch.connect("toggled", lambda w: self.save(record_squelch=w.get_active()))
            line("", squelch)
            hint(T("L_SCN_SET_REC_SQUELCH_HINT"))
            alert = Gtk.CheckButton(label=T("L_SCN_SET_REC_ALERT"), active=recording_conf()[2])
            alert.connect("toggled", lambda w: self.save(preview_alert=w.get_active()))
            line("", alert)
            hint(T("L_SCN_SET_REC_ALERT_HINT"))
            auto_fav = Gtk.CheckButton(label=T("L_SCN_SET_FAV_AUTO"), active=favorites_conf(self.settings)["auto"])
            auto_fav.connect("toggled", lambda w: (favorites_conf(self.settings).update(auto=w.get_active()),
                                                   save_settings(self.settings)))
            line("", auto_fav)
            hint(T("L_SCN_SET_FAV_AUTO_HINT", FAVORITE_AUTO_N))

            # Parasites
            section(T("L_SCN_TAB_RULES"))
            auto_ban = Gtk.CheckButton(label=T("L_SCN_SET_PARASITE_AUTO"), active=self.settings.get("auto_ban", True))
            auto_ban.connect("toggled", lambda w: self.save(auto_ban=w.get_active()))
            line("", auto_ban)
            hint(T("L_SCN_SET_PARASITE_AUTO_HINT", BAN_PARASITE))

            # Join
            section(T("L_SCN_SET_JOIN"))
            join_dd = dropdown([""])
            line(T("L_SCN_SET_JOIN_PROGRAM"), join_dd)
            join_hint = hint("")
            cmd_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
            grid.attach(cmd_box, 1, row[0], 2, 1)
            row[0] += 1
            add_cmd = icon_button("list-add-symbolic", T("L_SCN_SET_JOIN_ADD"))
            line("", add_cmd)
            hint(T("L_SCN_SET_JOIN_TOKENS", " ".join("<%s>" % t for t in JOIN_TOKENS)))

            def rebuild_join_list():
                """The drop-down only (the command fields keep their focus while typing)."""
                progs = self.join_programs()
                ids = [p[0] for p in progs]
                keep = self.join_default()
                join_dd.rebuilding = True         # a new model selects its first item: not a choice
                join_dd.set_model(Gtk.StringList.new([p[1] if p[2] else T("L_SCN_JOIN_MISSING", p[1])
                                                      for p in progs]))
                join_dd.set_selected(ids.index(keep))
                join_dd.rebuilding = False

            def rebuild_join():
                rebuild_join_list()
                clear(cmd_box)
                for i, c in enumerate(self.join_conf().get("commands", [])):
                    r = Gtk.Box(spacing=6)
                    name = Gtk.Entry(text=c.get("name", ""), placeholder_text=T("L_SCN_SET_JOIN_NAME"), width_chars=14)
                    cmd = Gtk.Entry(text=c.get("command", ""), hexpand=True,
                                    placeholder_text="sdrpp --frequency <frequency> --mode <mode_lower>")
                    rm = Gtk.Button(icon_name="user-trash-symbolic", tooltip_text=T("L_SCN_DELETE"))
                    rm.add_css_class("flat")
                    name.connect("changed", lambda w, i=i: save_cmd(i, name=w.get_text()))
                    cmd.connect("changed", lambda w, i=i: save_cmd(i, command=w.get_text()))
                    rm.connect("clicked", lambda _w, i=i: delete_cmd(i))
                    for w in (name, cmd, rm):
                        r.append(w)
                    cmd_box.append(r)
                join_changed()

            def join_changed(*_):
                progs = self.join_programs()
                sel = join_dd.get_selected()
                if sel >= len(progs) or getattr(join_dd, "rebuilding", False):
                    return
                pid = progs[sel][0]
                if pid != self.join_conf().get("program", "gqrx"):
                    self.join_conf()["program"] = pid
                    save_settings(self.settings)
                    self.journal_sig = None
                    self.refresh_lists()
                join_hint.set_text(T("L_SCN_SET_JOIN_HINT_" + pid.upper()) if not pid.startswith("cmd:")
                                   else T("L_SCN_SET_JOIN_HINT_CMD"))
            join_dd.connect("notify::selected", join_changed)

            def save_cmd(i, **fields):
                cmds = self.join_conf().setdefault("commands", [])
                cmds[i].update(fields)
                save_settings(self.settings)
                self.journal_sig = None
                rebuild_join_list()

            def delete_cmd(i):
                cmds = self.join_conf().setdefault("commands", [])
                del cmds[i]
                if self.join_conf().get("program") == "cmd:%d" % i:
                    self.join_conf()["program"] = "gqrx"
                save_settings(self.settings)
                rebuild_join()

            def new_cmd(*_):
                self.join_conf().setdefault("commands", []).append({"name": "", "command": ""})
                save_settings(self.settings)
                rebuild_join()
            add_cmd.connect("clicked", new_cmd)
            rebuild_join()

            # Push notifications (ntfy)
            section(T("L_SCN_SET_NTFY"))
            nc = self.settings.setdefault("ntfy", {})

            def save_ntfy(**fields):
                nc.update(fields)
                save_settings(self.settings)
            n_on = Gtk.CheckButton(label=T("L_SCN_SET_NTFY_ON"), active=bool(nc.get("enabled")))
            line("", n_on)
            before = set(children(grid))
            n_url = Gtk.Entry(text=nc.get("url") or "", hexpand=True,
                              placeholder_text="https://ntfy.sh/" + T("L_SCN_SET_NTFY_TOPIC"))
            n_url.connect("changed", lambda w: save_ntfy(url=w.get_text().strip()))
            line(T("L_SCN_SET_NTFY_URL"), n_url)
            n_token = Gtk.PasswordEntry(show_peek_icon=True, hexpand=True)
            n_token.set_text(nc.get("token") or "")
            n_token.connect("changed", lambda w: save_ntfy(token=w.get_text().strip() or None))
            line(T("L_SCN_SET_NTFY_TOKEN"), n_token)
            hint(T("L_SCN_SET_NTFY_HINT"))
            score_box = Gtk.Box(spacing=8)
            n_score_on = Gtk.CheckButton(label=T("L_SCN_SET_NTFY_SCORE"), active=bool(nc.get("min_score_on")))
            n_score = Gtk.SpinButton.new_with_range(0, 5, 0.1)
            n_score.set_digits(1)
            n_score.set_value(float(nc.get("min_score", 1.0)))
            n_score_on.connect("toggled", lambda w: save_ntfy(min_score_on=w.get_active()))
            n_score.connect("value-changed", lambda w: save_ntfy(min_score=round(w.get_value(), 1)))
            score_box.append(n_score_on)
            score_box.append(n_score)
            line(T("L_SCN_SET_NTFY_WHEN"), score_box)
            freq_box = Gtk.Box(spacing=8)
            n_freqs_on = Gtk.CheckButton(label=T("L_SCN_SET_NTFY_FREQS"), active=bool(nc.get("freqs_on")))
            n_freqs = Gtk.Entry(text=nc.get("freqs") or "", width_chars=36,
                                placeholder_text="121.5, 145.5, 446.0-446.2")
            n_freqs_on.connect("toggled", lambda w: save_ntfy(freqs_on=w.get_active()))
            n_freqs.connect("changed", lambda w: save_ntfy(freqs=w.get_text()))
            freq_box.append(n_freqs_on)
            freq_box.append(n_freqs)
            line("", freq_box)
            hint(T("L_SCN_SET_NTFY_WHEN_HINT"))
            n_attach = Gtk.CheckButton(label=T("L_SCN_SET_NTFY_ATTACH", NTFY_MAX_ATTACH // 1_000_000),
                                       active=bool(nc.get("attach")))
            n_attach.connect("toggled", lambda w: save_ntfy(attach=w.get_active()))
            line("", n_attach)
            hint(T("L_SCN_SET_NTFY_ATTACH_HINT") + ("" if shutil.which("lame") or shutil.which("ffmpeg") else
                                                    " " + T("L_SCN_SET_NTFY_NO_MP3")))
            n_test = icon_button("mail-send-symbolic", T("L_SCN_SET_NTFY_TEST"))
            line("", n_test)
            n_result = hint(T("L_SCN_SET_NTFY_LAST_ERR", NTFY_LAST["error"]) if NTFY_LAST.get("error") else "")

            def test_ntfy(*_):
                n_result.set_text(T("L_SCN_SET_NTFY_SENDING"))
                conf = dict(nc)

                def work():
                    try:
                        ntfy_send(conf, T("L_SCN_NTFY_TEST_TITLE"), T("L_SCN_NTFY_TEST_MSG"))
                        msg = T("L_SCN_SET_NTFY_SENT")
                    except RuntimeError as e:
                        msg = T("L_SCN_SET_NTFY_FAILED", e)
                    GLib.idle_add(lambda: n_result.set_text(msg) and False)
                threading.Thread(target=work, daemon=True).start()
            n_test.connect("clicked", test_ntfy)
            # the topic, token and conditions show once the box is ticked: filled in with the box unticked,
            # they looked like a working setup that never sent anything
            n_fields = [w for w in children(grid) if w not in before]

            def ntfy_toggled(w):
                save_ntfy(enabled=w.get_active())
                for f in n_fields:
                    f.set_visible(w.get_active())
            n_on.connect("toggled", ntfy_toggled)
            for f in n_fields:
                f.set_visible(n_on.get_active())

            # Transcription
            section(T("L_SCN_SET_TR"))
            tc = self.tr_conf()
            engines = ["off", "whisper", "api"]
            engine = dropdown([T("L_SCN_SET_TR_OFF"), T("L_SCN_SET_TR_WHISPER"), T("L_SCN_SET_TR_API")],
                              engines.index(tc.get("engine", "off")) if tc.get("engine") in engines else 0)
            line(T("L_SCN_SET_TR_ENGINE"), engine)
            auto = Gtk.CheckButton(label=T("L_SCN_SET_TR_AUTO"), active=tc.get("auto", True))
            auto.connect("toggled", lambda w: self.save_tr(auto=w.get_active()))
            line("", auto)
            tr_langs = [None] + list(TRANSCRIBE_LANGS)
            tr_lang = dropdown([T("L_SCN_TR_AUTO")] + [LANG_LABELS.get(l, l) for l in TRANSCRIBE_LANGS],
                               tr_langs.index(tc.get("language")) if tc.get("language") in tr_langs else 0)
            tr_lang.connect("notify::selected", lambda *_: self.save_tr(language=tr_langs[tr_lang.get_selected()]))
            line(T("L_SCN_SET_TR_LANG"), tr_lang)
            # whisper-cli
            found = whisper_binary(dict(tc, whisper_bin=None))
            wbin = Gtk.Entry(text=tc.get("whisper_bin") or "", hexpand=True,
                             placeholder_text=found or T("L_SCN_SET_TR_BIN_AUTO"))
            wmodel = Gtk.Entry(text=tc.get("whisper_model") or "", hexpand=True, placeholder_text="ggml-base.bin")
            choose = Gtk.Button(label=T("L_SCN_SET_TR_CHOOSE"))
            choose.add_css_class("plain")
            choose.connect("clicked", lambda *_: self.choose_file(wmodel))
            bin_hint = Gtk.Label()

            def bin_changed(*_):
                self.save_tr(whisper_bin=wbin.get_text().strip() or None)
                exe = whisper_binary(self.tr_conf())
                bin_hint.set_text(T("L_SCN_SET_TR_BIN_FOUND", exe) if exe else T("L_SCN_SET_TR_BIN_MISSING"))
            wbin.connect("changed", bin_changed)

            # The models to install: the list, Install (with its progress) or Delete
            installed = lambda f: os.path.isfile(os.path.join(MODELS_DIR, f))
            files = [m[1] for m in WHISPER_MODELS]

            def model_items():
                return [T("L_SCN_SET_TR_MODEL_ITEM", name, size_text(mb),
                          T("L_SCN_MODEL_" + name.upper().replace("-", "_")),
                          T("L_SCN_SET_TR_INSTALLED") if installed(f) else T("L_SCN_SET_TR_NOT_INSTALLED"))
                        for name, f, mb in WHISPER_MODELS]
            current = os.path.basename(tc.get("whisper_model") or "")
            model_dd = dropdown(model_items(), files.index(current) if current in files else
                                [m[0] for m in WHISPER_MODELS].index(WHISPER_DEFAULT))
            actions = Gtk.Box(spacing=6)
            install = icon_button("folder-download-symbolic", " ", css="primary")
            remove = icon_button("user-trash-symbolic", T("L_SCN_SET_TR_DELETE"))
            actions.append(install)
            actions.append(remove)
            model_line = Gtk.Box(spacing=8)       # the list and its button side by side
            model_line.append(model_dd)
            model_line.append(actions)
            progress_box = Gtk.Box(spacing=8, visible=False)
            bar = Gtk.ProgressBar(show_text=True, valign=Gtk.Align.CENTER)
            bar.set_size_request(320, -1)
            cancel_dl = Gtk.Button(label=T("L_SCN_CANCEL"))
            cancel_dl.add_css_class("plain")
            progress_box.append(bar)
            progress_box.append(cancel_dl)
            self.downloading = None    # stop event of the download running

            def model_changed(*_):
                name, f, mb = WHISPER_MODELS[model_dd.get_selected()]
                path = os.path.join(MODELS_DIR, f)
                install.get_child().get_last_child().set_label(T("L_SCN_SET_TR_INSTALL", size_text(mb)))
                install.set_visible(not installed(f) and self.downloading is None)
                remove.set_visible(installed(f))
                if installed(f) and wmodel.get_text() != path:
                    wmodel.set_text(path)         # an installed model is the one used
            model_dd.connect("notify::selected", model_changed)

            def refresh_models():
                sel = model_dd.get_selected()
                model_dd.set_model(Gtk.StringList.new(model_items()))
                model_dd.set_selected(sel)
                model_changed()

            def start_download(*_):
                name, f, mb = WHISPER_MODELS[model_dd.get_selected()]
                stop = threading.Event()
                self.downloading = stop
                install.set_visible(False)
                model_dd.set_sensitive(False)
                progress_box.set_visible(True)
                bar.set_fraction(0)
                bar.set_text(T("L_SCN_SET_TR_DL_PROGRESS", size_text(0), size_text(mb)))

                def progress(got, total):
                    def show():
                        bar.set_fraction(got / total if total else 0)
                        bar.set_text(T("L_SCN_SET_TR_DL_PROGRESS", size_text(got / 1e6),
                                       size_text((total or mb * 1e6) / 1e6)))
                    GLib.idle_add(lambda: show() and False)

                def finished(path, error):
                    def show():
                        self.downloading = None
                        progress_box.set_visible(False)
                        model_dd.set_sensitive(True)
                        if path:
                            wmodel.set_text(path)
                            model_msg.set_text(T("L_SCN_SET_TR_DL_DONE", name))
                        else:
                            model_msg.set_text(T("L_SCN_SET_TR_DL_FAILED", error) if error
                                               else T("L_SCN_SET_TR_DL_CANCELLED"))
                        refresh_models()
                    GLib.idle_add(lambda: show() and False)
                download_model(f, progress, finished, stop)
            install.connect("clicked", start_download)
            cancel_dl.connect("clicked", lambda *_: self.downloading and self.downloading.set())

            def delete_model(*_):
                name, f, mb = WHISPER_MODELS[model_dd.get_selected()]
                path = os.path.join(MODELS_DIR, f)

                def do():
                    try:
                        os.remove(path)
                    except OSError:
                        pass
                    if wmodel.get_text() == path:
                        wmodel.set_text("")
                    refresh_models()
                self.confirm(self.win, T("L_SCN_SET_TR_DELETE_CONFIRM", name, size_text(mb)),
                             T("L_SCN_SET_TR_DELETE"), do)
            remove.connect("clicked", delete_model)

            whisper_rows = [line(T("L_SCN_SET_TR_BIN"), wbin), hint(""),
                            line(T("L_SCN_SET_TR_MODEL"), model_line), line("", progress_box),
                            line(T("L_SCN_SET_TR_FILE"), wmodel, choose),
                            hint(T("L_SCN_SET_TR_MODEL_HINT", MODELS_DIR))]
            whisper_rows += [grid.get_child_at(0, row[0] - k) for k in (6, 4, 2)] + [choose]
            bin_hint, model_msg = whisper_rows[1], whisper_rows[5]
            wmodel.connect("changed", lambda w: self.save_tr(whisper_model=w.get_text().strip() or None))
            bin_changed()
            model_changed()
            # OpenAI-compatible API
            presets = [p[0] for p in API_PRESETS]
            pnames = {"custom": T("L_SCN_SET_TR_P_CUSTOM"), "ollama": "Ollama", "openai": "OpenAI",
                      "scaleway": "Scaleway Generative APIs", "mistral": "Mistral AI", "groq": "Groq"}
            preset = dropdown([pnames[p] for p in presets],
                              presets.index(tc.get("api_preset")) if tc.get("api_preset") in presets else 0)
            url = Gtk.Entry(text=tc.get("api_url") or "", hexpand=True, placeholder_text="http://localhost:8000/v1")
            model = Gtk.Entry(text=tc.get("api_model") or "", hexpand=True, placeholder_text="whisper-large-v3")
            key = Gtk.PasswordEntry(show_peek_icon=True, hexpand=True)
            key.set_text(tc.get("api_key") or "")
            url.connect("changed", lambda w: self.save_tr(api_url=w.get_text().strip()))
            model.connect("changed", lambda w: self.save_tr(api_model=w.get_text().strip()))
            key.connect("changed", lambda w: self.save_tr(api_key=w.get_text().strip() or None))

            def preset_changed(*_):
                name, u, m = API_PRESETS[preset.get_selected()]
                self.save_tr(api_preset=name)
                if u:
                    url.set_text(u)
                    model.set_text(m)
            preset.connect("notify::selected", preset_changed)
            api_rows = [line(T("L_SCN_SET_TR_PRESET"), preset), line(T("L_SCN_SET_TR_URL"), url),
                        line(T("L_SCN_SET_TR_APIMODEL"), model), line(T("L_SCN_SET_TR_KEY"), key),
                        hint(T("L_SCN_SET_TR_KEY_HINT", SETTINGS)), hint(T("L_SCN_SET_TR_API_HINT"))]
            api_rows += [grid.get_child_at(0, row[0] - k) for k in (3, 4, 5, 6)]
            # test, everything
            tools = Gtk.Box(spacing=8)
            test = icon_button("media-playback-start-symbolic", T("L_SCN_SET_TR_TEST"))
            queue = icon_button("view-list-symbolic", T("L_SCN_SET_TR_ALL"))
            tools.append(test)
            tools.append(queue)
            line("", tools)
            result = hint("")
            test.connect("clicked", lambda *_: self.test_transcription(result))
            queue.connect("clicked", lambda *_: self.transcribe_all(result))

            def engine_changed(*_):
                e = engines[engine.get_selected()]
                self.save_tr(engine=e)
                for w in whisper_rows:
                    if w:
                        w.set_visible(e == "whisper" and (w is not progress_box or self.downloading is not None))
                if e == "whisper":
                    model_changed()
                for w in api_rows:
                    if w:
                        w.set_visible(e == "api")
                for w in (auto, tr_lang, tools, grid.get_child_at(0, grid.query_child(tr_lang)[1])):
                    if w:
                        w.set_visible(e != "off")
                self.refresh_lists()
            engine.connect("notify::selected", engine_changed)
            engine_changed()
            return self.scroll_column(page)

        def choose_file(self, entry):
            """A file chooser for the whisper model (Gtk.FileDialog on GTK >= 4.10)."""
            if not hasattr(Gtk, "FileDialog"):
                return
            dialog = Gtk.FileDialog(title=T("L_SCN_SET_TR_MODEL"))

            def done(d, res):
                try:
                    f = d.open_finish(res)
                except GLib.Error:
                    return
                if f and f.get_path():
                    entry.set_text(f.get_path())
            dialog.open(self.win, None, done)

        def test_transcription(self, result):
            rows = self.store.q("SELECT recording FROM detections WHERE recording IS NOT NULL ORDER BY last_seen "
                                "DESC LIMIT 20")
            path = next((raw_recording(r[0]) for r in rows if os.path.exists(r[0])), None)
            if not path:
                result.set_text(T("L_SCN_SET_TR_TEST_NONE"))
                return
            result.set_text(T("L_SCN_SET_TR_TESTING", os.path.basename(path)))

            def work():
                try:
                    text, lang, engine = transcribe(path, self.tr_conf().get("language"), dict(self.tr_conf()))
                    msg = T("L_SCN_SET_TR_TEST_OK", LANG_LABELS.get(lang, lang or "?"), engine,
                            clean_transcript(text) or T("L_SCN_TR_EMPTY"))
                except RuntimeError as e:
                    msg = T("L_SCN_TR_FAILED", e)
                GLib.idle_add(lambda: result.set_text(msg) and False)
            threading.Thread(target=work, daemon=True).start()

        def transcribe_all(self, result):
            rows = self.store.q("SELECT d.id FROM detections d LEFT JOIN transcripts t ON t.detection_id = d.id "
                                "WHERE d.recording IS NOT NULL AND t.detection_id IS NULL")
            for (did,) in rows:
                self.store.request_transcript(did, self.tr_conf().get("language"))
            if self.transcriber:
                self.transcriber.wake.set()
            result.set_text(P("L_SCN_SET_TR_ALL_DONE", len(rows), len(rows)))
            self.refresh_lists()

        def restart(self):
            """Starts the app again (language, region): the scan ends first."""
            for sc in self.scanners:
                sc.stop()
            for sc in self.scanners:
                sc.join(3)
            if self.state is not None and not self.running():
                self.store.end_scan(self.state.scan_id, self.state.passes, self.state.done)
            self.stop_clip()
            NTFY_QUEUE.flush()
            NTFY_QUEUE.wait()
            # the name it was started with (sdrscanner, the former name, stays sdrscanner)
            os.execv(sys.executable, [sys.executable, os.path.abspath(ARGV[0])] + ARGV[1:])

        # Spectrum of the current window --------------------------------------------------------------
        def draw_spectrum(self, card, area, cr, w, h):
            fg = fg_color(area)
            accent = self.accent
            cr.set_source_rgba(fg.red, fg.green, fg.blue, 0.06)
            cr.rectangle(0, 0, w, h)
            cr.fill()
            if not card.spectrum or card.spectrum[0] is None:
                return
            spec, lo, hi = card.spectrum
            freqs, mean, peak = spec["freqs"], spec["mean"], spec["peak"]
            top = max(30.0, float(peak.max()) + 3)
            x = lambda f: (f - lo) / (hi - lo) * w
            y = lambda v: h - 14 - max(0.0, v + 3) / (top + 3) * (h - 24)
            # threshold
            thr = self.threshold.get_value()
            cr.set_source_rgba(fg.red, fg.green, fg.blue, 0.25)
            cr.set_dash([4, 4])
            cr.move_to(0, y(thr))
            cr.line_to(w, y(thr))
            cr.stroke()
            cr.set_dash([])
            for data, alpha, width in ((peak, 0.35, 1.0), (mean, 1.0, 1.5)):
                cr.set_source_rgba(*accent, alpha)
                cr.set_line_width(width)
                for i, (f, v) in enumerate(zip(freqs, data)):
                    (cr.move_to if i == 0 else cr.line_to)(x(f), y(v))
                cr.stroke()
            cr.set_font_size(11)
            for s in card.signals:
                px = x(s["freq"])
                if s["voice"]:
                    cr.set_source_rgba(*accent, 1)
                    text = T("L_SCN_SPEC_VOICE", s["freq"] / 1e6)
                else:
                    cr.set_source_rgba(fg.red, fg.green, fg.blue, 0.5)
                    text = T("L_SCN_SPEC_CONTINUOUS" if s["continuous"] else "L_SCN_SPEC_PARASITE", s["freq"] / 1e6)
                if s.get("station"):
                    cr.set_source_rgba(*accent, 1)
                    text = "%.1f FM" % (s["freq"] / 1e6)
                elif s.get("candidate"):
                    cr.set_source_rgba(*accent, 0.4 if s["quiet"] else 0.9)
                    text = T("L_SCN_SPEC_BANNED" if s.get("banned") else "L_SCN_SPEC_MUTED" if s["quiet"]
                             else "L_SCN_SPEC_TODO", s["freq"] / 1e6)
                cr.move_to(px, 10)
                cr.line_to(px, h - 14)
                cr.set_line_width(1)
                cr.stroke()
                cr.move_to(min(px + 3, w - 110), 12)
                cr.show_text(text)
            cr.set_source_rgba(fg.red, fg.green, fg.blue, 0.7)
            for k in range(5):
                f = lo + (hi - lo) * k / 4
                cr.move_to(min(max(0, x(f) - 22), w - 50), h - 2)
                cr.show_text("%.3f" % (f / 1e6))

        def do_shutdown(self):
            self.stop_clip()
            if self.transcriber:
                self.transcriber.stopped = True
                self.transcriber.wake.set()
            if self.running():
                for sc in self.scanners:
                    sc.stop()
                for sc in self.scanners:
                    sc.join(3)
            elif self.state is not None:
                self.store.end_scan(self.state.scan_id, self.state.passes, self.state.done)
            NTFY_QUEUE.flush()   # a capture still waiting for its replies goes before the app quits
            NTFY_QUEUE.wait()
            Gtk.Application.do_shutdown(self)

    App().run([sys.argv[0]])


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--cli":
        cli(sys.argv[2:])
    elif len(sys.argv) > 1 and sys.argv[1] == "--bands":
        for b in load_ranges():
            print("%-5s %-4s %-24s %s" % (T("L_SCN_ON") if b.enabled else T("L_SCN_OFF"), b.mode, b.section,
                                          b.describe()))
    else:
        gui()
