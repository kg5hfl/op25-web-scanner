# AI handoff: OP25 Web Scanner

This file is for AI assistants (Claude, ChatGPT, Gemini, Copilot and others). It has what you need to help someone
install, set up, fix or change this project. People: see [README.md](README.md#get-help-from-an-ai) for how to use it.

- Repository: https://github.com/kg5hfl/op25-web-scanner
- People's guide, with troubleshooting for every step:
  https://raw.githubusercontent.com/kg5hfl/op25-web-scanner/main/README.md

If you can open links, read the guide too. If you can't, don't guess what it says: ask the person to paste the part you need.

## What it is

It turns a Linux computer and a USB radio into a P25 scanner that plays in a web browser on the home network. OP25
(boatbod's version) decodes the radio. This project adds the installer, the `scanner` command and the web page.

- **Systems it installs on:** Ubuntu 22.04 and 24.04, Debian 12 and 13, Raspberry Pi OS 64-bit. Only `amd64` and `arm64`.
- **Radios:** RTL-SDR (including the Blog V3 and V4) and SDRplay.
- **Plays:** P25 Phase 1 and 2, trunked systems or one single P25 channel at a time.
- **Can't play:** encrypted calls, analog FM, DMR, NXDN, EDACS, Motorola Type II.
- **Not tried yet:** this installer with an SDRplay, Debian 12, Raspberry Pi OS. Say so if the person has one of these.

---

# Part 1: Helping someone use it

## How to help

- Most people here are radio listeners, not programmers. Give one step at a time, with the exact command to paste, and say
  what they should see.
- **Never make up frequencies, control channels or talkgroup numbers.** Ask the person to copy them from
  [radioreference.com](https://www.radioreference.com). A wrong number looks the same as a broken radio.
- Look before you change things. Start with `scanner check`, then `scanner logs`.
- Use the `scanner` command. Don't edit `op25.conf`, `sites/` or `systems/my/`: they're rewritten each time.
- Run the installer and `scanner` as the normal user, without `sudo`. They ask for the password when they need it.
- The person types their own password. Never ask them to send it to you.
- `scanner check` and `scanner logs` can show home network addresses and frequencies. Tell people to take out what they
  don't want to share before posting it in public.
- There is no way to hear encrypted calls. Don't suggest one.

## Ask this first

1. What do you want to do: install it, set up frequencies, fix a problem, or change how it works?
2. Which computer and system? (`cat /etc/os-release` and `dpkg --print-architecture`)
3. Which radio, and what antenna? Where is the antenna?
4. For setup: which county and P25 system? Ask for the RadioReference rows for the nearest site and the talkgroups.
5. For a problem: what does `scanner check` print?

## Install

```
bash <(curl -fsSL https://raw.githubusercontent.com/kg5hfl/op25-web-scanner/main/install.sh)
```

It takes about 10 minutes on a PC, and an hour or more on a Raspberry Pi. It's safe to run again: finished steps are skipped.
The full log is `~/op25-scanner-install.log`. An SDRplay's driver has to be downloaded first, by the person, from
sdrplay.com/api (they have to accept its license). If there's already an OP25 in `~/op25`, the two share system files, so the
other one may need rebuilding.

## Commands

| Command | What it does |
|---|---|
| `scanner` or `scanner check` | Checks everything, says how to fix what's wrong, and shows the web address |
| `scanner setup` | Questions: frequencies, talkgroups, one or two receivers |
| `scanner tune` | Tries gain settings and corrects the frequency error, about 5 minutes |
| `scanner apply` | Uses settings files that were edited by hand |
| `scanner gain 36` | Sets the gain of the system the first receiver is on. On an SDRplay: `scanner gain IFGR:40,RFGR:4`, where lower numbers are more gain |
| `scanner ppm -2` | Sets the frequency correction. Two numbers if there are two receivers |
| `scanner restart` | Restarts everything in a safe order |
| `scanner logs` | The last lines of each log |
| `scanner update` | Gets the newest version and keeps the settings |
| `scanner uninstall` | Removes it, **with the frequencies and talkgroups** |

## Settings you can prepare for someone

Everything a person enters is in two places under `~/op25-scanner/config/`. After changing either, run `scanner apply`.

**`talkgroups/<system>.csv`**, one file for each system. This is the most useful thing to make from a pasted RadioReference
table:

```
tgid,name,group,mode,priority
1001,Sheriff Dispatch,Sheriff,D,1
2001,Fire Dispatch,Fire,D,1
2002,Fire Ground,Fire,D,
3001,Narcotics,Sheriff,DE,
```

- `tgid`: the decimal number (DEC), not the hex one.
- `group`: each group becomes a button on the page.
- `mode`: as on RadioReference. `DE` and `TE` are always encrypted, so they're blocked. `De` and `Te` are sometimes
  encrypted, so they're kept.
- `priority`: 1 to 5, and 1 cuts in on 2. Empty means 2.
- A real RadioReference CSV download works as it is.
- 65535 means "everything" on many scanners. It isn't a real talkgroup.

In `scanner setup`, people can also paste lines like `1001 Sheriff Dispatch`, with `[Sheriff]` on its own line to start a
group and `done` at the end.

**`scanner.json`**, the radio systems. `scanner setup` is the safer way to change it. Its shape:

```json
{
  "receivers": 1,
  "ppm": [0, 0],
  "systems": {
    "county": {
      "name": "County",
      "type": "trunked",
      "control": [770.10625, 770.35625],
      "voice": [774.10625],
      "play": "listed",
      "gain": "LNA:36"
    }
  }
}
```

`type` is `trunked` or `channel` (one P25 channel that isn't trunked). `control` is in MHz. `voice` is optional: `scanner tune`
looks there if the control channel isn't where it should be. `play` is `listed` or `all`. `tdma_cc: true` is for the few
systems with a TDMA control channel, and `scanner tune` finds that out by itself. The system's key (`county`) is also the
name of its talkgroup file.

## Finding a problem

The number that matters is **control channel messages a second**, shown by `scanner check` and on the page: 25 or more is
excellent, 15 to 25 good, 5 to 15 fair, under 5 weak. It drops for a moment during calls, which is normal.

Work in this order:

1. **Does the computer see the radio?** `lsusb` shows Realtek or RTL2838 (RTL-SDR), or `1df7` (SDRplay).
2. **Are the services running?** `systemctl status scanner-op25 scanner-web --no-pager`
3. **Is there a signal?** If it's 0, it's the antenna, the frequencies, or the wrong site, in that order. The control channels
   must be for the site nearest the person, not only the right system.
4. **Good signal, but no calls?** Set **All talkgroups** to On on the page. If calls play then, the listed talkgroups are quiet,
   wrong, or not carried by that site.
5. **Calls show, but no sound?** Press Stop, then Start. On an iPhone, turn off silent mode.
6. **Choppy voices?** Weak signal or wrong gain. A better antenna position helps more than any setting. Too much gain, close to
   a tower, is also bad.

| Seen | Likely reason |
|---|---|
| `PLL not locked` in the logs, no signal | An RTL-SDR Blog V4 with an old driver. Run the installer again and check that `rtl_test -t` says "RTL-SDR Blog V4 Detected" |
| `usb_claim_interface error` or "device busy" | Another program has the radio |
| An SDRplay is dead after a restart | Unplug its USB for 5 seconds. Then `sudo systemctl restart sdrplay` and `scanner restart` |
| Error 403 on the page | They're outside the home network. That's on purpose |
| The compiler was `Killed` during the install | Out of memory. Close other programs and run the installer again |

**Never stop only `scanner-op25-site@tuner2` on an SDRplay RSPduo.** That jams SDRplay's service. Use `scanner restart`.

## Safety

The page has no password. It answers only private and VPN addresses. **Don't tell anyone to open port 8000 on their router**
or to remove that check. For listening away from home, use a VPN such as WireGuard or Tailscale.

---

# Part 2: Changing the code

## How it fits together

```
radio -> OP25 rx.py --sound, UDP 23456--> server.py --> browser (WebSocket /ws, or /stream.wav with the screen off)
              ^----status and commands, HTTP 8080----^
```

The second receiver uses UDP 23466 and HTTP 8082. The page is on port 8000.

| File | What it does |
|---|---|
| `install.sh` | Packages, OP25 (a fixed version), radio drivers, services. The whole script is inside `main()`, so a broken download runs nothing |
| `scanner.sh` | The `scanner` command |
| `app/setup.py` | The questions, reading talkgroups, `build()`, tuning, `check` |
| `app/server.py` | The web server: `Op25Link` talks to OP25, `Gate` filters groups, `Floor` lets one receiver be heard at a time |
| `app/switcher.py` | Switching systems, and the All talkgroups switch |
| `app/sites_page.py`, `app/static/` | The Sites page, and the pages themselves (plain HTML and JavaScript, no build step) |
| `app/start-op25.sh`, `app/start-web.sh` | What the services run. The first also notices an unplugged radio |
| `services/` | systemd units. The installer fills in `@USER@` and `@APP_DIR@` |
| `tests/` | Unit tests, a stand-in for OP25, and a live test of the page |

It's installed in `~/op25-scanner`. `config/` is the person's. `build()` in `setup.py` makes `op25.conf`, `sites/tuner2.conf` and
`systems/my/` from it.

## Things that are easy to break

- **OP25 sends sound over UDP only with `-w`**, and `-U` must stay off, or OP25 takes the port that `server.py` needs.
- **The installer patches OP25's `rx.py`.** Without it, Hold, Skip, Lockout and whitelist reloads sent over HTTP do nothing. The
  patch is made for the exact version in `OP25_COMMIT`. If you change the version, check the patch.
- **Sound packets don't say which talkgroup they're from.** `Gate` holds the start of each call until a status reply that was
  asked for *after* the sound arrived. Removing that wait lets unwanted calls through.
- **An empty OP25 whitelist means "play everything".** That's why locking out the only listed talkgroup is refused.
- **OP25 doesn't report Hold.** `server.py` keeps track of it.
- **RSPduo:** the first tuner (`mode=MA`) must be running before the second (`mode=SL`) opens, and closes last.
- **In `tune()`, judge frequency correction by the error in Hz**, not by the message rate, which drops during calls.
- **Names go into shell settings files and OP25's tables.** Always pass them through `clean()`.
- Keep the check for home addresses and `Origin` in `server.py`. There is no password behind it.
- Shell scripts need LF line endings.
- `scanner update` installs whatever is on `main`, so test before merging.

## Testing without a radio

```
python3 -m unittest discover tests          # what people type, and the files made from it
shellcheck -S warning install.sh scanner.sh app/*.sh
```

`tests/fake_rx.py` stands in for OP25's `rx.py`: same options, test tones as calls. On a test machine with the scanner installed,
put it in place of `~/op25-scanner/src/op25/op25/gr-op25_repeater/apps/rx.py`. `tests/live_page.py` then checks the page. Its first
lines say which systems it expects. Don't do this on a scanner someone is using.

A pass with the fake radio doesn't prove reception. Say plainly what was tried on a real radio and what wasn't.

## Style

Few dependencies (Python's own library and `aiohttp`), no build step, plain words in everything people read. Every error should
say what to do next. If behavior changes, update README.md and this file too. Use made-up frequencies and talkgroups in examples and
tests, never someone's real settings.
