# ArchangeSDR: notes for agents and maintainers

What you need to know before changing anything. The README is the user documentation; this file is
the why and the conventions.

## What it is

Formerly SDRScanner (renamed 2026-11). `sdrscanner` stays a command (a symlink made by install.sh):
launchers written for the old name still call it and pause the scan with `pkill -USR1 -f "/sdrscanner( |$)"`,
so `restart()` re-executes the name it was started with. `migrate_old_name` moves the old folders and
rewrites the paths stored in the history. The string keys keep their `L_SCN_` prefix.

An SDR conversation scanner (RTL-SDR dongles, other receivers through SoapySDR): it sweeps frequency
ranges and lists the frequencies where someone is **talking** (plus the FM stations on the air), with a
2.5 s capture and a recording of the whole conversation. A GTK 4 window, a `--cli` mode for tuning the
detection, in en / fr / de / es. It is a standalone program: it depends on no desktop or other project,
and keeps its files in its own folders (see Files below).

## Architecture decisions (keep them)

- **One Python file, `archangesdr`, no build, no pip.** It runs from the distribution's packages
  only: Python >= 3.8, numpy, PyGObject with GTK 4, librtlsdr. That is what makes it install the same
  way on Arch, Debian / Raspberry Pi OS, Ubuntu, Fedora and openSUSE, x86_64 and ARM. Do not add a
  dependency that is not packaged by those distributions; do not split into a package unless asked.
- **librtlsdr through ctypes** (`RtlSdr`), not pyrtlsdr (not packaged everywhere). Blocking reads
  (`rtlsdr_read_sync`) for the survey hops; a continuous stream (`rtlsdr_read_async` in a thread,
  `start_stream` / `stop_stream`, stopped by every `tune`) while the scan stays on one frequency
  (listen, recording): blocking reads lose 1 - 3 % of the samples between two calls (a buzz in the
  recordings) and the analysis of a block would cost the next one. If the stream delivers nothing, it
  falls back to blocking reads; `SDR_ASYNC=0` forces them.
  Below 24 MHz: direct sampling (Q branch), except on the RTL-SDR Blog V4 (HF upconverter, R828D tuner).
- **Other receivers through SoapySDR, optional** (`soapy`, `soapy_devices`, `SoapySdr`, `open_receiver`):
  `import SoapySDR` is probed; without it, RTL-SDR only. `SoapySdr` has `RtlSdr`'s interface (`tune`,
  `read`, `coverage`, `rate`, `gain`...); its stream runs from one tune to the next. RTL-SDR dongles stay
  on librtlsdr even when soapyrtlsdr is installed. A receiver needs 2.4 MS/s or more (the hop plan is
  ±1.2 MHz): `pick_rate` takes 2.4 MS/s, else the lowest rate above (Airspy R2: 2.5 MS/s).
- **The app's own icons** (`icons/archangesdr-*-symbolic.svg`: bug, journal, chart, settings, tray), drawn
  for it, shipped next to the program (`install.sh` copies `icons/`, `gui()` adds it to the icon theme's
  search path): Adwaita has no bug, journal nor chart, and its gear is missing from Adwaita 48 (Debian
  13). Filled shapes only (GTK recolours a symbolic icon's fills, a stroke would come out filled).
- **The logo** (the delta-plane 'A', `03-delta-pure`): `icons/archangesdr.svg` (rose `#D94B7A`, every
  window's icon through `Gtk.Window.set_default_icon_name`), the tray's `archangesdr-tray-symbolic.svg`
  (recoloured by the panel, light or dark), and `LOGO` in the program, the same outline on a 16-unit grid
  that `tray_icon_pixmap` rasterises (antialiased, even-odd) for the SNI hosts without the icon path and
  for XEmbed. Change the three together: `tests/test_tray.py` compares them. The rose reads on light and
  dark panels alike (contrast >= 3:1), so no white or black variant ships.
- **The sample rate belongs to the receiver** (`sdr.rate`, `Capture.rate`), never `FS` in the
  processing: `Grid` turns the detection's widths in Hz (`SMOOTH_HZ`, `FLOOR_HZ`, `PEAK_SEP_HZ`,
  `DC_HZ`) into bins of ~1.17 kHz at any rate (2048 bins at 2.4 MS/s, the values the detection was tuned
  with); coarser bins move the SSB carrier guessed from the voice's centroid.
- **Signal processing in numpy only** (no scipy). A channel (`Channel`) is a mixer and two decimating
  FIR filters (2.4 MS/s → 96 kS/s → 16 kS/s, `Decimator`, then `Resampler` for a rate that is not a
  multiple of 16 kHz), fed block by block with its state carried over: same output as the whole capture
  at once, a fixed cost per block. An FFT of the whole capture cost 2.6 s per 2.5 s listen on a
  Raspberry Pi 4 (CM4); keep the processing per block. Check: `tools/bench.py` (above 100 % "real
  time", the machine cannot keep up with the dongle).
- **External programs are optional and probed** (`launch`, `run_quiet`, `FileNotFoundError` caught):
  pw-play / paplay / aplay, notify-send, gqrx, xdg-open, pkill / pgrep, hyprctl, lame / ffmpeg. A missing one must
  never crash the app.
- **Python 3.8 syntax** (`:=` is used, nothing newer: no `match`, no `X | Y` types, no `list[int]` at
  runtime). Check: `python3 -c "import ast; ast.parse(open('archangesdr').read(), feature_version=(3, 8))"`.
- **GTK 4.0+ API, newer calls behind a check** (`gtk-interface-color-scheme` on 4.20+, `GLibUnix` on
  GLib 2.80+, `style_context_add_provider_for_display` before 4.10). `GDK_DEBUG=no-portals`: GTK hangs
  at start waiting for a desktop portal under i3 (none) and with a stuck one under Hyprland.
- **The window must fit a short tile.** Tiling window managers impose the height (about 400 px on the
  uConsole, a split under Hyprland). Both columns are in `scroll_column` (the left one with its Start /
  Stop bar pinned below), so the window's minimum height stays ~100 px; GTK prints "Trying to measure
  GtkApplicationWindow for height of N, but it needs at least M" at every frame otherwise. A new
  fixed-height widget goes inside a scrolled column. Check: `win.measure(Gtk.Orientation.VERTICAL, -1)[0]`.
  The other way round, a widget whose height comes from `vexpand` alone gets its *minimum* in that
  scrolled column on a short screen: give it a `content_height` (the statistics chart, `STATS_H`; a
  `ScrolledWindow` with `vscrollbar_policy=NEVER` ignores `min_content_height`). The spectra fold away
  (`show_graphs`, the arrow under the cards, `settings["graphs_hidden"]`).
- **Lists are updated row by row** (`App.sync`: key, signature, builder): only new or changed rows are
  built. Rebuilding the whole journal took ~0.15 s here, seconds on a CM4, at every hit, every 15 s and
  every click on Play; it destroyed the button under the pointer (lost clicks) and GTK moved the focus
  to the first row, scrolling the list back to the top. A rebuilt row that had the focus hands it to its
  replacement. The Play buttons follow the player in place (`update_play_buttons`), never through a
  rebuild.
- **The window shows before its lists; the lists are paged.** Measured on the uConsole (CM4) with a real
  history (786 detections, 468 interference rules): the window stayed black 10 - 13 s while 300 + 300
  rows were built in `do_activate`; a row costs ~20 ms there (a button ~3.5 ms, 50 times a PC). Now:
  the journal and the interference list show `PAGE_ROWS` = 25 rows (SQL `LIMIT / OFFSET`, a `COUNT`
  for the pagers, `page_numbers`; a filter change goes back to the first page), with a pager below,
  outside the scrolled window so it stays in sight (`paged`, `pager`); the first `refresh_lists` runs
  in a low-priority idle, after the first frame;
  `sync` builds rows for `FILL_SLICE_S` = 0.1 s per refresh and asks for the next slice; the
  interference list is built only while its tab is shown; the "Join with" and "Transcribe" popovers are
  built at their first opening (`set_create_popup_func`); the installed programs are looked up once per
  refresh (`join_found`); a Play button changes its icon and text in place. Result there: first frame
  0.8 s after the window opens, the journal 2 s later, the interference tab < 1 s.
- **Compact buttons**: below `COMPACT_W` = 1100 px of list width, the action buttons (`icon_button`, the
  pagers) hide their text (`set_compact`, `apply_compact`; `icon_button` puts the text in the tooltip
  when there is no other). The width comes from a 1 px `Gtk.DrawingArea`'s `resize` signal: no
  window-size signal is reliable under a tiling window manager.
- **Scrollbars always shown** (`gtk-overlay-scrolling` off, GTK 4.6+, and `scrolled()` for our own scrolled
  windows on any version; a 10 px slider): GTK's overlay scrollbars appear only once the pointer moves
  over the content, a chore with the uConsole's trackball.
- **Playback progress** (`play_progress`, every 100 ms while a file plays): the players (pw-play...)
  report no position, so it is the time elapsed over the WAV's length. The `ProgressBar` goes under the
  button's text at its first playing (`set_play_icon`; `bt.content` is the icon and text row), never
  built in advance (the rows' cost). Its CSS: `min-width: 0` on the bar, trough and progress (GTK's
  150 px default, wider than a "Stop" button, left the button undrawn) and no negative margin (laid over
  the button's padding with `margin-bottom: -5px`, GTK warned "reported min height -2" at each
  playback; the theme's -1 px side margins on the progress did the same for its width).
- **Settings in cards**: `section()` starts a card (`.card`, title `.card-title`) with a grid of its own
  (`grid` rebound, `row` reset); `name_column`, a `SizeGroup`, keeps the first column aligned from one
  card to the next. Code that looks a widget up by row (`grid.get_child_at`, `children(grid)`) works in
  the current section's grid only; `engine_changed` relies on Transcription being the last section.
- **System tray** (`SystemTray`, `XEmbedTray`, `close_to_tray_conf`, `tray_icon_pixmap`): prefers
  StatusNotifierItem (`org.kde.StatusNotifierItem` at `/StatusNotifierItem`) + DBusMenu
  (`com.canonical.dbusmenu` at `/MenuBar`) over `Gio.DBus`, and falls back to native X11 XEmbed
  (`_NET_SYSTEM_TRAY_S<screen>` via `ctypes` `libX11.so.6` on a dedicated `XOpenDisplay` connection, for
  stock `i3bar` / `stalonetray` / `trayer`) when no SNI host is active — zero extra dependencies (GTK 4
  has no `Gtk.StatusIcon` and `libappindicator3` conflicts with GTK 4). Only one backend is docked at a
  time; `active` is True while either an SNI host is confirmed or XEmbed is docked. When neither tray
  host is active (shown via `L_SCN_SET_TRAY_NONE` in Settings) or `settings["close_to_tray"]` is False,
  closing the window exits normally. If the active tray host disappears while the window is hidden,
  `on_tray_unavailable` restores the window. `SIGINT` / `SIGTERM` and tray **Quit** call `quit_app()`,
  bypassing close-to-tray interception.
- **Two steps.** Survey: 0.1 s hops 2.06 MHz apart (±1.08 MHz, 90 % of the 2.4 MS/s capture); the
  noise floor is local (`local_floor`, ~150 kHz blocks) so the filter roll-off does not hide the edges;
  narrow peaks above the threshold become candidates. Listen: on 1 MHz windows around the candidates.
  Every other pass, the hops shift by 50 kHz so the DC spike never hides the same channel.
  The speed idea comes from FalconSDR (0.1 s per window); unlike it, we keep the speech verdict.
- **Progressive listen** (`Scanner._listen`, `decided`): 0.5 s blocks, analysed from 1 s on (a
  `Capture` keeps the frame spectra and the channels already extracted: each analysis only processes the
  new block); it stops
  when every survey candidate is gone, a continuous carrier, wide or scores below `LISTEN_GIVE_UP`, or
  when speech is confirmed (from `LISTEN_VOICE_S` = 1.5 s); the dwell setting is the maximum.
  `analyze` runs several times per listen, so it must stay free of side effects: the continuous-carrier
  counting is in `Detector.track`, called once at the end.
- **Favorites** (`Band.favorite`: "manual" / "auto"; `add_favorite`, `remove_favorite`, `favorite_of`,
  `auto_favorite`): a favorite is a ±`FAVORITE_HALF_HZ` range in `ranges.json`, marked by its `favorite` field,
  never by its group's name (translated). Its hop has a `weight` (`FAVORITE_WEIGHT` = 4 visits per pass) and
  a `phase` in the pass: `ScanState.pick` orders by (pass, coverers, place in the pass), so the 4 visits are
  a quarter of a pass apart; a plain visits / weight order gave them back to back at the end of each pass.
  A favorite starred during a scan is added to it at once (`ScanState.add_band`); a removed one is marked
  `gone` (hop indices stay: claims and boosts hold them). Every removal (star, tab, ranges dialog) puts its
  6.25 kHz key in `settings["favorites"]["refused"]` (±1 key matches), so the automatic add
  (`FAVORITE_AUTO_N` = 5 speech conversations, whole history, not banned; `Store.voice_count` counts rows
  less than `ACTIVE_HOLD_S` apart as one conversation, since rows merge per receiver and two receivers can
  take turns on a channel, one recording, the other hearing the reply) never brings back what the user
  took away. An unticked favorite is still one (not scanned). A region preset keeps the favorites
  (`with_favorites`). Hits on a favorite hop keep the range's label (statistics by label).
- **One play button per log row** (`play_choice`, `App.row_play_button`): Preview (the 2.5 s capture) until
  the row's recording is on disk (its path is stored when the `Recording` closes), then Listen.
- **Recency boost** (`ScanState.boosts`, `Scanner.revisit`): after a recording, the conversation's
  window gets a 0.1 s survey every `RECENCY_EVERY_S` = 8 s for `RECENCY_S` = 90 s, between two hops,
  and a listen if it is back.
- **Speech, not "a signal".** A listened signal is speech when it lasts >= 0.8 s, is narrower than
  30 kHz and its demodulated audio (FM, AM and, on SSB ranges, SSB are all tried, the best kept)
  passes four criteria: syllable/pause dynamics, 2-10 Hz envelope modulation, 300-3000 Hz energy,
  voiced (80-400 Hz periodic) frames. The thresholds are `VOICE_*` at the top of the file; change them
  only with `--cli` measurements on real signals.
- **Muting.** What was listened to without speech is muted for 2, 10 or 30 passes (intermittent,
  continuous, carrier present on 3 listens in a row).
- **Ban and whitelist** (`FreqRules`, table `freq_rules`, persistent across scans): `BAN_PARASITE` = 3
  listens *in a row* without speech ban a frequency for good (speech resets the count). Banned: the
  survey skips it and its signals are dropped from listens. Whitelisted (by the user): never banned
  nor muted, and captured like speech as soon as it is above the threshold (false positives).
  Frequencies are matched on a 6.25 kHz key, ±1 key.
- **Recording** (`Recording`, `Scanner.follow`): after a capture with speech the scan stays on the
  window and records each conversation heard there until `RECORD_SILENCE_S` = 20 s without a
  transmission, `RECORD_MAX_S` = 15 min at most. Pauses are kept, the final silence is not. Two files
  per detection row, same length, aligned: `recordings/<id>_raw.wav` as demodulated and
  `<id>_clean.wav` (the row's `recording`, played in the log and sent by ntfy); a conversation heard
  again within 2 min (the same row) is appended to both (an older `<id>.wav` becomes the start of both).
  The level is the gain of the first capture (no normalisation afterwards: it streams to disk).
- **Clean copy** (`CleanFilter`, `clean_kernel`): a 511-tap FIR band-pass 300 - 3000 Hz, plus the NFM
  de-emphasis (750 us) on FM, fed at `Recording.write` so the pauses dropped at the end never reach it;
  its delay is taken off. Tried on uConsole recordings (2026-11): ~4 dB less hiss in NFM, nothing in AM
  (the noise is in the voice band); whisper-cli did worse on it (a call sign misread, sentences lost),
  so the transcription takes the raw file (`raw_recording`). A soft squelch (pauses at -12 dB) was
  tried too and refused by ear. ~18 ms per second of audio on a CM4. Retention deletes both files.
- **Squelch during a recording** (`settings["record_squelch"]`, off by default): off, the pauses (frames
  under the threshold) are written as heard, and up to `REC_TAIL_S` = 1 s after the last transmission;
  the recording starts with the capture ungated (`sig["audio_open"]`). On, they are zeros. Off is the
  default because the threshold cut weak words mid-sentence: losing speech is worse than noise to clean
  up afterwards. The preview (`sig["audio"]`) stays gated either way (FM noise would cover it).
- **Retention** (`settings["retention_days"]`, `RETENTION_DAYS` = 30, 0 = kept): `Store.purge` deletes the
  clips and recordings of detections last heard before the limit and clears their paths; the rows,
  statistics and transcripts stay. Once, at the window's start, in a thread: no watcher over the files.
- **Banned by hand** (the bug button of a speech row, `FreqRules.ban`, `App.mark_parasite`): what the
  speech test let through (data, a beacon); the frequency is banned like after `BAN_PARASITE` listens
  (and taken off the whitelist), the row becomes `kind = 'parasite'`. Undone with Unban.
- **Captures**: every kept signal, interference included, gets its 2.5 s WAV (`clips/<id>.wav`), so a
  false positive can be heard before whitelisting it. With `settings["preview_alert"]`, a new speech
  row plays a chime then its preview (`alert_audio`, `App.play_alert`, `DATA_DIR/alert.wav`), unless
  something is already playing.
- **FM broadcast** (WFM ranges): no speech test, the station finder works on the 100 kHz raster (so
  the 30 kHz OIRT band is not listed for Russia).

## Threads and state

- **One `Scanner` thread per receiver** (dongle), all on one `ScanState`. A thread talks to the window
  only through callbacks (`on_start`, `on_tune`, `on_window`, `on_hit`, `on_record`, `on_end`), each
  called with the receiver id first, that the window wraps in `GLib.idle_add`. Never touch GTK from a
  scanner thread.
- **Multi-receiver plan** (`ScanState.pick`): the hops have disjoint own intervals (`Band.hops`), a hop
  is claimed by one receiver at a time (`claims`), listen windows are clipped to the hop, so two
  receivers never analyse the same frequency. A receiver takes the free hop with the fewest visits,
  then the fewest receivers able to tune it (`coverers`: what only it reaches goes first, the HF for a
  Blog V4), then the sweep order. Coverage comes from the tuner type (`TUNERS`, learned at opening) plus
  HF (V4 upconverter, or direct sampling where the user says the dongle has it). The DC-spike shift
  alternates per hop visit (0 / -50 kHz) so the own interval stays covered.
- Shared mutable state in `ScanState` (detector memory, boosts, stations, done) is changed under
  `ScanState.lock`. The last receiver thread out closes the scan (`end_scan`) or keeps it for a resume.
- `ScanState` survives a pause ("Join" frees every dongle and opens GQRX on the one that heard the
  frequency, SIGUSR1 frees them for another app); new `Scanner`s carry on with the least visited hops.
- **Receivers** (`list_devices`, `receivers`, `DEVICES` = `~/.config/archangesdr/devices.json`): id = serial number, or `serial#index` when two dongles share it;
  per receiver: enabled, label, gain, hf (None = automatic), tuner and name learned at the first
  opening. `detections.device` stores the id (the Statistics tab filters on it; rows merge per receiver).
- `Store` (SQLite, one connection, a lock) is shared by the window and the scanner. Schema changes are
  additive: `CREATE TABLE IF NOT EXISTS` and `ALTER TABLE ... ADD COLUMN` checked against
  `PRAGMA table_info`. Never drop or rename a column: users keep their history.

## The window (`gui()`)

One column, top to bottom: the scan cards (one per receiver, full width), the scan bar (receivers,
"N ranges" button opening the ranges modal, dwell, threshold, Start), then the tabs: Detection log
(filters; the former Active tab is the "active" badge on its rows), Interference, Favorites, Statistics,
Settings. The whole column is in `scroll_column`. Buttons that carry an action have an icon and a text
(`icon_button`); Start / Stop use the `primary` / `danger` CSS classes (white text) rather than the
theme's `suggested-action`, which some GTK themes draw with dark text. Themes: "Dark" and "Light" draw GTK's built-in theme and icons with the app's palettes
(`PALETTES`, a light and a dark set: scores keep their contrast); a desktop theme installed as
`~/.config/gtk-4.0/gtk.css` (Rose-Pine here: dark only, 7000 lines) outranks any app style, so `gui()`
starts GTK with a config folder of its own (`DATA_DIR/gtk-config`: the desktop's settings.ini without
the theme and icon names) and puts `XDG_CONFIG_HOME` back once GTK has read it (GLib caches it), so the
programs the app launches are not affected. "The desktop's" keeps that theme, with `DESKTOP_FIX` for
its drop-downs and menu buttons. The app's CSS is at `STYLE_PROVIDER_PRIORITY_USER + 1`, above the
user's gtk.css. An icon theme named in the settings but not installed falls back to Adwaita. Switching
to or from the desktop's theme needs a restart; accent and dark / light are applied by
`apply_theme` (live, no restart); language and region need a restart (`restart()` re-executes `ARGV`),
because the strings and `CONF` are read at import.

## Transcription

- Optional, after the recording: `Recording.close` queues it (`Store.request_transcript`) when the
  engine is on and "auto" is ticked; `Transcriber` (a thread of the window process, never the scanner
  threads) takes the oldest pending one, runs `transcribe()`, stores the text (`transcripts`, plus the
  FTS5 table `transcripts_fts` for the log's search; LIKE when SQLite has no FTS5).
- Engines: `whisper-cli` as a subprocess at nice 19 (`-oj` JSON output, `-l auto`), probed under
  several names (`WHISPER_BINARIES`); or any OpenAI-compatible `POST /audio/transcriptions` with
  urllib (multipart built by hand, `verbose_json` then `json` when a server refuses it). Presets in
  `API_PRESETS` are starting points (the Ollama and Scaleway model names are unverified). Claude has no
  audio input: do not add it.
- Models: `WHISPER_MODELS` (the compressed multilingual files: q5 is a third of the size for almost the
  same accuracy), installed by `download_model` into `MODELS_DIR` (`.part` then renamed, cancellable)
  only when the user clicks Install; `WHISPER_DEFAULT` is base.
- `clean_transcript` drops Whisper's hallucinations on noise (subtitle credits, a phrase repeated);
  recordings under `TRANSCRIBE_MIN_S` are not sent.
- Settings live in `SETTINGS` (`load_settings` / `save_settings`, mode 600: it holds
  API keys). Never log or display a key; error messages carry the HTTP code and the server's text only.

## Join and notifications

- `JOIN_PROGRAMS` (gqrx: config + remote control; sdrpp: launched, then rigctl on 4532; rtl_fm:
  `RTL_FM_COMMAND`) and the user's commands (`settings["join"]["commands"]`, ids `cmd:<n>`): templates
  filled by `fill_template` (every value `shlex.quote`d, unknown `<name>` left as is) and run with
  `sh -c` in their own process group; `stop_joined` kills that group when the scan resumes.
- ntfy: one notification per capture, once it is over. A detection row takes the replies heard within
  `ACTIVE_HOLD_S` (each appended to the same recording), so `Recording` tells `NTFY_QUEUE` when a part
  starts and closes; the queue sends `ACTIVE_HOLD_S` after the last part closes (a new part cancels the
  wait), or at once on `Store.end_scan`, and the app waits for the sendings before it quits or restarts.
  Never send from `Recording.close` directly: a 2 min conversation was notified 7 times.
  `notify_recording` runs in a thread; `ntfy_wanted` applies the
  conditions; `ntfy_send` POSTs the message (title and tags as query parameters, UTF-8 safe) or PUTs the
  attachment with `filename`/`message` parameters; the token goes in `Authorization: Bearer`, never in the
  URL. Settings in `settings["ntfy"]`. In the Settings tab the topic, token, conditions and attachment show only once
  "Send each new recording" is ticked: filled in under an unticked box, they looked like a working setup.
- ntfy attachments (`ntfy_attachment`): the recording encoded to MP3 (`to_mp3`: lame, else ffmpeg, at
  `MP3_KBPS` = 32 kbit/s mono, ~1/8 of the WAV) if under `NTFY_MAX_ATTACH` = 2 MB (ntfy.sh's free plan;
  15 MB was its paid / self-hosted figure), else the 2.5 s preview, with a note in the message. Without
  an encoder the WAV goes (about a minute fits). The MP3 is a temporary file: the stored files stay WAV
  (playback, whisper-cli and the appended recordings need it).
  What goes is always clean audio: the row's `_clean.wav` as it is; the preview and a recording made
  before the clean copy (`<id>.wav`) are filtered first (`clean_copy`, into the temporary folder, same
  name; de-emphasis when the row's mode is NFM / FM).
- ntfy transcript (`ntfy_transcript`): the row's transcript (whitespace folded, cut at
  `NTFY_TRANSCRIPT_MAX` = 1000 characters: with an attachment the message rides in the URL) closes the
  message, in the language's quotes (`L_SCN_NTFY_TRANSCRIPT`). While it is pending or running,
  `notify_recording` waits for it, at most `NTFY_TRANSCRIPT_WAIT_S` = 180 s, and only if a `Transcriber`
  works (`TRANSCRIBING`: never in `--cli`, which has none) and the engine is on. `NtfyQueue.wait` sets
  `NTFY_HURRY`: when the program quits or restarts, the notifications go at once, without the transcript.

## Files

- One set of paths, no profiles: `CONF_DIR` = `~/.config/archangesdr/` (`archangesdr.conf`, optional,
  bash `KEY=value`; `ranges.json`, `devices.json`, `settings.json`) and `DATA_DIR` =
  `~/.local/share/archangesdr/` (history, recordings, models), both under `XDG_CONFIG_HOME` /
  `XDG_DATA_HOME`. Language, region, accent and theme are the user's choice in the Settings tab; the
  program reads nothing from a desktop's or another project's files.
- `lang/<lang>.sh`: UI strings in **bash syntax** (`L_KEY='value'`, a quote is `'\''`). `en.sh` is the
  fallback. **Every new string goes into the four files.**
  Plurals are `KEY_1` / `KEY_N` through `P()`. Check: every `T("L_...")` key exists in each language.
- `ranges/<region>/<lang>.json`: default ranges, a list of `{label, lo_mhz, hi_mhz, mode, section,
  enabled}`; mode is one of AM, NFM, FM, USB, LSB, WFM. `eu fr uk de es us ca` are maintained by hand
  here (edit the JSON of every language of the region); `br ar cl co sa jp cn ru au` come from
  `tools/gen-ranges.py` (edit the script, then run it; never hand-edit its output).
  Rules: analog voice only (no digital voice, no data), never a "do not listen" range (police,
  emergency services, mobile phones), HF and > 20 MHz ranges unticked, the last section states how the
  region treats listening. Each region's sources are in the comments of `tools/gen-ranges.py`.
- A new region also needs its date format in `DAY_FMT` and a line in the README's Regions table.

## Testing

The dongle is not always plugged in; the tests need none.

- **`python3 -m unittest`** (about 40 s, the standard library and numpy only, runs in a CI as is):
  `tests/test_static.py` (Python 3.8 syntax, `bash -n`, every string in the four languages with the
  same %-arguments, the default ranges), `test_dsp.py` (helpers, demodulation, speech criteria),
  `test_detector.py` (synthetic scenes through survey and analyze: speech in NFM, AM, USB, LSB; music,
  carrier, wide signal, burst, noise, two speakers, FM stations; other sample rates; the detector's
  memory), `test_scanner.py` (the sweep plan and whole scans on fake receivers, recording included),
  `test_soapy.py` (a fake SoapySDR module), `test_install.py` (install.sh in a throwaway HOME from a throwaway repository: the build's version shown by the installed copy, from any folder), `test_recordings.py` (retention, squelch, the alert's
  chime), `test_transcription.py` (a fake whisper-cli: one run at a time, none left after quit or a kill). `tests/support.py` has the speech generator (glottal pulses, formants, syllables: invented,
  no real recording), the emitters, `Scene` and `FakeSdr`.
- The detector's numbers (score, SNR, frequency) are compared with `tests/baseline.json` within a margin.
  After a deliberate change of the processing: `python3 -m tests.test_detector --update-baseline`, then
  read the diff of the JSON. A verdict that changes is a regression, not a baseline to update.
- `ARCHANGESDR_PROGRAM=/path/to/archangesdr python3 -m unittest` tests another copy (an installed one, a
  modified one: break a constant and check that a test fails).
- `archangesdr --cli 144-146 --passes 2` with a dongle: every signal, its criteria and the verdict.
- Without a dongle: load the file as a module (`importlib.machinery.SourceFileLoader`), give a
  `Scanner` a fake SDR object (`tune`, `read` returning complex64 IQ at 2.4 MS/s) and call
  `scanner.listen(...)`. Point `XDG_DATA_HOME` / `XDG_CONFIG_HOME` at a temporary folder so the user's
  history is never touched.
- The window: GTK keeps **one instance per application id**. If the user's ArchangeSDR is running,
  launching `./archangesdr` only raises their window and your code never runs. Test a copy with another
  `application_id` (`sed 's/io.github.bt0r.archangesdr/io.github.bt0r.archangesdrtest/'`). A harness that
  imports GTK itself must set `GDK_DEBUG=no-portals` first, or it hangs on the user's desktop portal.
  Screenshots without a screenshot tool: `Gtk.WidgetPaintable.new(win)` → `Gtk.Snapshot` →
  `win.get_renderer().render_texture(node, None).save_to_png(path)`.
- Several receivers without hardware: replace `RtlSdr` (needs `coverage`, `tune`, `read`,
  `start_stream`, `stop_stream`, `close`, `name`, `tuner`, `hf`, `gain`, `direct`) and `list_devices`.
- Syntax and strings: the Python 3.8 check above, `bash -n lang/*.sh`, `bash -n install.sh`.
- GTK versions: Ubuntu 22.04 ships GTK 4.6, Debian 12 GTK 4.8. A call added later goes behind a check
  with a fallback (`fg_color` for `get_color()` 4.10, `check_label` for `CheckButton.set_child()` 4.8,
  `color_button` for `ColorDialogButton` 4.10, the file chooser's `Gtk.FileDialog` 4.10).

## Screenshots

The README shows `docs/screenshots/main.png` and links the others. **Regenerate them after any visible
change to the window** (layout, strings, colours) and look at every image before committing:

```bash
tools/screenshots.py          # → docs/screenshots/*.png (about 30 s)
```

- gtk4-broadwayd sometimes aborts on an assertion of its own (`decode_nodes: assertion failed`, GTK 4.24,
  about one run in four since the lists are paged; no real display is affected): the script starts a
  fresh server and tries the theme again, three times at most.
- `Gtk.WidgetPaintable` gives no picture (`to_node()` is None) of a window redrawn every 100 ms, e.g.
  while a file plays: pause the timer (`play_timer`) for a second before the screenshot.
- Needs `gtk4-broadwayd` (GTK's headless display: `gtk4` on Arch, `libgtk-4-bin` on Debian / Ubuntu).
  Nothing appears on screen, the size is fixed (1280 × 860 for `main`, 1280 × 1060 for the tabs), and an
  ArchangeSDR already running is not disturbed (its own application id).
- It runs the real window in a temporary home (`$TMPDIR/archangesdr-demo`, removed afterwards: the
  user's settings and history are never read) with two simulated receivers and a made-up history:
  `HEARD`, `STATIONS`, `INTERFERENCE` and `RECEIVERS` at the top of the script. Keep the demo data
  invented (no real recordings or transcripts) and plausible for Europe.
- The scan state of `main.png` is not a running scan: the script calls the window's own handlers
  (`on_tune`, `on_record`, `on_window`, `show_banner`) with fixed spectra, so every run gives the same
  picture.
- Steps run one after the other (`do` / `take`): a screenshot is saved before the next step changes the
  window. A new screenshot is a `take(...)` line, plus a link in the README's caption.
- Files: `main.png` (README), `main-light.png`, `log-search.png`, `statistics.png`, `interference.png`,
  `favorites.png`,
  `settings.png`, `settings-transcription.png`, `ranges.png`.

## Conventions

- English everywhere in the repository (code, comments, docs, commit messages); the UI is translated
  through `lang/`.
- **The README follows the code, in the same commit.** It is the user documentation: a change of what
  the user sees or needs (a feature, an option, a command or `--cli` flag, a setting, a dependency or
  supported hardware, a requirement, a region, the install or update steps) updates the README where it
  speaks of it (Features, Requirements, Install, Usage, Regions...), and the screenshots when the window
  changes (see Screenshots). Before committing, search the README for what the change makes wrong (e.g.
  "dongle" when any receiver is meant). Internal changes with no visible effect leave it as is; their
  why goes here, in AGENT.md.
- Comments say why, in the style already there; constants with a unit and a reason at the top of the
  file.
- `install.sh` installs per user (`~/.local/share/archangesdr/app`, `~/.local/bin/archangesdr`), no
  root. It lists missing dependencies with the command of the detected distribution.
- Legal: the tool listens and records; it never decodes encrypted traffic, and the default ranges never
  include what must not be listened to. Keep it that way.
