"""
"Sites & talkgroups" page: a read-only list of every site this box can tune and its talkgroups.

Read fresh from the box's own files on every request, so it never needs updating by hand:
  choices.json (which sites exist), each trunk file (frequencies, NAC) and the tags / whitelist / blacklist
  files it names, talkgroups.csv (groups), and the panel's own live state (tuners, "Listen to", on/off switches).
known_talkgroups.csv (system,tgid,name) only adds talkgroups to show as "listed, not played". Nothing else reads it.
"""
import csv


def _read(path):
    try:
        return path.read_text(encoding="utf-8-sig")
    except OSError:
        return ""


def _ranges(path):
    """Whitelist/blacklist file, read the way OP25 does: one talkgroup, or "first<TAB>last", per line."""
    out = []
    for line in _read(path).splitlines():
        try:
            v = [int(x) for x in line.split("\t", 1)]
        except ValueError:
            continue
        out.append((v[0], max(v)))
    return out


def _tags(path):
    out = {}
    for line in _read(path).splitlines():
        v = line.split("\t")
        if len(v) > 1 and v[0].strip().isdigit():
            out[int(v[0])] = v[1].strip()
    return out


def _known(path):
    out = {}
    for r in csv.DictReader(_read(path).splitlines()):
        if (r.get("tgid") or "").strip().isdigit():
            out.setdefault(r.get("system"), {})[int(r["tgid"])] = r.get("name") or ""
    return out


def _mhz(f):
    f = float(f)
    return "%.5f" % (f / 1e6 if f > 1e5 else f)


def build(system_dir, switcher, catalog):
    known = _known(system_dir / "known_talkgroups.csv")
    sites = []
    for key, s in switcher.systems.items():
        out = {"key": key, "name": s["label"], "tuner": None, "receiving": False, "nac": "", "freqs": [],
               "conventional": bool(s.get("conv_freq")), "problem": "", "talkgroups": []}
        sites.append(out)
        gate = None
        if key in switcher.current:
            i = switcher.current.index(key)
            out["tuner"] = switcher.tuners[i]["name"]
            out["receiving"] = bool(switcher.sites[i].link.state["connected"])
            gate = switcher.sites[i].gate
        if out["conventional"]:
            out["freqs"] = [_mhz(s["conv_freq"])]
            out["group_on"] = gate is None or not gate.selected or gate.only_category in gate.selected
            continue

        rows = list(csv.reader(_read(system_dir / s.get("trunk", "trunk.tsv")).splitlines(), delimiter="\t"))
        if len(rows) < 2:
            out["problem"] = "Can't read this site's settings file."
            continue
        t = dict(zip(rows[0], rows[1]))
        out["name"] = t.get("Sysname") or out["name"]
        out["nac"] = t.get("NAC", "")
        out["freqs"] = [_mhz(f) for f in t.get("Control Channel List", "").split(",") if f.strip()]
        files = {k: system_dir / t[k] for k in ("TGID Tags File", "Whitelist", "Blacklist") if t.get(k)}
        tags = _tags(files["TGID Tags File"]) if "TGID Tags File" in files else {}
        white = _ranges(files["Whitelist"]) if "Whitelist" in files else []
        black = _ranges(files["Blacklist"]) if "Blacklist" in files else []
        out["plays_all"] = not white
        out["switch"] = None
        if s.get("all_switch"):
            out["switch"] = {"label": s["all_switch"]["label"], "on": switcher.toggles.get(key, True)}

        names, group = dict(known.get(key, {})), {}
        for tg in [a for a, b in white if a == b]:
            names[tg] = tags.get(tg) or names.get(tg, "")
        for g in s["groups"]:
            for tg, tag in catalog.members.get(g, {}).items():
                names[tg], group[tg] = tags.get(tg) or tag, g
        for tg in sorted(names):
            # Same rule as OP25: a whitelist decides on its own; without one, everything but the blacklist plays.
            passes = any(a <= tg <= b for a, b in white) if white else not any(a <= tg <= b for a, b in black)
            if not passes:
                state = "listed"
            elif gate is not None and not gate.allowed(tg):
                state = "group_off"
            else:
                state = "plays"
            out["talkgroups"].append({"tgid": tg, "name": names[tg], "group": group.get(tg, ""),
                                      "state": state})
    return {"busy": switcher.busy, "sites": sites}
