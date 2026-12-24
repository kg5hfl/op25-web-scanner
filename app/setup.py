#!/usr/bin/env python3
"""
Setup for OP25 Web Scanner. People normally reach it through the "scanner" command:

  scanner setup    questions: frequencies, talkgroups          (setup.py wizard)
  scanner apply    use edited talkgroup files                  (setup.py build)
  scanner tune     find the best gain by trying them           (setup.py tune)
  scanner check    what works, what doesn't, what to do        (setup.py check)

What you enter is kept in config/: scanner.json (radio systems) and talkgroups/<system>.csv.
"build" writes everything OP25 and the web page need from those two, so nothing else is edited by hand.
"""
import csv
import io
import json
import os
import re
import signal
import subprocess
import sys
import time
import unicodedata
import urllib.request
from pathlib import Path

APP = Path(os.environ.get("SCANNER_DIR") or Path(__file__).resolve().parent)
CONFIG, DATA = APP / "config", APP / "systems" / "my"
JSON = CONFIG / "scanner.json"
TG_DIR = CONFIG / "talkgroups"
USB = Path(os.environ.get("USB_SYS", "/sys/bus/usb/devices"))
PORT = 8000
BEGIN = "# >>> system switch (written by the panel; choices are in systems/*/choices.json)"
END = "# <<< system switch"
DEFAULT_GAIN = {"rtl": "LNA:36", "sdrplay": "IFGR:40,RFGR:4"}
# Strongest first. RTL-SDR: gain in dB. SDRplay: gain REDUCTION, so lower numbers are more gain.
TRY_GAINS = {"rtl": ["LNA:49", "LNA:42", "LNA:36", "LNA:30", "LNA:22"],
             "sdrplay": ["IFGR:30,RFGR:1", "IFGR:35,RFGR:1", "IFGR:40,RFGR:1", "IFGR:40,RFGR:4", "IFGR:50,RFGR:4"]}
SDRPLAY_MODELS = {"2500": "RSP1", "3000": "RSP1A", "3010": "RSP2", "3020": "RSPduo", "3030": "RSPdx",
                  "3050": "RSP1B", "3060": "RSPdx-R2"}


class Problem(Exception):
    """Something the person has to fix; the text is shown as it is."""


# --------------------------------------------------------------------------- small helpers
def clean(text, limit=40):
    """Names end up in shell settings files, OP25's tables and the web page: keep them plain."""
    text = unicodedata.normalize("NFKD", str(text)).encode("ascii", "ignore").decode()
    text = re.sub(r"[^A-Za-z0-9 /&()+.'#_:-]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()[:limit].strip()


def make_key(name, taken):
    base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:24].strip("-") or "system"
    key, n = base, 2
    while key in taken:
        key, n = f"{base}-{n}", n + 1
    return key


def mhz(f):
    return ("%.6f" % f).rstrip("0").rstrip(".") if f != int(f) else "%.1f" % f


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def radio_type():
    try:
        r = (CONFIG / "radio").read_text().strip()
    except OSError:
        r = "rtl"
    return r if r in DEFAULT_GAIN else "rtl"


def load():
    try:
        cfg = json.loads(JSON.read_text(encoding="utf-8"))
    except FileNotFoundError:
        cfg = {}
    except ValueError as e:
        raise Problem(f"{JSON} has a typing mistake: {e}")
    cfg.setdefault("receivers", 1)
    cfg.setdefault("ppm", [0, 0])
    cfg.setdefault("systems", {})
    return cfg


def save(cfg):
    write(JSON, json.dumps(cfg, indent=2) + "\n")


# --------------------------------------------------------------------------- reading what people type
def parse_freqs(text):
    """Frequencies in MHz from typed or pasted text.

    RadioReference marks control channels with a c (or a, for alternate) right after the number, e.g.
    770.60625c. Returns (marked, plain): the marked ones and the rest.
    """
    marked, plain = [], []
    for num, mark in re.findall(r"(?<![\w.])(\d{2,4}\.\d{1,6}|\d{8,10})([caCA]?)(?![\w.])", text):
        f = float(num)
        if f > 1e6:
            f /= 1e6
        f = round(f, 6)
        if not 24 <= f <= 1800:
            continue
        out = marked if mark else plain
        if f not in marked and f not in plain:
            out.append(f)
    return marked, plain


HEADER = {"tgid": ("decimal", "dec", "tgid", "talkgroup", "id"), "hex": ("hex",), "mode": ("mode",),
          "name": ("alpha tag", "alpha_tag", "name", "tag name", "label"), "description": ("description",),
          "group": ("group", "category"), "priority": ("priority",)}
MODE = re.compile(r"(?:D|T|A|M|E|TM|DM|AE|DE|De|TE|Te)(?:\s+enc)?", 0)


def parse_talkgroups(text, default_group):
    """Talkgroups from a RadioReference CSV download, a table copied from its web page, or simple typed lines.

    Simple lines are "number name". A line like [Fire] starts a group, which becomes a button on the page.
    Returns (rows, skipped lines, everything) where everything means the wildcard 65535 was listed.
    """
    rows, skipped, everything = {}, [], False
    text = text.lstrip("\ufeff")
    group = default_group

    def add(tgid, name, grp, mode="", priority=""):
        nonlocal everything
        if tgid == 65535:   # scanners use it to mean "every talkgroup"
            everything = True
            return True
        if not 0 < tgid < 65535:
            return False
        priority = str(priority or "").strip()
        rows[tgid] = {"tgid": tgid, "name": clean(name) or f"TG {tgid}", "group": clean(grp, 30) or default_group,
                      "mode": (mode or "").strip(), "priority": priority if priority in ("1", "2", "3", "4", "5") else ""}
        return True

    # ---- a CSV with a header line
    lines = text.splitlines()
    first = next((i for i, l in enumerate(lines) if l.strip()), None)
    if first is not None and "," in lines[first]:
        heads = [h.strip().strip('"').lower() for h in next(csv.reader([lines[first]]))]
        col = {k: next((heads.index(n) for n in names if n in heads), None) for k, names in HEADER.items()}
        if col["tgid"] is not None:
            for r in csv.reader(io.StringIO("\n".join(lines[first + 1:]))):
                get = lambda k: r[col[k]].strip() if col[k] is not None and col[k] < len(r) else ""
                if not any(x.strip() for x in r):
                    continue
                if not get("tgid").isdigit() or not add(int(get("tgid")), get("name") or get("description"),
                                                        get("group"), get("mode"), get("priority")):
                    skipped.append(",".join(r))
            return list(rows.values()), skipped, everything

    # ---- pasted table or typed lines
    for line in lines:
        s = line.strip()
        if not s or s.lower() in ("online", "offline"):   # RadioReference puts these between rows
            continue
        m = re.fullmatch(r"\[(.+)\]", s)
        if m:
            group = m.group(1)
            continue
        if re.match(r"(dec|decimal)\b", s, re.I):
            continue
        parts = [p.strip() for p in re.split(r"\t+", s)] if "\t" in s else re.split(r"\s*,\s*|\s+", s, maxsplit=3)
        if not parts[0].isdigit():
            skipped.append(line)
            continue
        tgid = int(parts[0])
        is_hex = len(parts) > 1 and re.fullmatch(r"[0-9a-fA-F]+", parts[1]) and int(parts[1], 16) == tgid
        if is_hex and len(parts) > 2:           # DEC HEX MODE NAME DESCRIPTION TAG
            has_mode = MODE.fullmatch(parts[2])
            name = parts[3] if has_mode and len(parts) > 3 else "" if has_mode else " ".join(parts[2:])
            ok = add(tgid, name, group, parts[2] if has_mode else "")
        elif "\t" in s:                         # NUMBER NAME [GROUP]
            ok = add(tgid, parts[1] if len(parts) > 1 else "", parts[2] if len(parts) > 2 else group)
        else:
            ok = add(tgid, re.sub(r"^\d+[\s,]*", "", s), group)
        if not ok:
            skipped.append(line)
    return list(rows.values()), skipped, everything


def encrypted(row):
    """Fully encrypted, in RadioReference's codes: DE or TE. De / Te means sometimes, so those are kept."""
    return bool(re.match(r"[A-Z]*E\b", row["mode"]))


def tg_file(key):
    return TG_DIR / f"{key}.csv"


def load_talkgroups(key, system):
    try:
        text = tg_file(key).read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return []
    rows, skipped, everything = parse_talkgroups(text, system["name"])
    if skipped:
        print(f"  ! {tg_file(key)}: {len(skipped)} line(s) not understood, the first is: {skipped[0][:60]}")
    return rows


def save_talkgroups(key, rows):
    out = io.StringIO()
    w = csv.writer(out, lineterminator="\n")
    w.writerow(["tgid", "name", "group", "mode", "priority"])
    for r in rows:
        w.writerow([r["tgid"], r["name"], r["group"], r["mode"], r["priority"]])
    write(tg_file(key), out.getvalue())


# --------------------------------------------------------------------------- build: OP25's and the page's files
def usb_radios():
    """[(type, model, serial)] of the SDRs plugged in, read from Linux without touching them."""
    found = []
    for d in sorted(USB.glob("*")):
        try:
            vid, pid = (d / "idVendor").read_text().strip(), (d / "idProduct").read_text().strip()
        except OSError:
            continue
        def text(name):
            try:
                return (d / name).read_text(errors="replace").strip()
            except OSError:
                return ""
        if vid == "0bda" and pid in ("2832", "2838"):
            found.append(("rtl", f"{text('manufacturer')} {text('product')}".strip() or "RTL-SDR", text("serial")))
        elif vid == "1df7":
            found.append(("sdrplay", SDRPLAY_MODELS.get(pid, "SDRplay"), ""))
    return found


def receiver_args(kind, count):
    """OP25 device settings for each receiver."""
    if kind == "sdrplay":
        base = "soapy=0,driver=sdrplay"
        return [base] if count == 1 else [base + ",mode=MA", base + ",mode=SL"]   # RSPduo: both tuners
    serials = [s for k, _, s in usb_radios() if k == "rtl"]
    named = [s for s in serials if re.fullmatch(r"(?=.*[A-Za-z])[\w-]+", s)]
    if count == 2 and len(set(named)) >= 2:
        return [f"rtl={s}" for s in sorted(set(named))[:2]]
    return [f"rtl={i}" for i in range(count)]


def current_system(conf):
    try:
        m = re.search(r'^TUNER_SYSTEM="([\w-]+)"', conf.read_text(encoding="utf-8"), re.M)
        return m.group(1) if m else None
    except OSError:
        return None


def build():
    cfg, kind = load(), radio_type()
    systems = cfg["systems"]
    if not systems:
        raise Problem("There are no radio systems yet. Run: scanner setup")
    count = 2 if cfg["receivers"] == 2 and len(systems) > 1 else 1
    choices, all_rows, used_groups, toggles, order = {}, [], set(), {}, list(systems)
    DATA.mkdir(parents=True, exist_ok=True)
    for old in list(DATA.glob("trunk-*.tsv")) + list(DATA.glob("tg-*.tsv")):
        old.unlink()

    for key, s in systems.items():
        if not s.get("control"):
            raise Problem(f"{s['name']} has no frequency. Run: scanner setup")
        gain = s.get("gain") or DEFAULT_GAIN[kind]
        c = {"label": s["name"], "name": s["name"], "gain": gain}
        rows = [] if s["type"] == "channel" else load_talkgroups(key, s)
        groups = {}
        for r in rows:                      # a group name can only belong to one system
            g = r["group"]
            taken = g in used_groups or any(g == o["name"] for k, o in systems.items() if k != key)
            if taken and g not in groups:
                g = clean(f"{g} ({s['name']})", 60)
            groups.setdefault(r["group"], g)
            r["group"] = groups[r["group"]]
        names = list(dict.fromkeys(groups.values())) or [s["name"]]
        if names == [s["name"]] and names[0] in used_groups:
            names = [f"{s['name']} (2)"]
        used_groups.update(names)
        c["groups"] = names
        choices[key] = c

        if s["type"] == "channel":
            c["conv_freq"] = "%d" % round(s["control"][0] * 1e6)
            c["extra_args"] = "-o 25000"
            continue
        extra = ["-o 25000"] if kind == "rtl" else []   # keep off the RTL-SDR's center spike
        if s.get("tdma_cc"):
            extra.append("--tdma-cc")
        c["extra_args"] = " ".join(extra)
        c["trunk"] = f"trunk-{key}.tsv"
        play = [r for r in rows if not encrypted(r)]
        ids = "".join(f"{r['tgid']}\n" for r in sorted(play, key=lambda r: r["tgid"]))
        # Third column = priority: with "all talkgroups" on, a listed one cuts in on one that isn't (3).
        write(DATA / f"tg-{key}-names.tsv", "".join(f"{r['tgid']}\t{r['name']}\t{r['priority'] or 2}\n" for r in rows))
        write(DATA / f"tg-{key}-block.tsv", "".join(f"{r['tgid']}\n" for r in rows if encrypted(r)))
        if play:
            c["all_switch"] = {"label": f"{s['name']}: all talkgroups", "whitelist": f"tg-{key}-play.tsv",
                               "dispatch": f"tg-{key}-listed.tsv",
                               "on_hint": "On: every talkgroup on this system plays, listed or not. Yours go first.",
                               "off_hint": f"Off: only the {len(play)} in your list play." if len(play) > 1 else "Off: only the one in your list plays."}
            write(DATA / f"tg-{key}-listed.tsv", ids)
            toggles[key] = s.get("play") == "all"
        else:
            c["play_all"] = True
        write(DATA / f"tg-{key}-play.tsv", ids if play and not toggles[key] else "# every talkgroup\n")
        cols = ["Sysname", "Control Channel List", "Offset", "NAC", "Modulation", "TGID Tags File", "Whitelist",
                "Blacklist", "Center Frequency"]
        vals = [s["name"], ",".join(mhz(f) for f in s["control"] + s.get("searching", [])), "0", s.get("nac", "0"), "cqpsk",
                f"tg-{key}-names.tsv", f"tg-{key}-play.tsv", f"tg-{key}-block.tsv", ""]
        write(DATA / c["trunk"], "\n".join("\t".join(f'"{x}"' for x in r) for r in (cols, vals)) + "\n")
        all_rows += rows

    out = io.StringIO()
    w = csv.writer(out, lineterminator="\n")
    w.writerow(["tgid", "hex", "mode", "alpha_tag", "description", "tag", "category"])
    for r in all_rows:
        w.writerow([r["tgid"], "%x" % r["tgid"], r["mode"], r["name"], "", "", r["group"]])
    old_csv = (DATA / "talkgroups.csv").read_text(encoding="utf-8") if (DATA / "talkgroups.csv").exists() else ""
    write(DATA / "talkgroups.csv", out.getvalue())
    # The page's On/Off switches are kept, except where the setup answer changed since the last build.
    built = DATA / "toggles.built.json"
    try:
        was, now = json.loads(built.read_text()), json.loads((DATA / "toggles.json").read_text())
    except (OSError, ValueError):
        was, now = {}, {}
    write(DATA / "toggles.json", json.dumps({k: now.get(k, v) if was.get(k) == v else v for k, v in toggles.items()}))
    write(built, json.dumps(toggles))

    confs = ["op25.conf", "sites/tuner2.conf"][:count]
    tuners = [{"name": f"Tuner {i + 1}" if count > 1 else "Radio", "conf": c, "options": order} for i, c in enumerate(confs)]
    new_choices = json.dumps({"tuners": tuners, "systems": choices}, indent=2) + "\n"
    old_choices = (DATA / "choices.json").read_text(encoding="utf-8") if (DATA / "choices.json").exists() else ""
    write(DATA / "choices.json", new_choices)
    names_of = lambda text: [s["groups"] for s in json.loads(text)["systems"].values()] if text else []
    if old_csv and names_of(old_choices) != names_of(new_choices):
        (DATA / "listen_groups.json").unlink(missing_ok=True)   # new groups: start with "All" so they can be heard

    picked = []
    for conf in confs:
        k = current_system(APP / conf)
        picked.append(k if k in systems and k not in picked else next(x for x in order if x not in picked))
    args = receiver_args(kind, count)
    for i, conf in enumerate(confs):
        c = choices[picked[i]]
        block = "\n".join([BEGIN, f'TUNER_SYSTEM="{picked[i]}"', f'SITE_NAME="{c["name"]}"',
                           f'SITE_GROUPS="{",".join(c["groups"])}"', f'TRUNK="{c.get("trunk", "trunk.tsv")}"',
                           f'CONV_FREQ="{c.get("conv_freq", "")}"', f'EXTRA_ARGS="{c["extra_args"]}"',
                           f'GAIN="{c["gain"]}"', END, ""])
        head = ["# Written by \"scanner setup\". Changes made here are lost: use the scanner command instead.", ""]
        if i == 0:
            head += [f'OP25_APPS="{APP}/src/op25/op25/gr-op25_repeater/apps"', 'SYSTEM="my"', f'WEB_PORT="{PORT}"',
                     f'SAMPLE_RATE="{2000000 if kind == "sdrplay" else 960000}"',
                     f'GAIN_MODE="{0 if kind == "sdrplay" else ""}"']
        head += [f'SDR_ARGS="{args[i]}"', f'PPM="{cfg["ppm"][i]}"', f'OP25_HTTP_PORT="{8080 + 2 * i}"',
                 f'UDP_PORT="{23456 + 10 * i}"']
        write(APP / conf, "\n".join(head) + "\n" + block)
    if count == 1:
        (APP / "sites" / "tuner2.conf").unlink(missing_ok=True)
    return cfg


# --------------------------------------------------------------------------- wizard
def ask(prompt, default=""):
    try:
        a = input(f"{prompt}{f' [{default}]' if default else ''}: ").strip()
    except EOFError:
        raise KeyboardInterrupt
    return a or default


def pick(prompt, options, default=None):
    for i, o in enumerate(options, 1):
        print(f"   {i}) {o}")
    while True:
        a = ask(prompt, str(default) if default else "")
        if a.isdigit() and 1 <= int(a) <= len(options):
            return int(a)
        print(f"   Type a number from 1 to {len(options)}.")


def title(text):
    print(f"\n\033[1;32m{text}\033[0m")


def odd_freqs(freqs):
    ok = ((136, 174), (380, 520), (762, 776), (851, 870), (935, 941))
    return [f for f in freqs if not any(a <= f <= b for a, b in ok)]


def ask_freqs(trunked, old=None):
    """(control, voice) in MHz."""
    if not trunked:
        while True:
            m, p = parse_freqs(ask("   Its frequency in MHz, like 155.5050", mhz(old["control"][0]) if old else ""))
            if m + p:
                return (m + p)[:1], []
            print("   That isn't a frequency. Type it with the decimal point, like 155.5050")
    print("   Type the CONTROL channel frequencies in MHz, with spaces between them.")
    print("   On RadioReference they are the ones in red and blue, or marked with a c.")
    print("   Example: 770.10625 770.35625")
    while True:
        marked, plain = parse_freqs(ask("   Control channels", " ".join(map(mhz, old["control"])) if old else ""))
        control = marked or plain
        voice = plain if marked else []
        if not control:
            print("   No frequency found there. Type them with the decimal point, like 770.10625")
            continue
        odd = odd_freqs(control)
        if odd and ask(f"   {', '.join(map(mhz, odd))} MHz is outside the usual P25 bands. Is it right? (y/n)").lower()[:1] != "y":
            continue
        break
    if voice:
        print(f"   Control: {', '.join(map(mhz, control))}   Talk: {', '.join(map(mhz, voice))}")
        return control, voice
    print()
    print("   Now the TALK (voice) frequencies: all the others listed for that site.")
    print("   You can skip this with Enter. The control channel tells the radio where each call is.")
    print("   They help \"scanner tune\" if the control channel has moved.")
    marked, plain = parse_freqs(ask("   Talk frequencies", " ".join(map(mhz, old.get("voice", []))) if old else ""))
    return control, [f for f in marked + plain if f not in control]


def read_until_done():
    lines = []
    while True:
        try:
            line = input()
        except EOFError:
            break
        if line.strip().lower() == "done":
            break
        lines.append(line)
    return "\n".join(lines)


def ask_talkgroups(name, old=None):
    """Rows, or None to leave them as they are."""
    options = ["Type or paste them here", "Read them from a file (such as RadioReference's CSV download)",
               "None: play every talkgroup on the system"]
    if old:
        options.append(f"Keep the {len(old)} there now")
    while True:
        how = pick("   Choose", options, len(options) if old else None)
        if how == 4:
            return None
        if how == 3:
            return []
        if how == 1:
            print("\n   One per line: the number, a space, then a name. Rows copied from RadioReference work too.")
            print("   To sort them under buttons, put a [Group name] line above each batch. Like this:")
            print("       [Fire]\n       1201 County Fire East\n       1202 County Fire West")
            print("   When you're finished, type  done  on its own line.\n")
            text = read_until_done()
        else:
            path = Path(ask("   File name").strip("'\"")).expanduser()
            try:
                text = path.read_text(encoding="utf-8-sig", errors="replace")
            except OSError as e:
                print(f"   Can't read that file ({e.strerror}). Type its whole path, like /home/pi/talkgroups.csv")
                continue
        rows, skipped, everything = parse_talkgroups(text, name)
        for line in skipped[:5]:
            print(f"   Skipped, no talkgroup number at the start: {line.strip()[:60]}")
        if len(skipped) > 5:
            print(f"   ... and {len(skipped) - 5} more")
        if everything:
            print("   65535 isn't a real talkgroup. Scanners use it to mean \"everything\". Choose that in the next question.")
        if not rows:
            print("   No talkgroups found there.")
            if everything:
                return []
            continue
        groups = list(dict.fromkeys(r["group"] for r in rows))
        print(f"   Got {len(rows)} talkgroup(s) in {len(groups)} group(s): {', '.join(groups[:8])}{' ...' if len(groups) > 8 else ''}")
        enc = [r for r in rows if encrypted(r)]
        if enc:
            print(f"   {len(enc)} of them are always encrypted. Nobody can listen to those, so they are skipped.")
        return rows


def edit_system(cfg, key=None):
    old = cfg["systems"].get(key)
    title(f"Change {old['name']}" if old else "Add a radio system")
    others = {s["name"].lower() for k, s in cfg["systems"].items() if k != key}
    while True:
        name = clean(ask("1. A short name for it, like County Fire", old["name"] if old else ""), 30)
        if name and name.lower() not in others:
            break
        print("   You already have one with that name." if name else "   It needs a name, with letters or numbers.")
    print("\n2. What kind is it?")
    kind = pick("   Choose", ["Trunked P25 system: a control channel plus talk channels (most cities, counties and states)",
                              "A single P25 channel that isn't trunked"], (1 if old["type"] == "trunked" else 2) if old else 1)
    trunked = kind == 1
    print("\n3. Frequencies")
    same = old if old and (old["type"] == "trunked") == trunked else None
    control, voice = ask_freqs(trunked, same)
    s = dict(same or {}, name=name, type="trunked" if trunked else "channel", control=control, voice=voice)
    s.pop("searching", None)
    rows = []
    if trunked:
        print("\n4. Talkgroups: who you want to hear")
        before = load_talkgroups(key, old) if same else []
        rows = ask_talkgroups(name, before)
        have = before if rows is None else rows
        if have:
            print("\n5. What should play?")
            s["play"] = "listed" if pick("   Choose", ["Only the talkgroups in my list",
                                                       "Everything, with mine cutting in first"],
                                         2 if s.get("play") == "all" else 1) == 1 else "all"
            print("   You can change this on the web page any time.")
        else:
            s["play"] = "all"
    key = key or make_key(name, cfg["systems"])
    cfg["systems"][key] = s
    if rows is not None:
        save_talkgroups(key, rows)
    save(cfg)
    print(f"\n   Saved {name}.")


def ask_receivers(cfg):
    """With two or more systems and two receivers plugged in, offer to use both."""
    if len(cfg["systems"]) < 2:
        cfg["receivers"] = 1
        return
    radios = [r for r in usb_radios() if r[0] == radio_type()]
    duo = any(m == "RSPduo" for _, m, _ in radios)
    if not duo and not (radio_type() == "rtl" and len(radios) > 1):
        cfg["receivers"] = 1
        return
    title("Two receivers")
    print("   Your RSPduo has two tuners, so it can follow two systems at once. Each tuner needs an antenna." if duo else
          "   There are two RTL-SDRs plugged in, so you can follow two systems at once.")
    cfg["receivers"] = 2 if ask("   Use both? (y/n)", "y" if cfg["receivers"] == 2 else "").lower()[:1] == "y" else 1


def wizard():
    cfg = load()
    print("\nStop any time with Ctrl+C. What you've saved is kept.")
    if not cfg["systems"]:
        print("You need the frequencies and talkgroups for your area. They're on radioreference.com:")
        print("find your county, open the trunked system, and look for the site (tower) nearest you.")
        edit_system(cfg)
        while ask("\nAdd another radio system? (y/n)", "n").lower()[:1] == "y":
            edit_system(cfg)
    else:
        while True:
            title("Your radio systems")
            keys = list(cfg["systems"])
            for k in keys:
                s = cfg["systems"][k]
                n = len(load_talkgroups(k, s))
                print(f"   - {s['name']}: {', '.join(map(mhz, s['control']))} MHz" +
                      (f", {n} talkgroups" if n else ", plays everything" if s["type"] == "trunked" else ""))
            print()
            a = pick("Choose", ["Finish and use these", "Add a system", "Change a system", "Remove a system"], 1)
            if a == 1:
                break
            if a == 2:
                edit_system(cfg)
                continue
            print()
            k = keys[pick("Which one", [cfg["systems"][k]["name"] for k in keys]) - 1]
            if a == 3:
                edit_system(cfg, k)
            elif len(keys) == 1:
                print("   That's the only one. Add another first, or change this one.")
            elif ask(f"   Remove {cfg['systems'][k]['name']} and its talkgroups? (y/n)").lower()[:1] == "y":
                del cfg["systems"][k]
                save(cfg)
                tg_file(k).unlink(missing_ok=True)
    ask_receivers(cfg)
    save(cfg)
    build()
    print("\nSettings written.")


# --------------------------------------------------------------------------- talking to the running scanner
def status():
    with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/api/status", timeout=5) as r:
        return json.load(r)


def restart():
    if os.environ.get("SCANNER_RESTART"):      # tests
        subprocess.run(os.environ["SCANNER_RESTART"], shell=True, check=True)
    else:
        subprocess.run(["scanner", "restart", "quiet"], check=True)


SETTLE, LISTEN = float(os.environ.get("SCANNER_SETTLE", 20)), float(os.environ.get("SCANNER_LISTEN", 20))


def measure(tuner, extra=0):
    """(control-channel messages per second, frequency error in Hz, site control frequency) after a restart."""
    time.sleep(SETTLE)
    rates, err, freq = [], None, None
    end = time.time() + LISTEN + extra
    while time.time() < end:
        try:
            st = status()
            site = st["sites"][tuner]
            rates.append(site.get("cc_rate") or 0 if site["connected"] else 0)
            raw = list(st["raw"].values())[tuner]
            upd = raw.get("trunk_update", {})
            rx = upd.get(str(upd.get("nac")), {}).get("rxchan")
            e = raw.get("change_freq", {}).get("error")
            if rates[-1] >= 1:
                freq, err = rx or freq, e if e is not None else err
                if extra and rates[-1] >= 5:
                    break
        except (OSError, ValueError, KeyError, IndexError):
            rates.append(0)
        time.sleep(min(2, LISTEN / 5))
    tail = rates[len(rates) // 2:]
    # The best reading, not the average: a call takes the radio off the control channel, and that isn't the setting's fault.
    return max(tail, default=0), err, freq


def verdict(rate):
    return "excellent" if rate >= 25 else "good" if rate >= 15 else "fair" if rate >= 5 else "weak" if rate >= 1 else "nothing"


def tune():
    cfg, kind = load(), radio_type()
    def interrupted(*_):
        raise KeyboardInterrupt
    for sig in (signal.SIGTERM, signal.SIGHUP):    # a dropped SSH connection must not leave a half-tried setting
        signal.signal(sig, interrupted)
    build()
    count = 2 if (APP / "sites" / "tuner2.conf").exists() else 1
    for t in range(count):
        key = current_system(APP / ["op25.conf", "sites/tuner2.conf"][t])
        s = cfg["systems"][key]
        title(f"Tuning {s['name']}")
        if s["type"] == "channel":
            print("   A single channel has no control channel to measure, so this can't tune it. Its gain is "
                  f"{s.get('gain') or DEFAULT_GAIN[kind]}.\n   To change it: scanner gain")
            continue
        print(f"   Trying {len(TRY_GAINS[kind])} gain settings, about {int(SETTLE + LISTEN)} seconds each. The sound stops while it does this.")
        original, original_ppm = json.loads(json.dumps(s)), list(cfg["ppm"])

        def attempt(label, extra=0):
            save(cfg)
            build()
            restart()
            rate, err, freq = measure(t, extra)
            print(f"   {label:<32} {rate:5.1f} messages/s  {verdict(rate)}", flush=True)
            return rate, err, freq

        def sweep():
            res = []
            for g in TRY_GAINS[kind]:
                s["gain"] = g
                res.append((*attempt(g), g))
            return max(res, key=lambda r: r[0])     # ties: the first, which is the most gain

        try:
            best = sweep()
            if best[0] < 1:
                print("   Nothing yet. Trying the other kind of control channel.")
                s["gain"], s["tdma_cc"] = TRY_GAINS[kind][1], not original.get("tdma_cc", False)
                if attempt("TDMA control " + ("on" if s["tdma_cc"] else "off"))[0] >= 1:
                    best = sweep()
                else:
                    s["tdma_cc"] = original.get("tdma_cc", False)
            if best[0] < 1 and s.get("voice"):
                print("   Still nothing. Looking for the control channel on your talk frequencies.")
                s["searching"] = s["voice"]
                rate, _, freq = attempt("All your frequencies", extra=7 * len(s["control"] + s["voice"]))
                s.pop("searching")
                if rate >= 1 and freq:
                    f = round(freq / 1e6, 6)
                    print(f"   Found it on {mhz(f)} MHz.")
                    s["control"] = [f] + [x for x in s["control"] if x != f]
                    s["voice"] = [x for x in s["voice"] if x != f]
                    original = json.loads(json.dumps(s))
                    best = sweep()
            if best[0] < 1:
                cfg["systems"][key] = original
                print("\n   Couldn't hear the control channel at any setting. Nothing was changed. Check, in this order:")
                print("     - the antenna: is it screwed on, near a window, and made for this band?")
                print("     - the frequencies: are they for the tower nearest you? (scanner setup)")
                print("     - the radio: scanner check")
                continue
            s["gain"] = best[3]
            # A steady frequency error of more than about 1.5 parts per million: correct for it.
            ppm = round((best[1] or 0) / s["control"][0])
            if abs(best[1] or 0) / s["control"][0] >= 1.5:
                was, results = cfg["ppm"][t], [(abs(best[1]), cfg["ppm"][t])]
                print(f"   The radio is off frequency by {abs(best[1]):.0f} Hz. Trying to correct it.")
                for p in (was + ppm, was - ppm):
                    cfg["ppm"][t] = p
                    rate, err, _ = attempt(f"Correction {p} ppm")
                    # Go by the error. The rate only shows that it still hears the site: it also drops during calls.
                    if rate >= min(5, best[0] / 2) and err is not None:
                        results.append((abs(err), p))
                cfg["ppm"][t] = min(results)[1]
            print(f"\n   Best: gain {best[3]}, correction {cfg['ppm'][t]} ppm: {best[0]:.0f} messages/s, {verdict(best[0])}. Saved.")
            if best[0] < 15:
                print("   A better antenna, or moving it higher or to a window, helps more than any setting.")
        except KeyboardInterrupt:
            cfg["systems"][key], cfg["ppm"] = original, original_ppm
            raise
        finally:
            cfg["systems"][key].pop("searching", None)
            save(cfg)
            build()
            try:
                print("   Starting it with the saved settings.", flush=True)
            except OSError:
                pass
            restart()


def set_value(what, value):
    cfg, kind = load(), radio_type()
    if what == "ppm":
        parts = value.replace(",", " ").split()
        if not parts or len(parts) > 2 or not all(re.fullmatch(r"-?\d{1,3}(\.\d+)?", p) for p in parts):
            raise Problem("Give a number, like: scanner ppm -2   (two numbers if you have two receivers)")
        cfg["ppm"] = [float(p) if "." in p else int(p) for p in (parts * 2)[:2]]
    else:
        key = current_system(APP / "op25.conf")
        if key not in cfg["systems"]:
            raise Problem("Run this first: scanner setup")
        value = value.replace(" ", "").upper()
        if kind == "rtl" and value.isdigit():
            value = "LNA:" + value
        if not re.fullmatch(r"LNA:\d{1,2}" if kind == "rtl" else r"IFGR:[2-5]\d,RFGR:\d{1,2}", value):
            raise Problem("Example: scanner gain 36   (0 to 49, higher is more)" if kind == "rtl" else
                          "Example: scanner gain IFGR:40,RFGR:4   (IFGR 20 to 59, and lower is more gain)")
        cfg["systems"][key]["gain"] = value
        print(f"Gain for {cfg['systems'][key]['name']} is now {value}")
    save(cfg)
    build()


# --------------------------------------------------------------------------- check
def check():
    bad = 0

    def ok(text):
        print(f"  \033[32mOK\033[0m   {text}")

    def no(text, fix):
        nonlocal bad
        bad += 1
        print(f"  \033[31mNO\033[0m   {text}\n       {fix}")

    kind = radio_type()
    kinds = {"rtl": "RTL-SDR", "sdrplay": "SDRplay"}
    radios = [r for r in usb_radios() if r[0] == kind]
    if radios:
        ok(f"Radio plugged in: {', '.join(m for _, m, _ in radios)}")
    else:
        no(f"No {kinds[kind]} found on USB", "Unplug it, wait 5 seconds, plug it back in. Try another USB port, straight into the computer.")
    try:
        cfg = load()
    except Problem as e:
        no("Can't read your settings", str(e))
        return 1
    if not cfg["systems"] or not (APP / "op25.conf").exists():
        no("No radio systems set up yet", "Run: scanner setup")
        return 1
    ok(f"Radio systems: {', '.join(s['name'] for s in cfg['systems'].values())}")

    active = lambda unit: subprocess.run(["systemctl", "is-active", "-q", unit]).returncode == 0
    if kind == "sdrplay":
        if active("sdrplay"):
            ok("SDRplay's service is running")
        else:
            no("SDRplay's service isn't running", "Run: sudo systemctl restart sdrplay    then: scanner restart")
    if active("scanner-web"):
        ok("The web page is running")
    else:
        no("The web page isn't running", "Run: scanner restart    If it still isn't, see why with: scanner logs")
        return 1
    st = None
    for _ in range(20):         # give a scanner that was just started a chance
        try:
            st = status()
            if all(s["connected"] and (s.get("cc_rate") or 0) >= 5 for s in st["sites"]):
                break
        except (OSError, ValueError):
            pass
        time.sleep(2)
    if not st:
        no("The web page doesn't answer", "Run: scanner restart    If it still doesn't, see why with: scanner logs")
        return 1
    for i, (name, site) in enumerate(zip(st["raw"], st["sites"])):
        log = APP / "logs" / ("op25-stderr.log" if i == 0 else "op25-tuner2-stderr.log")
        text = log.read_text(errors="replace")[-20000:] if log.exists() else ""
        if not site["connected"]:
            hint = "Run: scanner restart    wait a minute, then: scanner check"
            if re.search(r"usb_claim_interface|Failed to open rtlsdr|Resource busy", text):
                hint = "Something else has the radio. Close other radio programs. If you just installed, reboot: sudo reboot"
            elif re.search(r"No supported devices|no matching device|no available RSP|Wrong rtlsdr", text, re.I):
                hint = "It can't open the radio. Unplug it for 5 seconds, plug it back in, wait a minute, then: scanner check"
            no(f"{name}: OP25 isn't running", hint)
            continue
        ok(f"{name}: OP25 is running")
        key = current_system(APP / ["op25.conf", "sites/tuner2.conf"][i])
        s = cfg["systems"].get(key, {})
        rate = site.get("cc_rate") or 0
        if s.get("type") == "channel":
            ok(f"{name}: a single channel, so there's no signal reading until someone talks")
        elif rate >= 5:
            ok(f"{name}: hearing the control channel, {rate:.0f} messages a second ({verdict(rate)})")
        elif rate >= 1:
            no(f"{name}: the signal is weak, {rate:.0f} messages a second (15 or more is good)",
               "Run: scanner tune    and try the antenna higher or by a window.")
        else:
            no(f"{name}: can't hear the control channel ({', '.join(map(mhz, s.get('control', [])))} MHz)",
               "Run: scanner tune    It tries every setting and tells you what to look at.")
    return 1 if bad else 0


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "wizard"
    try:
        if cmd == "wizard":
            wizard()
        elif cmd == "build":
            cfg = build()
            print("    " + "\n    ".join(f"{s['name']}: {len(load_talkgroups(k, s)) or 'all'} talkgroup(s)" for k, s in
                                         cfg["systems"].items() if s["type"] == "trunked"))
        elif cmd == "tune":
            tune()
        elif cmd in ("gain", "ppm"):
            set_value(cmd, " ".join(sys.argv[2:]))
        elif cmd == "plugged":
            sys.exit(0 if any(r[0] == radio_type() for r in usb_radios()) else 1)
        elif cmd == "check":
            sys.exit(check())
        else:
            sys.exit(f"unknown command {cmd}")
    except Problem as e:
        sys.exit(f"\n{e}")
    except KeyboardInterrupt:
        sys.exit("\nStopped.")


if __name__ == "__main__":
    main()
