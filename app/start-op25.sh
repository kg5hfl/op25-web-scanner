#!/usr/bin/env bash
# Starts OP25 (rx.py) for one receiver. The scanner-op25 service runs this.
#   ./start-op25.sh                 the first receiver, settings in op25.conf
#   ./start-op25.sh --site tuner2   the second receiver: op25.conf, then sites/tuner2.conf on top
set -euo pipefail
APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SITE=""
if [ "${1:-}" = --site ]; then SITE="${2:?}"; fi
[ -f "$APP_DIR/op25.conf" ] || { echo "Nothing is set up yet. Run: scanner setup" >&2; exit 1; }
load_conf() {
  # shellcheck source=/dev/null
  . "$APP_DIR/op25.conf"
  # shellcheck source=/dev/null
  if [ -n "$SITE" ]; then . "$APP_DIR/sites/$SITE.conf"; fi
}
load_conf

# RSPduo: the second tuner (mode=SL) can only be opened once the first (mode=MA) is running.
if [[ "$SDR_ARGS" == *mode=SL* ]]; then
  echo "$(date '+%F %T') waiting for the RSPduo's first tuner" >&2
  until timeout 30 SoapySDRUtil --find="driver=sdrplay" 2>/dev/null | grep -E 'mode *= *SL' >/dev/null; do sleep 3; done
  sleep 5
  load_conf   # settings may have changed while waiting
fi

SYS_DIR="$APP_DIR/systems/$SYSTEM"
[ -x "$OP25_APPS/rx.py" ] || { echo "rx.py not found in $OP25_APPS. Run the installer again." >&2; exit 1; }
mkdir -p "$APP_DIR/logs"

if [ -n "$CONV_FREQ" ]; then
  CHAN_ARGS=(-f "$CONV_FREQ")   # one fixed channel, no trunking
else
  [ -f "$SYS_DIR/$TRUNK" ] || { echo "missing $SYS_DIR/$TRUNK. Run: scanner apply" >&2; exit 1; }
  # The trunk file names its other files relative to itself, but rx.py has to run from its own folder:
  # hand it a copy with absolute paths.
  RUN_TSV="$APP_DIR/logs/trunk-${SITE:-main}.tsv"
  awk -F'\t' -v OFS='\t' -v d="$SYS_DIR" '
    NR > 1 { for (i = 6; i <= 8; i++) { f = $i; gsub(/"/, "", f)
                                        if (f != "" && substr(f, 1, 1) != "/") $i = "\"" d "/" f "\"" } }
    { print }' "$SYS_DIR/$TRUNK" > "$RUN_TSV"
  CHAN_ARGS=(-2 -T "$RUN_TSV")
  # rx.py only opens the receiver for radios it knows by name (not SDRplay) or when given a frequency.
  # Without this it runs but never listens. Start on the first control channel; trunking takes over.
  FIRST_CC="$(awk -F'\t' 'NR==2 { gsub(/"/, "", $2); split($2, c, ","); printf "%.0f", c[1] * 1e6 }' "$RUN_TSV")"
  [ -n "$FIRST_CC" ] && CHAN_ARGS+=(-f "$FIRST_CC")
fi

LOG="$APP_DIR/logs/op25${SITE:+-$SITE}-stderr.log"
cd "$OP25_APPS"
# -V = voice. -w = send the decoded sound to UDP 127.0.0.1:$UDP_PORT, where server.py picks it up (so no -U).
# --nocrypt = mute encrypted calls. -2 (Phase II) is added for trunked systems above.
# shellcheck disable=SC2206
RX_ARGS=(--args "$SDR_ARGS" -N "$GAIN" -S "$SAMPLE_RATE" -q "$PPM" "${CHAN_ARGS[@]}" -V -w --nocrypt -v 1
         -u "$UDP_PORT" -l "http:127.0.0.1:$OP25_HTTP_PORT" $EXTRA_ARGS)
# GAIN_MODE=0 turns the radio's automatic gain off, so GAIN is what is really used.
[ -n "${GAIN_MODE:-}" ] && RX_ARGS+=(--gain-mode "$GAIN_MODE")

# If the radio is unplugged, rx.py can keep running without hearing anything. Stop it when the log shows the
# device is gone, so systemd starts it again. Until the radio is back it keeps retrying, so plugging it back
# in is all it takes.
LOST='rtlsdr_read_async returned|Master stream has been removed|[Dd]evice has been removed|DeviceRemoved|ServiceNotResponding|readStream.*(error|timeout|TIMEOUT)|SOAPY_SDR_TIMEOUT'
# rx.py ignores TERM so that only stop_rx() below ends it: if it is simply killed, the SDRplay service can
# keep the tuners marked "in use" until it is restarted.
( trap '' TERM INT; exec ./rx.py "${RX_ARGS[@]}" 2> "$LOG" ) &
RX=$!
if [ -n "$SITE" ]; then echo $$ > "$APP_DIR/logs/op25-$SITE.pid"; fi   # the web page restarts us through this
echo "$RX" > "$APP_DIR/logs/rx-${SITE:-main}.pid"

is_running() { [ -n "${1:-}" ] && tr '\0' ' ' < "/proc/$1/cmdline" 2>/dev/null | grep "$2" >/dev/null; }
stop_rx() {   # close the radio cleanly: an RSPduo's second tuner first, then ask rx.py to quit; force it only if stuck
  local f p i
  trap '' TERM INT
  if [[ "$SDR_ARGS" == *mode=MA* ]]; then
    for f in "$APP_DIR"/logs/op25-*.pid; do
      p="$(cat "$f" 2>/dev/null || true)"
      if is_running "$p" start-op25.sh; then kill -TERM "$p" 2>/dev/null || true; fi
    done
    for f in "$APP_DIR"/logs/rx-*.pid; do
      p="$(cat "$f" 2>/dev/null || true)"
      [ "$p" = "$RX" ] && continue
      for i in $(seq 15); do is_running "$p" rx.py || break; sleep 1; done
    done
  fi
  curl -s -m 3 -o /dev/null -H 'Content-Type: application/json' \
    -d '[{"command":"quit","arg1":0,"arg2":0}]' "http://127.0.0.1:$OP25_HTTP_PORT/" || true
  for _ in $(seq 10); do kill -0 "$RX" 2>/dev/null || break; sleep 1; done
  kill -9 "$RX" 2>/dev/null || true
  wait "$RX" 2>/dev/null || true
}
trap 'stop_rx; exit 0' TERM INT

# An SDRplay can vanish with nothing in the log, so also watch its USB address: it changes on every unplug.
# Loading the radio's firmware changes it once at startup, hence the 15 s before noting it.
usb_id() {
  local v
  for v in "${USB_SYS:-/sys/bus/usb/devices}"/*/idVendor; do
    if [ "$(cat "$v" 2>/dev/null)" = 1df7 ]; then echo "$(dirname "$v"):$(cat "$(dirname "$v")/devnum" 2>/dev/null)"; fi
  done
}
USB0="" T0=$SECONDS
while kill -0 "$RX" 2>/dev/null; do
  if [[ "$SDR_ARGS" == *sdrplay* ]] && [ $((SECONDS - T0)) -ge 15 ]; then
    if [ -z "$USB0" ]; then USB0="$(usb_id)"; USB0="${USB0:-missing}"; fi
    if [ "$USB0" = missing ] || [ "$(usb_id)" != "$USB0" ]; then
      echo "$(date '+%F %T') radio unplugged or moved: restarting OP25" >&2
      stop_rx
      exit 1
    fi
  fi
  if grep -qE "$LOST" "$LOG"; then
    echo "$(date '+%F %T') radio lost ($SDR_ARGS): restarting OP25" >&2
    stop_rx
    exit 1
  fi
  sleep 5 & wait $! || true
done
wait "$RX"
