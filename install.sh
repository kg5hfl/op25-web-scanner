#!/bin/bash
# OP25 Web Scanner installer. Run it as your normal user (not with sudo):
#   bash <(curl -fsSL https://raw.githubusercontent.com/kg5hfl/op25-web-scanner/main/install.sh)
# Safe to run again: it updates the program and keeps your radio systems and settings.
# If it stops part way, fix what it says and run it again. Finished steps are skipped.

main() {
  set -euo pipefail
  REPO=kg5hfl/op25-web-scanner
  OP25_COMMIT=318bae5181262c9c955b9d16554d157caa62b8d7      # the OP25 version this was built and tested with
  RTL_COMMIT=81c394d                                        # RTL-SDR Blog driver (for the V4 on older systems)
  SOAPY_COMMIT=f8cbb81                                      # SoapySDRPlay3
  APP="${SCANNER_DIR:-$HOME/op25-scanner}"
  LOG="$HOME/op25-scanner-install.log"

  say()  { printf '\n\033[1;32m==> %s\033[0m\n' "$*"; }
  warn() { printf '\033[1;33m!!  %s\033[0m\n' "$*"; }
  die()  { printf '\n\033[1;31mSTOPPED: %s\033[0m\n' "$*" >&2; exit 1; }
  ask()  { local a; read -rp "$1" a </dev/tty || a=""; printf '%s' "$a"; }
  yes_to() { [ "${SCANNER_YES:-}" = 1 ] && return 0; case "$(ask "$1 (y/n) ")" in [yY]*) return 0;; *) return 1;; esac; }
  # Long steps: keep the noise in the log, show the end of it if the step fails.
  quiet() {
    local what="$1" t=$SECONDS; shift
    printf '    %s ... ' "$what"
    if "$@" >>"$LOG" 2>&1; then echo "done ($(( (SECONDS - t + 59) / 60 )) min)"
    else
      echo "FAILED"; echo; tail -n 15 "$LOG"
      die "\"$what\" failed. The lines above say why; the whole log is $LOG. See \"If the installer stops\" in the README."
    fi
  }
  apt_get() { sudo env DEBIAN_FRONTEND=noninteractive apt-get -o DPkg::Lock::Timeout=300 -y -q "$@"; }

  # ---------------------------------------------------------------- checks
  [ "$(id -u)" -ne 0 ] || die "Run this as your normal user, without sudo. It asks for your password when it needs it."
  command -v sudo >/dev/null || die "This needs sudo. Log in as root once, run: apt install sudo && usermod -aG sudo YOURNAME   then log in again as you."
  . /etc/os-release
  case "${VERSION_CODENAME:-}" in
    jammy|noble|bookworm|trixie) ;;
    *) die "This needs Ubuntu 22.04 or 24.04, Debian 12 or 13, or Raspberry Pi OS (64-bit). This is ${PRETTY_NAME:-something else}.";;
  esac
  case "$(dpkg --print-architecture)" in amd64|arm64) ;; *) die "This needs a 64-bit system. On a Raspberry Pi, choose the 64-bit version of Raspberry Pi OS.";; esac
  FREE=$(df -Pk "$HOME" | awk 'NR==2 {print int($4 / 1048576)}')
  [ "$FREE" -ge 5 ] || die "Only $FREE GB free. It needs about 5 GB."
  : > "$LOG"

  say "OP25 Web Scanner on ${PRETTY_NAME}"
  echo "    The first install takes 10 to 90 minutes, mostly waiting. A Raspberry Pi is slowest."
  echo "    It may ask for your password now. Nothing shows while you type it."
  sudo -v || die "Your user can't use sudo."

  # ---------------------------------------------------------------- which radio
  RADIO=""
  [ -f "$APP/config/radio" ] && RADIO=$(cat "$APP/config/radio")
  RADIO="${SCANNER_RADIO:-$RADIO}"
  if [ -z "$RADIO" ]; then
    say "Which radio do you have?"
    echo "    1) RTL-SDR (the small USB sticks: RTL-SDR Blog V3, V4, Nooelec and similar)"
    echo "    2) SDRplay (RSP1A, RSP1B, RSPdx, RSPduo and similar)"
    while [ -z "$RADIO" ]; do case "$(ask "    Type 1 or 2: ")" in 1) RADIO=rtl;; 2) RADIO=sdrplay;; esac; done
  fi
  case "$RADIO" in rtl|sdrplay) ;; *) die "SCANNER_RADIO must be rtl or sdrplay.";; esac

  # ---------------------------------------------------------------- packages
  say "Installing what it needs"
  quiet "Updating the package list" apt_get update
  quiet "Installing packages" apt_get install git curl ca-certificates cmake build-essential pkg-config usbutils \
    gnuradio gnuradio-dev gr-osmosdr libosmosdr-dev liborc-0.4-dev libsndfile1-dev libspdlog-dev libboost-all-dev \
    python3-pybind11 pybind11-dev python3-numpy python3-aiohttp python3-waitress python3-requests rtl-sdr librtlsdr-dev libusb-1.0-0-dev

  # ---------------------------------------------------------------- this program: next to this script, or from GitHub
  SRC=$(cd "$(dirname "${BASH_SOURCE[0]:-/nonexistent/x}")" 2>/dev/null && pwd || true)
  if [ ! -f "$SRC/app/server.py" ]; then
    SRC=$(mktemp -d)
    curl -fsSL "https://github.com/$REPO/archive/refs/heads/main.tar.gz" | tar xz -C "$SRC" --strip-components=1 \
      || die "Couldn't download the program from GitHub. Check the internet connection and run this again."
  fi
  mkdir -p "$APP/config" "$APP/logs" "$APP/src"

  # ---------------------------------------------------------------- OP25
  OP25_APPS="$APP/src/op25/op25/gr-op25_repeater/apps"
  if [ "$(cat "$APP/config/op25-built" 2>/dev/null)" != "$OP25_COMMIT" ]; then
    say "Building OP25, the part that decodes the radio (this is the long wait)"
    if [ -d "$HOME/op25" ]; then
      warn "You already have an OP25 in ~/op25. Your files there are left alone, but the two share"
      warn "system files, so the other one may need rebuilding afterwards."
      yes_to "    Go on?" || die "Nothing was changed."
    fi
    [ -d "$APP/src/op25/.git" ] || quiet "Downloading OP25" git clone -b gr310 https://github.com/boatbod/op25 "$APP/src/op25"
    git -C "$APP/src/op25" cat-file -e "$OP25_COMMIT" 2>/dev/null || quiet "Updating OP25" git -C "$APP/src/op25" fetch origin
    git -C "$APP/src/op25" checkout -q -f "$OP25_COMMIT" || die "Couldn't get OP25 version $OP25_COMMIT."
    echo /usr/bin/python3 > "$APP/src/op25/op25/gr-op25_repeater/apps/op25_python"
    # One compiler job per 1.5 GB of memory, or a small Pi runs out and the build dies.
    JOBS=$(awk -v c="$(nproc)" '/MemTotal/ {j = int($2 / 1500000); if (j < 1) j = 1; print (j < c ? j : c)}' /proc/meminfo)
    rm -rf "$APP/src/op25/build"; mkdir "$APP/src/op25/build"
    quiet "Preparing" cmake -S "$APP/src/op25" -B "$APP/src/op25/build"
    quiet "Compiling" make -C "$APP/src/op25/build" -j"$JOBS"
    quiet "Installing" sudo make -C "$APP/src/op25/build" install
    sudo ldconfig
    # OP25's web commands (hold, skip, lockout) arrive wrapped in JSON, which its trunking code ignores.
    python3 - "$OP25_APPS/rx.py" <<'PY'
import sys
p = sys.argv[1]
s = open(p).read()
old = """            if not self.rx_q.full_p():
                self.rx_q.insert_tail(msg)"""
new = """            if not self.rx_q.full_p():
                # op25-web-scanner fix: trunking.update_state() expects the bare command word, but HTTP
                # requests arrive as JSON, so re-wrap them. (Curses commands are already bare.)
                self.rx_q.insert_tail(gr.message().make_from_string(s, -2, msg.arg1(), msg.arg2()))"""
if "op25-web-scanner fix" not in s:
    if s.count(old) != 1:
        sys.exit("rx.py isn't the version this was made for")
    open(p, "w").write(s.replace(old, new))
PY
    PYTHONPATH="" python3 -c "from gnuradio import gr, op25, op25_repeater; import osmosdr" >>"$LOG" 2>&1 \
      || { tail -n 5 "$LOG"; die "OP25 was built but won't load. See \"If the installer stops\" in the README."; }
    echo "$OP25_COMMIT" > "$APP/config/op25-built"
  fi

  # ---------------------------------------------------------------- radio drivers
  if [ "$RADIO" = rtl ]; then
    say "Setting up the RTL-SDR"
    # Linux thinks the stick is a TV tuner and grabs it.
    printf 'blacklist %s\n' dvb_usb_rtl28xxu rtl2832 rtl2830 rtl2838 rtl2832_sdr | sudo tee /etc/modprobe.d/op25-scanner-rtl.conf >/dev/null
    sudo modprobe -r dvb_usb_rtl28xxu rtl2832_sdr rtl2832 2>/dev/null || true
    # Ubuntu 22.04 and Debian 12 ship an old driver that can't tune the RTL-SDR Blog V4. Newer ones can.
    if [[ "$VERSION_CODENAME" =~ ^(jammy|bookworm)$ ]] && [ ! -f "$APP/config/rtl-driver" ]; then
      quiet "Installing build tools" apt_get install debhelper dpkg-dev fakeroot autoconf automake libtool
      rm -rf "$APP/src/rtl"; mkdir "$APP/src/rtl"
      quiet "Downloading the RTL-SDR Blog driver" git clone https://github.com/rtlsdrblog/rtl-sdr-blog "$APP/src/rtl/rtl-sdr-blog"
      git -C "$APP/src/rtl/rtl-sdr-blog" checkout -q "$RTL_COMMIT"
      quiet "Building the RTL-SDR Blog driver" bash -c "cd '$APP/src/rtl/rtl-sdr-blog' && dpkg-buildpackage -b --no-sign"
      quiet "Installing the RTL-SDR Blog driver" sudo dpkg -i "$APP"/src/rtl/librtlsdr0_*.deb "$APP"/src/rtl/librtlsdr-dev_*.deb "$APP"/src/rtl/rtl-sdr_*.deb
      sudo apt-mark hold librtlsdr0 librtlsdr-dev rtl-sdr >/dev/null
      echo "$RTL_COMMIT" > "$APP/config/rtl-driver"
    fi
  else
    say "Setting up the SDRplay"
    if [ ! -e /usr/local/include/sdrplay_api.h ]; then
      RUN=$(ls -t "$HOME"/SDRplay_RSP_API-Linux*.run "$HOME"/Downloads/SDRplay_RSP_API-Linux*.run 2>/dev/null | head -n 1 || true)
      if [ -z "$RUN" ]; then
        echo "    SDRplay's own driver has to come from their site, because you must accept their license."
        echo "      1. Open https://www.sdrplay.com/api/ and download the Linux API (3.15 or newer)."
        echo "      2. Put the file (SDRplay_RSP_API-Linux-....run) in $HOME or $HOME/Downloads."
        echo "      3. Run this installer again. It carries on from here."
        die "Waiting for the SDRplay driver file."
      fi
      echo "    Starting SDRplay's installer. Press space to page through the license, then answer y."
      chmod +x "$RUN"
      (cd "$(dirname "$RUN")" && "$RUN") </dev/tty || die "SDRplay's installer didn't finish."
      [ -e /usr/local/include/sdrplay_api.h ] || die "SDRplay's driver didn't install. Run this again and answer y to its questions."
      sudo ldconfig
    fi
    if [ "$(cat "$APP/config/soapy-built" 2>/dev/null)" != "$SOAPY_COMMIT" ]; then
      quiet "Installing SoapySDR" apt_get install libsoapysdr-dev soapysdr-tools
      # Another Soapy driver that also claims SDRplay radios, and shows them twice.
      dpkg -s soapysdr0.8-module-mirisdr >/dev/null 2>&1 && quiet "Removing a driver that clashes" apt_get remove soapysdr0.8-module-mirisdr
      [ -d "$APP/src/SoapySDRPlay3/.git" ] || quiet "Downloading SoapySDRPlay3" git clone https://github.com/pothosware/SoapySDRPlay3 "$APP/src/SoapySDRPlay3"
      git -C "$APP/src/SoapySDRPlay3" checkout -q "$SOAPY_COMMIT"
      rm -rf "$APP/src/SoapySDRPlay3/build"
      quiet "Preparing SoapySDRPlay3" cmake -S "$APP/src/SoapySDRPlay3" -B "$APP/src/SoapySDRPlay3/build"
      quiet "Building SoapySDRPlay3" make -C "$APP/src/SoapySDRPlay3/build"
      quiet "Installing SoapySDRPlay3" sudo make -C "$APP/src/SoapySDRPlay3/build" install
      sudo ldconfig
      echo "$SOAPY_COMMIT" > "$APP/config/soapy-built"
    fi
    sudo systemctl enable -q --now sdrplay 2>/dev/null || warn "The sdrplay service didn't start. Reboot, then run: scanner check"
  fi
  echo "$RADIO" > "$APP/config/radio"
  # Let your user open the radio, without a reboot.
  sudo usermod -aG plugdev "$(id -un)"
  sudo udevadm control --reload 2>/dev/null && sudo udevadm trigger --subsystem-match=usb 2>/dev/null || true

  # ---------------------------------------------------------------- the program itself
  say "Installing the scanner"
  cp -R "$SRC/app/." "$APP/"
  mkdir -p "$APP/examples"; cp "$SRC"/examples/* "$APP/examples/"
  chmod +x "$APP"/*.sh
  sudo install -m 755 "$SRC/scanner.sh" /usr/local/bin/scanner
  sudo sed -i "s|@APP_DIR@|$APP|g" /usr/local/bin/scanner
  for f in "$SRC"/services/*.service; do
    sed -e "s|@USER@|$(id -un)|g" -e "s|@APP_DIR@|$APP|g" "$f" | sudo tee "/etc/systemd/system/$(basename "$f")" >/dev/null
  done
  sudo systemctl daemon-reload
  if command -v ufw >/dev/null && [[ "$(sudo ufw status)" == *"Status: active"* ]]; then sudo ufw allow 8000/tcp >/dev/null; fi

  # ---------------------------------------------------------------- frequencies and talkgroups
  if [ -f "$APP/config/scanner.json" ]; then
    say "Updating. Your radio systems and settings stay as they are."
    python3 "$APP/setup.py" build
    /usr/local/bin/scanner restart
  elif [ "${SCANNER_YES:-}" = 1 ] && [ -z "${SCANNER_SETUP:-}" ]; then
    echo; echo "    Installed. Now run:  scanner setup"
  else
    say "Now your frequencies and talkgroups"
    /usr/local/bin/scanner setup || true
  fi
}
main "$@"
