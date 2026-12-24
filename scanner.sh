#!/bin/bash
# scanner: check | setup | tune | apply | gain | ppm | restart | logs | update | uninstall
APP="@APP_DIR@"
[ "$(id -u)" -ne 0 ] || { echo "Run it without sudo. It asks for your password when it needs it."; exit 1; }
setup() { python3 -B "$APP/setup.py" "$@"; }
UNITS=(scanner-op25 scanner-web)

restart() {
  local second=""
  [ -f "$APP/sites/tuner2.conf" ] && second=1
  sudo systemctl enable -q "${UNITS[@]}"
  # Never stop an RSPduo's second tuner by itself: that jams SDRplay's service. Stopping the first closes both.
  sudo systemctl stop scanner-op25
  sudo systemctl stop 'scanner-op25-site@*' 2>/dev/null
  if [ -n "$second" ]; then sudo systemctl enable -q scanner-op25-site@tuner2
  else sudo systemctl disable -q scanner-op25-site@tuner2 2>/dev/null; fi
  sudo systemctl reset-failed 'scanner-*' 2>/dev/null
  sudo systemctl start scanner-op25
  [ -z "$second" ] || sudo systemctl start scanner-op25-site@tuner2
  sudo systemctl restart scanner-web
}

address() {
  echo; echo "Open this on a phone or computer on your home network:"
  for ip in $(hostname -I); do case "$ip" in *:*|172.17.*) ;; *) printf '    \033[1mhttp://%s:8000\033[0m\n' "$ip";; esac; done
}

case "${1:-check}" in
check)
  setup check; bad=$?
  address
  exit $bad;;
setup)
  setup wizard || exit 1
  echo "Starting the scanner..."
  restart
  if setup plugged; then
    echo
    read -rp "Find the best settings for your antenna now? It takes about 5 minutes. (y/n) " A </dev/tty
    case "$A" in [yY]*) setup tune;; *) echo "You can do it later with: scanner tune";; esac
  fi
  echo; echo "Checking..."
  setup check; address;;
tune) setup tune;;
apply) setup build && restart && echo "Done.";;
gain|ppm) setup "$@" && restart && echo "Done. Check the signal in a minute with: scanner check";;
restart)
  restart
  [ "${2:-}" = quiet ] || echo "Restarted. Give it 30 seconds.";;
logs)
  echo "---- what the services said"
  sudo journalctl -u 'scanner-*' -n 25 --no-pager -o short-iso
  for f in "$APP"/logs/*-stderr.log; do [ -f "$f" ] && { echo; echo "---- ${f##*/}"; tail -n 25 "$f"; }; done;;
update) bash <(curl -fsSL https://raw.githubusercontent.com/kg5hfl/op25-web-scanner/main/install.sh);;
uninstall)
  read -rp "Remove the scanner, with your frequencies and talkgroups? (y/n) " A </dev/tty
  case "$A" in [yY]*) ;; *) echo "Nothing was changed."; exit;; esac
  sudo systemctl disable -q --now scanner-op25 scanner-web
  sudo systemctl disable -q --now scanner-op25-site@tuner2 2>/dev/null
  if [ -f "$APP/src/op25/build/install_manifest.txt" ]; then
    sudo xargs -d '\n' rm -f < "$APP/src/op25/build/install_manifest.txt"
    # Then the folders that were only OP25's: Python would still find an empty one.
    mapfile -t dirs < <(xargs -d '\n' dirname < "$APP/src/op25/build/install_manifest.txt" | grep -E '^/usr/local/.*/[^/]*op25[^/]*(/|$)' | sort -ru)
    for d in "${dirs[@]}"; do
      sudo rm -rf "$d/__pycache__"
      while [[ "$d" == /usr/local/*op25* ]] && sudo rmdir "$d" 2>/dev/null; do d=$(dirname "$d"); done
    done
  fi
  [ -f "$APP/config/rtl-driver" ] && sudo apt-mark unhold librtlsdr0 librtlsdr-dev rtl-sdr >/dev/null
  sudo rm -f /etc/systemd/system/scanner-op25.service /etc/systemd/system/scanner-op25-site@.service \
    /etc/systemd/system/scanner-web.service /etc/modprobe.d/op25-scanner-rtl.conf
  sudo systemctl daemon-reload; sudo ldconfig
  # Only a folder this installer made.
  [ -f "$APP/config/op25-built" ] && [ "$APP" != "$HOME" ] && rm -rf "$APP"
  sudo rm -f /usr/local/bin/scanner
  echo "Removed. The packages it installed (GNU Radio and others) are still there.";;
*)
  cat <<'H'
scanner            check everything and show the web address
scanner setup      add, change or remove frequencies and talkgroups
scanner tune       find the best gain for your antenna (about 5 minutes)
scanner apply      use a talkgroup file you edited
scanner gain 36    set the gain by hand
scanner ppm -2     set the frequency correction by hand
scanner restart    restart it
scanner logs       show what went wrong
scanner update     get the newest version, keeping your settings
scanner uninstall  remove it
H
  exit 1;;
esac
