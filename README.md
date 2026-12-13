# ArchangeSDR

**A lightweight SDR scanner that finds people talking.** It sweeps the bands you choose, listens
only where something transmits, keeps what sounds like speech and records the whole conversation.
RTL-SDR dongles out of the box; HackRF, Airspy, SDRplay, LimeSDR, PlutoSDR… through SoapySDR. One
Python file, packages from your distribution, nothing to compile: it runs on any Linux, from a desktop
PC to a ClockworkPi uConsole.

![ArchangeSDR during a scan: one dongle records an airband conversation, the other surveys PMR446](docs/screenshots/main.png)

*During a scan: the Blog V4 records a conversation on 124.625 MHz, the second dongle surveys PMR446; the
log lists what was heard, with its transcript.*
More screenshots: [searching the transcripts](docs/screenshots/log-search.png) ·
[statistics](docs/screenshots/statistics.png) · [interference](docs/screenshots/interference.png) ·
[favorites](docs/screenshots/favorites.png) ·
[frequency ranges](docs/screenshots/ranges.png) · [settings](docs/screenshots/settings.png) ·
[notifications and transcription](docs/screenshots/settings-transcription.png) ·
[light theme](docs/screenshots/main-light.png)

## Why

A classic scanner stops on anything above its squelch: carriers, data bursts, interference. ArchangeSDR
checks the demodulated audio for speech (syllable rhythm, pauses, voice band, voice pitch), so the log
only fills with people talking, and it learns the frequencies that never speak. No AI is needed for
that, which keeps it fast on a small ARM board.

## Features

- **Fast sweep**: 0.1 s per 2 MHz hop, a listen only where a narrow signal shows up, the verdict as soon
  as it is clear (1 to 2.5 s).
- **Speech, not noise**: AM, FM and SSB are tried; carriers, data, tones and wide signals are rejected.
- **Whole conversations recorded**, pauses included, until 20 s of silence; a 2.5 s preview of each one.
  No squelch by default during a recording: a weak voice is never cut (pauses keep their noise). Each
  recording is kept twice: as received (`<id>_raw.wav`, what the transcription uses) and cleaned for
  listening (`<id>_clean.wav`: voice band only, NFM de-emphasis), which the log plays. An
  optional chime plays the preview as soon as a new frequency talks. The audio is kept 30 days (your
  choice), the log for good.
- **Interference memory**: a frequency heard 3 times in a row without speech is banned for good (off
  with the **Settings → Interference** toggle, which then only counts them); mark the false positives
  as "not interference", or ban by hand a capture that is not speech (the bug button of a log row).
  The interference tab has the same filters as the log, and a *Purge* button clears the whole list.
- **Favorites**: star a speech row of the log (the star next to the bug) and its channel is scanned 4
  times per pass, its visits spread through the pass, so a busy frequency is not lost in a large scan.
  They have their own tab (how many conversations, the last one to play) and their own group in the
  frequency ranges, where they can be unticked or deleted. Optionally (**Settings → Recordings**), a
  frequency heard in 5 conversations (interference does not count) becomes a favorite by itself; a
  favorite you remove is never added back by itself.
- **Several receivers** share the work, each taking first what only it can tune (HF on a Blog V4), never
  two on the same frequency. RTL-SDR dongles out of the box; HackRF, Airspy, SDRplay, LimeSDR, PlutoSDR…
  through SoapySDR (optional).
- **Join**: open a frequency in GQRX, SDR++, rtl_fm or your own command.
- **Transcription** (optional), searchable: whisper.cpp on the machine itself, or any OpenAI-compatible
  API.
- **Push notifications** to your phone through [ntfy](https://ntfy.sh), for every recording or only
  some (score, frequencies): one per conversation, sent once it is over (2 min without a reply, or the
  end of the scan) with the whole recording and, when transcription is on, its transcript.
- **Statistics**: which frequency is the busiest, the most interfered, which dongle hears what best.
- **System tray**: closing the window hides it to the system tray and keeps scanning in the background;
  click the tray icon to reopen the window, or use **Quit** in its menu to stop the app. Can be toggled
  off in **Settings → System tray**. Works natively via both `StatusNotifierItem` (KDE Plasma, Waybar,
  Hyprland bars, GNOME with AppIndicator) and X11 `XEmbed` (stock `i3bar`, `stalonetray`, `trayer`), and
  falls back safely to a normal quit on window close when no tray host is running.
- **Default ranges for 16 regions** (Europe, the Americas, Japan, China, Russia, Australia), in English,
  French, German and Spanish. Dark and light themes.

## Requirements

**Required**

| | Arch | Debian / Ubuntu / Raspberry Pi OS | Fedora | openSUSE |
|---|---|---|---|---|
| Python 3.8+ and numpy | `python-numpy` | `python3-numpy` | `python3-numpy` | `python3-numpy` |
| GTK 4 for Python | `python-gobject` `gtk4` | `python3-gi` `gir1.2-gtk-4.0` | `python3-gobject` `gtk4` | `python3-gobject` `typelib-1_0-Gtk-4_0` |
| librtlsdr | `rtl-sdr` | `rtl-sdr` | `rtl-sdr` | `rtl-sdr` |

Plus a receiver: an RTL-SDR dongle (any model: Blog V3 / V4, Nooelec, generic R820T…), or, with
SoapySDR (see below), a HackRF, Airspy, SDRplay, LimeSDR, PlutoSDR… GTK 4 means Debian 12,
Ubuntu 22.04, Fedora 36, openSUSE Leap 15.4 or newer.

**Optional**, only for the feature next to it:

| For | What | Packages |
|---|---|---|
| Listening to the recordings | `pw-play` (PipeWire), else `paplay` or `aplay` | usually already there |
| Join a frequency | **one of** GQRX, SDR++, rtl_fm (with `aplay`), or your own command | `gqrx` (`gqrx-sdr` on Debian / Ubuntu); SDR++ from its [releases](https://github.com/AlexandreRouma/SDRPlusPlus/releases) or the AUR; rtl_fm comes with `rtl-sdr` |
| Transcription | whisper.cpp (`whisper-cli`), free and local, **or** an OpenAI-compatible API (a local server, OpenAI, Scaleway, Mistral, Groq…) | see [Transcription with whisper.cpp](#transcription-with-whispercpp) |
| Push notifications | the free [ntfy](https://ntfy.sh) app on your phone, subscribed to a topic (ntfy.sh or your own server); recordings are attached (the clean copy) in MP3 when they are under 2 MB (ntfy.sh's free plan), else their 2.5 s preview; the transcript is in the message when transcription is on (the notification waits up to 3 min for it) | `lame` or `ffmpeg` for the MP3 (without them, the WAV: about a minute fits) |
| Desktop notifications | `notify-send` and a notification daemon | `libnotify` (`libnotify-bin` on Debian / Ubuntu) |
| Receivers other than RTL-SDR (HackRF, Airspy, SDRplay, LimeSDR, PlutoSDR…) | SoapySDR's Python module and the receiver's SoapySDR module; the receiver must sample at 2.4 MS/s or more (the Airspy HF+ cannot) | Arch: `soapysdr` plus `soapyhackrf`, `soapyairspy`…; Debian / Ubuntu: `python3-soapysdr` plus `soapysdr-module-hackrf`, `soapysdr-module-airspy`… (or `soapysdr-module-all`); elsewhere the SoapySDR Python bindings and the module of the receiver |

## Install

```bash
git clone https://github.com/bt0r/ArchangeSDR.git
cd ArchangeSDR
./install.sh
archangesdr
```

`install.sh` installs for your user only (`~/.local/share/archangesdr/app` and the `archangesdr`
command in `~/.local/bin`), and tells you what is missing with the command for your distribution.
`./install.sh --uninstall` removes it; your settings and recordings stay.

The window title and the bottom of *Settings* show the version you run, e.g. `ArchangeSDR - v1.7.0
(build 3875b0)`: the latest release tag of the checkout you installed from and its commit. Run
`git pull && ./install.sh` from the clone to update; a copy without `.git` shows `unknown`.

**Dongle not found or busy?** The kernel's DVB-T driver grabs it. The `rtl-sdr` packages usually
blacklist it; otherwise:

```bash
echo 'blacklist dvb_usb_rtl28xxu' | sudo tee /etc/modprobe.d/blacklist-rtl.conf && sudo modprobe -r dvb_usb_rtl28xxu
```

Then unplug and replug the dongle. "Permission denied" means the `rtl-sdr` udev rules are missing: add
your user to the group they use (`plugdev` on Debian).

## Transcription with whisper.cpp

Transcription is optional, but it is what makes the log searchable. The free, local engine is
`whisper-cli` from [whisper.cpp](https://github.com/ggml-org/whisper.cpp): nothing leaves your
computer. ArchangeSDR installs the models itself; the program comes from your distribution or from
whisper.cpp.

| Distribution | Install |
|---|---|
| Arch, EndeavourOS, Manjaro, Fedora | `sudo pacman -S whisper-cpp` / `sudo dnf install whisper-cpp` |
| Debian testing / unstable, Ubuntu 26.04 or newer | `sudo apt install whisper.cpp` |
| Debian 12 / 13, Raspberry Pi OS (uConsole), older Ubuntu, others | build it with whisper.cpp's [Quick start](https://github.com/ggml-org/whisper.cpp#quick-start) (a few minutes on a PC, longer on a Raspberry Pi CM4), then give the path of its `build/bin/whisper-cli` in the *Program* field below. Keep the whisper.cpp folder: the program uses libraries built next to it. Its model download step is not needed. |

Then, in **Settings → Transcription**: pick *whisper-cli*, choose a model and click **Install**.
`base` (60 MB) suits a uConsole, `large-v3-turbo` (574 MB) a recent PC. ArchangeSDR finds
`whisper-cli` in your `PATH`; another location goes in the *Program* field.
One `whisper-cli` runs at a time (it takes every core): the *Test* button waits for the transcription
under way. Quitting ArchangeSDR stops it.

## Usage

```bash
archangesdr                              # the window
archangesdr --cli 144-146 --passes 3     # the same detection in a terminal: every signal and why
archangesdr --cli 144-148 --device 0,1   # with two dongles (USB index or serial number)
archangesdr --cli 144-148 --device hackrf:1234   # a SoapySDR receiver (its id: driver:serial)
archangesdr --bands                      # the configured ranges
```

In the window: tick your receivers and your ranges, then **Scan**. Everything else (language, region,
theme, system tray, recordings, Join program, notifications, transcription) is in the **Settings** tab. On a short screen, the
arrow under the scan cards folds their spectra away (the choice is kept). The detection log and the
interference list show 25 rows per page; on a narrow window their buttons shrink to their icons (the
text stays in the tooltip). Scrollbars are always shown, not only when the pointer moves over a list. Each
detection has one play button: **Preview** (its 2.5 s capture) until the whole recording is done, then
**Listen**; it shows the progress of its playback. `SIGUSR1` pauses the scan
and frees the receivers, for a launcher that needs them: `pkill -USR1 -f /archangesdr`.

A few settings live in an optional plain `KEY=value` file (`~/.config/archangesdr/archangesdr.conf`):
`SDR_DEVICE` (the dongle ticked at the first start), `SDR_GAIN` (dB, 40 by default;
each dongle's own gain is set in the window), `SDR_ASYNC=0` (blocking USB reads, for a librtlsdr that
cannot stream), `SCANNER_LANG`, `SCANNER_REGION`.

## Regions

Each region has its own default ranges: FM starts at 76 MHz in Japan, the 2 m band stops at 146 MHz
outside the Americas, walkie-talkies use PMR446 in Europe, FRS in the Americas, UHF CB in Australia.

| Region | | Notable |
|---|---|---|
| `eu`, `fr`, `uk`, `de`, `es` | Europe | PMR446, CEPT CB; UK CB on 27.6 - 28 MHz |
| `us`, `ca` | USA, Canada | FRS / GMRS, MURS (US), 1.25 m, NOAA / Weatheradio |
| `br` | Brazil | extended FM 76 - 88, 80-channel citizen band |
| `ar`, `cl`, `co`, `sa` | South America | 60 m in Argentina; FRS and LPD 433 in Chile |
| `jp` | Japan | FM 76 - 95, 2 m 144 - 146, low-power radio on 421 / 422 / 440 MHz |
| `cn` | China | public walkie-talkies on 409 MHz |
| `ru` | Russia | LPD433, PMR446, CB grid C |
| `au` | Australia | UHF CB 476 - 477, 27 MHz marine |

Only analog voice is listed: digital voice, data and the services that must not be listened to (police,
emergency services, mobile phones) are left out.

## Files

| What | Where |
|---|---|
| Settings, ranges, receivers | `~/.config/archangesdr/` |
| History, recordings, transcription models | `~/.local/share/archangesdr/` |

`XDG_CONFIG_HOME` and `XDG_DATA_HOME` are followed. The language, region, accent colour and theme are
chosen in the Settings tab (the language defaults to the system's, the region to Europe).

The project was called SDRScanner: `sdrscanner` stays a command for it, and an old history moves to the
new folders at the first start.

## Privacy and the law

Your recordings stay on your computer, unless you choose a remote transcription API, ntfy
attachments or ntfy with transcription on (the transcript goes in the message). Previews and recordings older than 30 days are deleted when the app starts (**Settings →
Recordings**, 0 keeps them for good); the log and the transcripts stay. Listening to the radio is legal or tolerated in most countries; disclosing or using what
you hear often is not, and decrypting is never done. Check your local law: the last group of ranges of
each region says how it treats listening.

## Contributing

[AGENT.md](AGENT.md) explains the design decisions, the conventions and how to test without a dongle;
`tools/` holds the region generator, the screenshot script and a benchmark (`tools/bench.py`: the
processing cost of each scan step on your machine). Strings live in `lang/<lang>.sh` (English, French,
German, Spanish). The tests need nothing more than the program itself (synthetic signals, fake
receivers):

```bash
python3 -m unittest            # about 40 s
```

## License

MIT, see [LICENSE](LICENSE).
