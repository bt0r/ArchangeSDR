#!/bin/bash
# Installs ArchangeSDR for the current user: the program, its translations and default ranges in
# ~/.local/share/archangesdr/app, the command ~/.local/bin/archangesdr, and ~/.local/bin/sdrscanner (its
# former name). Run as your user:
#   ./install.sh               install or update
#   ./install.sh --uninstall   remove the program (settings, ranges and history stay)
set -e
cd "$(dirname "$0")"
DATA="${XDG_DATA_HOME:-$HOME/.local/share}"
APP="$DATA/archangesdr/app"
BIN="$HOME/.local/bin/archangesdr"
OLD_BIN="$HOME/.local/bin/sdrscanner"   # the former name: kept as a second command
OLD_APP="$DATA/sdrscanner/app"          # the former install, replaced by this one

if [ "$1" = --uninstall ]; then
  rm -rf "$APP" "$OLD_APP"
  rm -f "$BIN"
  [ -L "$OLD_BIN" ] && rm -f "$OLD_BIN"
  echo "ArchangeSDR removed (settings, ranges and history are kept)."
  exit 0
fi

mkdir -p "$APP" "$(dirname "$BIN")"
rm -rf "$APP/lang" "$APP/ranges" "$APP/icons"
install -m 755 archangesdr "$APP/archangesdr"
cp -r lang ranges icons "$APP/"
# The build's version, next to the program (the installed copy never asks git: it is no checkout): line 1
# the nearest tag (a commit after a release keeps that release's number), line 2 the commit installed.
# Both come from the repository install.sh sits at the top of, never from one around it (a HOME kept in
# git); "unknown" for what it cannot tell (a copy without .git, a clone without its tags).
version=""
commit=""
if [ "$(git rev-parse --show-toplevel 2>/dev/null)" = "$(pwd -P)" ]; then
  version=$(git describe --tags --abbrev=0 2>/dev/null) || version=""
  commit=$(git rev-parse HEAD 2>/dev/null) || commit=""
fi
printf '%s\n%s\n' "${version:-unknown}" "${commit:-unknown}" > "$APP/version"
ln -sf "$APP/archangesdr" "$BIN"
ln -sf "$APP/archangesdr" "$OLD_BIN"
# The former install goes; its data (if it ran standalone) moves at the first start of ArchangeSDR
rm -rf "$OLD_APP"
rmdir "$DATA/sdrscanner" 2>/dev/null || true

# Dependencies: numpy, GTK 4 from Python, librtlsdr; notify-send for desktop notifications (optional)
missing=()
python3 -c 'import numpy' 2>/dev/null || missing+=(numpy)
python3 -c 'import gi; gi.require_version("Gtk", "4.0")' 2>/dev/null || missing+=("GTK 4 for Python")
python3 -c 'import ctypes.util, sys; sys.exit(not ctypes.util.find_library("rtlsdr"))' 2>/dev/null || missing+=(librtlsdr)
python3 -c 'import sys; sys.exit(sys.version_info < (3, 8))' 2>/dev/null || missing+=("Python 3.8+")

# The install command of the distribution (ID / ID_LIKE of os-release), else every known one
deps_hint() {
  local ids=""
  [ -r /etc/os-release ] && ids="$(. /etc/os-release; echo "$ID $ID_LIKE")"
  case " $ids " in
    *" arch "*) echo "  sudo pacman -S --needed python-numpy python-gobject gtk4 rtl-sdr libnotify" ;;
    *" debian "*|*" ubuntu "*) echo "  sudo apt install python3-numpy python3-gi gir1.2-gtk-4.0 rtl-sdr libnotify-bin" ;;
    *" fedora "*|*" rhel "*) echo "  sudo dnf install python3-numpy python3-gobject gtk4 rtl-sdr libnotify" ;;
    *" suse "*|*" opensuse "*) echo "  sudo zypper install python3-numpy python3-gobject typelib-1_0-Gtk-4_0 rtl-sdr libnotify-tools" ;;
    *)
      echo "  Arch:            sudo pacman -S --needed python-numpy python-gobject gtk4 rtl-sdr libnotify"
      echo "  Debian / Ubuntu: sudo apt install python3-numpy python3-gi gir1.2-gtk-4.0 rtl-sdr libnotify-bin"
      echo "  Fedora:          sudo dnf install python3-numpy python3-gobject gtk4 rtl-sdr libnotify"
      echo "  openSUSE:        sudo zypper install python3-numpy python3-gobject typelib-1_0-Gtk-4_0 rtl-sdr libnotify-tools"
      ;;
  esac
}
if [ ${#missing[@]} -gt 0 ]; then
  echo "Missing: ${missing[*]}"
  deps_hint
fi
command -v gqrx >/dev/null || echo "Optional: GQRX, for \"Join\" (open a frequency)."
command -v lame >/dev/null || command -v ffmpeg >/dev/null ||
  echo "Optional: lame or ffmpeg, to attach the recordings to ntfy notifications in MP3."
python3 -c 'import SoapySDR' 2>/dev/null ||
  echo "Optional: SoapySDR's Python module, for receivers other than RTL-SDR (HackRF, Airspy, SDRplay...)."
# whisper-cli: the free, local transcription (packaged on Arch, Fedora, Debian testing, Ubuntu 26.04+;
# elsewhere whisper.cpp's own instructions, not a copy of them that would age)
if ! command -v whisper-cli >/dev/null; then
  ids=""
  build="build it with https://github.com/ggml-org/whisper.cpp#quick-start, then give its build/bin/whisper-cli in Settings, Transcription, Program"
  [ -r /etc/os-release ] && ids="$(. /etc/os-release; echo "$ID $ID_LIKE")"
  case " $ids " in
    *" arch "*) how="sudo pacman -S whisper-cpp" ;;
    *" fedora "*) how="sudo dnf install whisper-cpp" ;;
    *" debian "*|*" ubuntu "*)
      if apt-cache show whisper.cpp >/dev/null 2>&1; then how="sudo apt install whisper.cpp"
      else how="$build"; fi ;;
    *) how="$build" ;;
  esac
  echo "Optional: whisper-cli, to transcribe the recordings ($how)."
fi
command -v pw-play >/dev/null || command -v paplay >/dev/null || command -v aplay >/dev/null ||
  echo "Optional: pw-play (PipeWire), paplay or aplay, to play the captures and recordings."
case ":$PATH:" in *":$HOME/.local/bin:"*) ;; *) echo "Add ~/.local/bin to your PATH." ;; esac
echo "Done: run archangesdr."
