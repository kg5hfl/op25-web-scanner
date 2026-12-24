"""
System switch: lets the panel choose which radio system each tuner follows.

The choices are in systems/<name>/choices.json. A switch rewrites the marked block in each tuner's conf
file (so it survives a reboot), then stops the decoders, and systemd starts them again. On an SDRplay RSPduo
only tuner 1 is told to stop: its start-op25.sh closes tuner 2 first and then itself. Stopping tuner 2 on its
own there jams the SDRplay service.
"""
import asyncio
import json
import logging
import os
import re
import signal
import time
from pathlib import Path

log = logging.getLogger("scanner")
BEGIN = "# >>> system switch (written by the panel; choices are in systems/*/choices.json)"
END = "# <<< system switch"
BLOCK = re.compile(re.escape(BEGIN) + r"\n.*?" + re.escape(END) + r"\n", re.S)


class SwitchError(Exception):
    """A switch that was refused; the text is shown on the phone."""


class Switcher:
    TIMEOUT = 120  # seconds to wait for both tuners before saying one has no signal

    def __init__(self, app_dir, system_dir, sites, catalog):
        self.app, self.sites, self.catalog = Path(app_dir), sites, catalog
        self.base_categories = list(catalog.categories)
        self.remember_file = Path(system_dir) / "switch_groups.json"
        cfg = json.loads((Path(system_dir) / "choices.json").read_text(encoding="utf-8"))
        self.tuners, self.systems = cfg["tuners"], cfg["systems"]
        if len(self.tuners) != len(sites):
            raise ValueError("choices.json lists %d tuners, but %d are set up" % (len(self.tuners), len(sites)))
        self.current = [self._read(t) for t in self.tuners]
        # Systems with an "all_switch" can play every talkgroup (On) or only their dispatch list (Off). OP25 reads
        # the "whitelist" file: On leaves it empty (= everything), Off copies the "dispatch" list into it.
        # Systems with "play_all" always play everything.
        self.dir = Path(system_dir)
        self.toggle_file = Path(system_dir) / "toggles.json"
        try:
            saved = json.loads(self.toggle_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            saved = {}
        self.toggles = {k: bool(saved.get(k, True)) for k, s in self.systems.items() if s.get("all_switch")}
        for k in self.toggles:
            self._write_whitelist(k)
        self.busy, self.note, self.station = False, "", None
        self._task = None
        self._apply_names()

    def _write_whitelist(self, key):
        a = self.systems[key]["all_switch"]
        text = ("# every talkgroup (written by the panel switch)\n" if self.toggles[key]
                else (self.dir / a["dispatch"]).read_text(encoding="utf-8"))
        if not self.toggles[key] and not re.search(r"^\d", text, re.M):
            raise SwitchError(f"{a['dispatch']} lists no talkgroups")   # empty would mean "play everything"
        path = self.dir / a["whitelist"]
        if path.read_text(encoding="utf-8") != text:
            self._replace(path, text)

    # ---- conf files
    def _read(self, tuner):
        m = re.search(r'^TUNER_SYSTEM="([\w-]+)"', (self.app / tuner["conf"]).read_text(encoding="utf-8"), re.M)
        if not m or m.group(1) not in self.systems:
            raise ValueError("%s has no usable TUNER_SYSTEM line" % tuner["conf"])
        return m.group(1)

    def block(self, key):
        s = self.systems[key]
        return "\n".join([BEGIN, f'TUNER_SYSTEM="{key}"', f'SITE_NAME="{s["name"]}"',
                          f'SITE_GROUPS="{",".join(s["groups"])}"', f'TRUNK="{s.get("trunk", "trunk.tsv")}"',
                          f'CONV_FREQ="{s.get("conv_freq", "")}"', f'EXTRA_ARGS="{s.get("extra_args", "")}"',
                          f'GAIN="{s["gain"]}"', END, ""])

    @staticmethod
    def _replace(path, text):
        tmp = path.with_name(path.name + ".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, path.stat().st_mode & 0o777)
        os.replace(tmp, path)

    def _write_confs(self, keys):
        paths = [self.app / t["conf"] for t in self.tuners]
        old = [p.read_text(encoding="utf-8") for p in paths]
        new = []
        for p, text, key in zip(paths, old, keys):
            text, n = BLOCK.subn(lambda m: self.block(key), text)
            if n != 1:
                raise SwitchError(f"{p.name} was edited by hand and has no system switch section")
            new.append(text)
        try:
            for p, text in zip(paths, new):
                self._replace(p, text)
        except OSError:
            for p, text in zip(paths, old):
                self._replace(p, text)
            raise

    # ---- decoders
    def _tuner1_pid(self):
        """The running start-op25.sh of tuner 1 (the parent of its rx.py), or None."""
        try:
            rx = int((self.app / "logs" / "rx-main.pid").read_text())
            if b"rx.py" not in Path(f"/proc/{rx}/cmdline").read_bytes():
                return None
            pid = int(re.search(r"^PPid:\s*(\d+)", Path(f"/proc/{rx}/status").read_text(), re.M).group(1))
            cmd = Path(f"/proc/{pid}/cmdline").read_bytes()
            return pid if b"start-op25.sh" in cmd and b"--site" not in cmd else None
        except (OSError, ValueError, AttributeError):
            return None

    def _separate_pids(self):
        """start-op25.sh of the other receivers, except an RSPduo's second tuner, which follows tuner 1."""
        pids = []
        for t in self.tuners[1:]:
            conf = self.app / t["conf"]
            if "mode=SL" in conf.read_text(encoding="utf-8"):
                continue
            try:
                pid = int((self.app / "logs" / f"op25-{conf.stem}.pid").read_text())
                if b"start-op25.sh" in Path(f"/proc/{pid}/cmdline").read_bytes():
                    pids.append(pid)
            except (OSError, ValueError):
                pass   # not running: it reads the new settings when it starts
        return pids

    @staticmethod
    def _age(pid):
        start = int(Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[19]) / os.sysconf("SC_CLK_TCK")
        return float(Path("/proc/uptime").read_text().split()[0]) - start

    # ---- the switch
    def check(self, keys):
        if self.busy:
            raise SwitchError("A switch is already in progress")
        if not isinstance(keys, list) or len(keys) != len(self.tuners):
            raise SwitchError("Pick a system for each tuner")
        for t, k in zip(self.tuners, keys):
            if k not in t["options"]:
                raise SwitchError(f"{t['name']} can't be set to that system")
        if len(set(keys)) != len(keys):
            raise SwitchError("Two receivers can't be on the same system")
        if keys == self.current:
            raise SwitchError("Already on that")

    def switch(self, keys):
        self.check(keys)
        pid = self._tuner1_pid()
        # While the radio is starting, tuner 2 may be about to open: leave it alone until it settles.
        if pid is None or (self._age(pid) < 45 and not all(s.link.state["connected"] for s in self.sites)):
            raise SwitchError("The radio is still starting up. Try again in a minute")
        self._write_confs(keys)
        os.kill(pid, signal.SIGTERM)
        for other in self._separate_pids():
            os.kill(other, signal.SIGTERM)
        log.info("switching systems: %s -> %s (restarting tuner 1, pid %d)", self.current, keys, pid)
        selected = self._selection(keys)
        self.current, self.busy, self.note = list(keys), True, ""
        self._apply_names()
        for i, s in enumerate(self.sites):
            s.gate.set_groups(selected, save=i == 0)
        self._task = asyncio.create_task(self._wait())
        self.announce()

    def toggle(self, key, on):
        """Every talkgroup (on) or only the dispatch list (off). Saved; OP25 rereads its list, nothing restarts."""
        if key not in self.toggles:
            raise SwitchError("Unknown switch")
        was, self.toggles[key] = self.toggles[key], on
        try:
            self._write_whitelist(key)
        except Exception:
            self.toggles[key] = was
            raise
        tmp = self.toggle_file.with_name(self.toggle_file.name + ".tmp")
        tmp.write_text(json.dumps(self.toggles), encoding="utf-8")
        os.replace(tmp, self.toggle_file)
        log.info("%s: %s", self.systems[key]["all_switch"]["label"], "on" if on else "off")
        for site, cur in zip(self.sites, self.current):
            if cur == key:
                site.gate.set_play_all(on)
        self.announce()

    def _selection(self, keys):
        """The "Listen to" choice after the switch. "All" stays "All". Otherwise a system that comes in gets
        its groups turned on (the same ones as when it was last tuned), or it would play nothing."""
        now = list(self.sites[0].gate.selected)
        if not now:
            return []
        try:
            remember = json.loads(self.remember_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            remember = {}
        for k in self.current:
            groups = self.systems[k]["groups"]
            remember[groups[0]] = [g for g in now if g in groups]
        try:
            self.remember_file.write_text(json.dumps(remember), encoding="utf-8")
        except OSError as e:
            log.warning("couldn't save %s: %s", self.remember_file, e)
        tuned_before = {g for k in self.current for g in self.systems[k]["groups"]}
        keep = []
        for k in keys:
            groups = self.systems[k]["groups"]
            if groups[0] in tuned_before:
                keep += [g for g in now if g in groups]
            else:
                keep += remember.get(groups[0]) or groups
        return keep

    def _apply_names(self):
        """Point the panel's sites, group buttons and filters at the current systems."""
        tuned = []
        for site, key in zip(self.sites, self.current):
            s = self.systems[key]
            site.name, site.categories = s["name"], set(s["groups"])
            site.gate.only_category = s["groups"][0] if len(s["groups"]) == 1 else None
            site.gate.conventional = bool(s.get("conv_freq"))
            gate = site.gate
            gate.groups, gate.heard = list(s["groups"]), {}
            gate.play_all = self.toggles.get(key, bool(s.get("play_all")))
            tuned += s["groups"]
        self.catalog.categories[:] = self.base_categories + [g for g in tuned if g not in self.base_categories]
        self.catalog.uncounted = {g for s in self.systems.values() if s.get("play_all") for g in s["groups"]}
        self.off = [c for c in self.catalog.categories if c not in tuned]
        if self.station:
            self.station.off = list(self.off)

    async def _wait(self):
        """Busy until each tuner has gone away and come back with a signal (or TIMEOUT)."""
        end, gone, missing = time.monotonic() + self.TIMEOUT, set(), []
        try:
            while time.monotonic() < end:
                await asyncio.sleep(0.5)
                missing = []
                for i, s in enumerate(self.sites):
                    st = s.link.state
                    if not st["connected"]:
                        gone.add(i)
                    ok = i in gone and st["connected"] and (s.gate.conventional or (st["cc_rate"] or 0) >= 1)
                    if not ok:
                        missing.append(s.name)
                if not missing:
                    break
        finally:
            self.busy = False
            self.note = ("No signal yet on " + " and ".join(missing) +
                         ". Give it a minute, or switch back.") if missing else ""
            log.info("switch finished: %s", self.note or "all tuners receiving")
            self.announce()

    # ---- phone
    def msg(self):
        return {"type": "systems", "busy": self.busy, "note": self.note,
                "toggles": [{"key": k, "tag": self.systems[k]["all_switch"]["label"], "on": on, "tuned": k in self.current,
                             "hint": self.systems[k]["all_switch"]["on_hint" if on else "off_hint"]}
                            for k, on in self.toggles.items()],
                "tuners": [{"name": t["name"], "current": c,
                            "options": [{"key": k, "label": self.systems[k]["label"]} for k in t["options"]]}
                           for t, c in zip(self.tuners, self.current)]}

    def announce(self):
        if self.station:
            self.station.send_all(json.dumps(self.station.groups_msg()))
            self.station.send_all(json.dumps(self.msg()))
            self.station.broadcast()
