#!/usr/bin/env python3
"""
op25-web-scanner: a phone-friendly web GUI with live audio for OP25 (boatbod fork).

How it works
  OP25 rx.py / multi_rx.py  --UDP PCM (s16le, 8 kHz)-->  Gate  -->  phones (WebSocket / HTTP WAV)
  OP25 HTTP terminal (-l http:127.0.0.1:8080)  <--JSON poll/commands--  this server

The Gate implements "Listen to" groups: it only passes audio for talkgroups whose category
(from systems/<name>/talkgroups.csv) is selected, and tells OP25 to skip everything else.

Run OP25 WITHOUT -U (the built-in UDP player) so this server can bind the audio port.

Usage:
  python3 server.py                      # defaults: web on :8000, OP25 terminal at 127.0.0.1:8080
  python3 server.py --demo               # no radio needed: fake calls + test tones
"""
import argparse
import array
import asyncio
import csv
import hashlib
import ipaddress
import json
import logging
import math
import os
import random
import signal
import struct
import time
from pathlib import Path

from aiohttp import ClientSession, ClientTimeout, WSMsgType, web

import sites_page
from switcher import SwitchError, Switcher

SAMPLE_RATE = 8000
BYTES_PER_SEC = SAMPLE_RATE * 2  # mono s16le
HERE = Path(__file__).resolve().parent
STATIC_DIR = HERE / "static"
log = logging.getLogger("scanner")


# --------------------------------------------------------------------------- talkgroup catalog
class Catalog:
    """Talkgroup names and groups (categories) from systems/<name>/talkgroups.csv."""

    def __init__(self, system_dir):
        self.dir = Path(system_dir) if system_dir else None
        self.tgs = {}          # tgid -> {"tag", "category", "mode"}
        self.categories = []   # in file order
        self.members = {}      # category -> {tgid: tag}; two systems can both use one tgid (65535 = all call)
        self.uncounted = set()  # groups that play every talkgroup, listed here or not (no count on the button)
        self.system_name = ""
        if not self.dir:
            return
        f = self.dir / "talkgroups.csv"
        if f.exists():
            for r in csv.DictReader(open(f, encoding="utf-8")):
                cat = (r.get("category") or "Other").strip()
                self.tgs[int(r["tgid"])] = {"tag": r.get("alpha_tag", ""), "category": cat, "mode": r.get("mode", "")}
                self.members.setdefault(cat, {})[int(r["tgid"])] = r.get("alpha_tag", "")
                if cat not in self.categories:
                    self.categories.append(cat)
        trunk = self.dir / "trunk.tsv"
        if trunk.exists():
            lines = trunk.read_text(encoding="utf-8").splitlines()
            if len(lines) > 1:
                self.system_name = lines[1].split("\t")[0].strip('"')

    @staticmethod
    def find_default():
        for f in sorted((HERE / "systems").glob("*/talkgroups.csv")):
            return f.parent
        return None

    def category(self, tgid):
        t = self.tgs.get(int(tgid)) if tgid else None
        return t["category"] if t else None

    def tag(self, tgid):
        t = self.tgs.get(int(tgid)) if tgid else None
        return t["tag"] if t else ""

    def group_counts(self):
        return [{"name": c, "count": None if c in self.uncounted else len(self.members.get(c, ())) or None}
                for c in self.categories]


# --------------------------------------------------------------------------- audio fan-out
class AudioHub:
    """Fans PCM chunks out to every connected listener (each gets its own small queue)."""

    def __init__(self):
        self.listeners = set()

    def subscribe(self):
        q = asyncio.Queue(maxsize=100)
        self.listeners.add(q)
        return q

    def unsubscribe(self, q):
        self.listeners.discard(q)

    def publish(self, pcm: bytes):
        for q in self.listeners:
            if q.full():  # slow client: drop oldest so latency can't grow without bound
                try:
                    q.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            q.put_nowait(pcm)


class Gate:
    """
    Passes audio only for talkgroups in the selected groups ("Listen to").

    Audio packets don't say which talkgroup they belong to, so at the start of each call
    (first audio after a gap or an OP25 end-of-call flag) audio is held back until a status
    poll that started *after* that audio arrived tells us the talkgroup. Wanted calls are then
    released (about half a second late); unwanted ones are dropped and OP25 is told to skip.
    With no groups selected the gate is wide open and adds no delay.
    """

    GAP = 0.8                       # seconds of silence that mark a new call
    MAX_BUFFER = BYTES_PER_SEC * 3  # hold at most 3 s while waiting for the talkgroup

    def __init__(self, catalog: Catalog, settings_file: Path):
        self.catalog, self.settings_file = catalog, settings_file
        self.link = None
        self.publish = lambda pcm: None   # where released audio goes (Floor.port), set by Site
        self.on_end = lambda: None
        self.selected = []
        self.only_category = None   # set when this tuner carries one group (see category())
        self.conventional = False   # one fixed frequency (no talkgroups): all of it is only_category
        self.groups = None          # the groups of the system this tuner is on (set by the system switch)
        self.play_all = False       # every talkgroup on this system plays, listed or not
        self.heard = {}             # tgid -> when this tuner last had it (sends Hold to the right tuner)
        self.mode = "open"          # open | closed | pending
        self.buf, self.buf_bytes = [], 0
        self.first_audio = self.last_audio = 0.0
        self.last_skip = (None, 0.0)
        try:
            saved = json.loads(settings_file.read_text(encoding="utf-8")).get("groups", [])
            self.selected = [g for g in saved if g in catalog.categories]
        except (OSError, ValueError):
            pass

    @property
    def filtering(self):
        return bool(self.selected)

    def allowed(self, tgid, hold=None):
        if not self.selected:
            return True
        if self.play_all and any(g in self.selected for g in self.groups or ()):
            return True
        if hold and tgid == hold:  # a held talkgroup always plays
            return True
        return self.category(tgid) in self.selected

    def category(self, tgid):
        if not tgid:
            return None
        if self.groups is not None:  # look only at this system: another one can use the same number
            return next((g for g in self.groups if int(tgid) in self.catalog.members.get(g, ())), self.only_category)
        listed = self.catalog.members.get(self.only_category)
        if listed:  # this tuner's one group has a talkgroup list: only those belong to it
            return self.only_category if int(tgid) in listed else None
        return self.catalog.category(tgid) or self.only_category

    # ---- audio path
    def feed(self, pcm: bytes):
        now = time.monotonic()
        if not self.filtering:
            self.last_audio = now
            self.publish(pcm)
            return
        if self.conventional:
            self.last_audio = now
            if self.only_category in self.selected:
                self.publish(pcm)
            return
        if now - self.last_audio > self.GAP and self.mode != "pending":
            self.mode, self.buf, self.buf_bytes, self.first_audio = "pending", [], 0, now
            self.link.request_poll()
        self.last_audio = now
        if self.mode == "open":
            self.publish(pcm)
        elif self.mode == "pending":
            self.buf.append(pcm)
            self.buf_bytes += len(pcm)
            while self.buf_bytes > self.MAX_BUFFER:
                self.buf_bytes -= len(self.buf.pop(0))

    def end_of_call(self):
        self.last_audio = 0.0  # next audio starts a new call
        self.on_end()

    # ---- status path (called after every OP25 status update; `started` = when that poll began)
    def on_status(self, st, started):
        if st.get("tgid"):
            self.heard[st["tgid"]] = time.monotonic()
        if not self.filtering or self.conventional:
            return
        tgid, hold = st.get("tgid"), st.get("hold")
        if self.mode == "pending":
            if started < self.first_audio or not tgid:
                return  # status is older than this call's audio: keep waiting
            if self.allowed(tgid, hold):
                for chunk in self.buf:
                    self.publish(chunk)
                self.mode = "open"
            else:
                self.mode = "closed"
                self._skip(tgid)
            self.buf, self.buf_bytes = [], 0
        elif tgid:
            if self.allowed(tgid, hold):
                self.mode = "open"
            else:
                self.mode = "closed"
                self._skip(tgid)

    def _skip(self, tgid):
        last_tg, last_t = self.last_skip
        if last_tg == tgid and time.monotonic() - last_t < 3:
            return
        self.last_skip = (tgid, time.monotonic())
        log.info("skipping TG %s (%s): not in selected groups", tgid, self.category(tgid) or "unlisted")
        asyncio.create_task(self.link.command("skip", 0))

    # ---- selection
    def set_groups(self, groups, save=True):
        self.selected = [g for g in self.catalog.categories if g in set(groups)]
        if save:
            try:
                self.settings_file.write_text(json.dumps({"groups": self.selected}), encoding="utf-8")
            except OSError as e:
                log.warning("couldn't save group selection: %s", e)
            log.info("listening to: %s", ", ".join(self.selected) or "all groups")
        self._recheck()

    def set_play_all(self, on):
        """Every talkgroup, or just the listed ones, starting now (the whitelist file is already changed)."""
        self.play_all = on
        self._recheck()
        asyncio.create_task(self._reload())

    async def _reload(self):
        """OP25 rereads its whitelist file (this also ends a hold and clears lockouts)."""
        try:
            await self.link.command("reload")
            self.link.state["hold"] = None
        except Exception as e:  # not running: it reads the file when it starts
            log.info("whitelist reload not sent: %s", e)

    def _recheck(self):
        st = self.link.state
        if not self.filtering:
            for chunk in self.buf:
                self.publish(chunk)
            self.mode, self.buf, self.buf_bytes = "open", [], 0
        elif st.get("tgid"):
            self.mode = "pending"
            self.first_audio = 0.0
            self.on_status(st, time.monotonic())

    def groups_msg(self):
        return {"type": "groups", "all": self.catalog.group_counts(), "on": self.selected}

    def decorate(self, st):
        tgid = st.get("tgid")
        if self.groups is None:
            own = self.catalog.members.get(self.only_category, {}).get(tgid) or self.catalog.tag(tgid)
        else:
            own = next((m[tgid] for m in (self.catalog.members.get(g, {}) for g in self.groups) if tgid in m), "")
        return {"tag": st.get("tag") or own,
                "category": self.category(tgid),
                "muted": bool(tgid) and not self.allowed(tgid, st.get("hold"))}


class UdpAudio(asyncio.DatagramProtocol):
    """Receives OP25's UDP audio. 2-byte packets are OP25 control flags (e.g. end-of-call drain)."""

    def __init__(self, gate: Gate):
        self.gate = gate

    def datagram_received(self, data, addr):
        if len(data) <= 2:
            self.gate.end_of_call()
            return
        if len(data) % 2:
            data = data[:-1]
        self.gate.feed(data)


# --------------------------------------------------------------------------- OP25 status / control
class Op25Link:
    """Polls OP25's HTTP terminal and normalises the various JSON message types it emits."""

    def __init__(self, url: str, poll_interval: float):
        self.url = url
        self.poll_interval = poll_interval
        self.state = {"connected": False, "freq": None, "tgid": None, "tag": "", "srcaddr": None,
                      "srctag": "", "system": "", "nac": None, "encrypted": False, "hold": None,
                      "error": None, "msgqid": 0, "updated": 0, "cc_rate": None}
        self.raw = {}
        self._tsbk_hist = []  # (time, OP25's running count of decoded control-channel messages)
        self.subscribers = set()
        self.status_hooks = []   # callables(state, poll_started_monotonic)
        self.decorate = None     # callable(state) -> extra fields for the phone
        self.on_change = None    # set by Station: called instead of broadcasting this link's own status
        self.session = None
        self._poll_now = None

    async def start(self):
        self.session = ClientSession(timeout=ClientTimeout(total=3))
        self._poll_now = asyncio.Event()
        asyncio.create_task(self._poll_loop())

    def request_poll(self):
        if self._poll_now:
            self._poll_now.set()

    async def command(self, cmd: str, arg1: int = 0, arg2: int = None):
        if arg2 is None:
            arg2 = int(self.state.get("msgqid") or 0)
        if cmd == "hold" and int(arg1) > 0 and int(arg1) == self.state.get("hold"):
            arg1 = 0  # holding the talkgroup that's already held means "release" (OP25 would no-op)
        msgs = await self._post([{"command": cmd, "arg1": int(arg1), "arg2": int(arg2)}])
        if cmd == "hold":
            # OP25 never reports its hold state, so mirror trunking.update_state(): a tgid > 0 sets
            # a hold on that tgid; 0 releases an active hold, or holds the current talkgroup.
            s = self.state
            if int(arg1) > 0:
                s["hold"] = int(arg1)
            elif s.get("hold"):
                s["hold"] = None
            elif s.get("tgid"):
                s["hold"] = s["tgid"]
            self._broadcast()
        return msgs

    async def _post(self, payload):
        started = time.monotonic()
        async with self.session.post(self.url, data=json.dumps(payload),
                                     headers={"Content-Type": "application/json"}) as r:
            text = await r.text()
        msgs = json.loads(text) if text.strip() else []
        self._ingest(msgs)
        self.state["connected"] = True
        self._notify(started)
        return msgs

    async def _poll_loop(self):
        while True:
            self._poll_now.clear()
            try:
                await self._post([{"command": "update", "arg1": 0, "arg2": 0}])
            except Exception as e:  # OP25 not up yet, or restarted
                if self.state["connected"]:
                    log.warning("lost OP25 terminal at %s: %s", self.url, e)
                self.state["connected"] = False
                # A restarted OP25 has forgotten any hold, and may come back on another tower.
                self.state.update(hold=None, cc_rate=None, system="", tgid=None, tag="", srcaddr=None, srctag="")
                self._broadcast()
            try:
                await asyncio.wait_for(self._poll_now.wait(), self.poll_interval)
            except asyncio.TimeoutError:
                pass

    def _ingest(self, msgs):
        if isinstance(msgs, dict):
            msgs = [msgs]
        s = self.state
        for m in msgs or []:
            t = m.get("json_type")
            if not t:
                continue
            self.raw[t] = m
            if t == "change_freq":  # rx.py
                self._take(m)
            elif t == "channel_update":  # multi_rx.py
                chans = m.get("channels") or []
                if chans:
                    ch = m.get(str(chans[0]), {})
                    self._take(ch)
                    s["msgqid"] = ch.get("msgqid", s["msgqid"])
                    s["tag"] = ch.get("tag", s["tag"])
            elif t == "trunk_update":  # rx.py: per-NAC system info + current src/grp
                nac = m.get("nac")
                sysinfo = m.get(str(nac), {}) if nac is not None else {}
                s["nac"] = nac
                if sysinfo.get("top_line"):
                    s["system"] = s["system"] or sysinfo.get("top_line", "")
                if isinstance(sysinfo.get("tsbks"), int):
                    self._signal(sysinfo["tsbks"])
                for k_src, k_dst in (("srcaddr", "srcaddr"), ("grpaddr", "tgid"), ("encrypted", "encrypted")):
                    if k_src in m:
                        s[k_dst] = m[k_src]
            elif t == "rx_update":
                s["error"] = m.get("error")
        s["updated"] = time.time()

    def _signal(self, count):
        """Signal quality = control-channel messages decoded per second over the last ~10 s.
        RTL-SDR has no RSSI; for P25 this decode rate is the more useful number anyway
        (a clean control channel gives ~30-40/s)."""
        now = time.monotonic()
        h = self._tsbk_hist
        if h and count < h[-1][1]:  # OP25 restarted: its counter went back to 0
            h.clear()
        h.append((now, count))
        while len(h) > 2 and now - h[0][0] > 10:
            h.pop(0)
        if len(h) >= 2 and h[-1][0] - h[0][0] >= 2:
            self.state["cc_rate"] = round((h[-1][1] - h[0][1]) / (h[-1][0] - h[0][0]), 1)

    def _take(self, d):
        s = self.state
        for k in ("freq", "tgid", "tag", "srcaddr", "srctag", "system", "nac", "encrypted"):
            if k in d and d[k] is not None:
                s[k] = d[k]
        if "hold_tgid" in d:
            s["hold"] = d["hold_tgid"]

    def _notify(self, started):
        for hook in self.status_hooks:
            hook(self.state, started)
        self._broadcast()

    def status_msg(self):
        extra = self.decorate(self.state) if self.decorate else {}
        return json.dumps({"type": "status", **self.state, **extra})

    def _broadcast(self):
        if self.on_change:
            self.on_change()
        else:
            self.send_all(self.status_msg())

    def send_all(self, text):
        for q in list(self.subscribers):
            if not q.full():
                q.put_nowait(text)


class DemoLink(Op25Link):
    """Fake OP25: cycles through talkgroups and plays a tone on each call."""

    FREQS = [851_275_000, 851_537_500, 851_900_000, 851_987_500, 852_262_500, 853_550_000, 855_487_500, 858_512_500]

    def __init__(self, gate: Gate, catalog: Catalog):
        super().__init__("demo://", 1.0)
        self.gate = gate
        self.tgs = [(tg, t["tag"]) for tg, t in catalog.tgs.items() if "E" not in t["mode"]] or \
                   [(101, "Fire Dispatch"), (202, "PD North"), (303, "EMS Ops"), (404, "Public Works")]
        self.system = catalog.system_name or "Demo County P25"
        self.locked = set()
        self._skip = False

    async def start(self):
        self.state.update(connected=True, system=self.system, nac=0x293, cc_rate=31.5)
        asyncio.create_task(self._calls())
        asyncio.create_task(self._ticker())

    def request_poll(self):  # demo state is always current
        asyncio.get_running_loop().call_soon(self._notify, time.monotonic())

    async def command(self, cmd, arg1=0, arg2=None):
        s = self.state
        if cmd == "hold":  # same rules as OP25: tgid > 0 holds it; 0 releases, or holds the current call
            if arg1 > 0 and arg1 == s["hold"]:
                arg1 = 0  # re-holding the held talkgroup releases it, like the real link
            if arg1 > 0:
                s["hold"] = arg1
            else:
                s["hold"] = None if s["hold"] else s["tgid"]
        elif cmd == "skip":
            self._skip = True
        elif cmd == "lockout" and (arg1 or s["tgid"]):
            self.locked.add(arg1 or s["tgid"])
            self._skip = True
        self._broadcast()
        return []

    async def _ticker(self):
        while True:
            self._notify(time.monotonic())
            await asyncio.sleep(1)

    async def _calls(self):
        phase = 0.0
        while True:
            s = self.state
            choices = [t for t in self.tgs if t[0] not in self.locked and (not s["hold"] or t[0] == s["hold"])]
            if not choices:
                await asyncio.sleep(1)
                continue
            tg, tag = random.choice(choices)
            s.update(tgid=tg, tag=tag, freq=random.choice(self.FREQS), srcaddr=random.randint(1000, 9999),
                     srctag="Unit %d" % random.randint(1, 40), encrypted=False)
            self._skip = False
            self._notify(time.monotonic())
            hz = 300 + (tg % 7) * 90
            end = time.monotonic() + random.uniform(2, 5)
            while time.monotonic() < end and not self._skip:  # 20 ms frames, like a vocoder
                n = SAMPLE_RATE // 50
                frame = b"".join(struct.pack("<h", int(6000 * math.sin(phase + 2 * math.pi * hz * i / SAMPLE_RATE)))
                                 for i in range(n))
                phase += 2 * math.pi * hz * n / SAMPLE_RATE
                self.gate.feed(frame)
                await asyncio.sleep(0.02)
            skipped = self._skip
            self.gate.end_of_call()
            s.update(tgid=None, tag="", srcaddr=None, srctag="")
            self._notify(time.monotonic())
            await asyncio.sleep(0.3 if skipped else random.uniform(1, 3))


# --------------------------------------------------------------------------- sites (one per dongle)
class Site:
    """One OP25 instance (one dongle, one tower) with its own status link and Gate."""

    def __init__(self, name, link, gate, categories=()):
        self.name, self.link, self.gate = name, link, gate
        self.categories = set(categories)  # groups this site is dedicated to (e.g. {"Fire"}), for Hold
        gate.only_category = next(iter(self.categories)) if len(self.categories) == 1 else None
        gate.link = link
        link.status_hooks.append(gate.on_status)
        link.decorate = gate.decorate


class Floor:
    """
    Only one site's audio reaches the phones at a time: first come, first served, like a scanner.
    Another site's call waits (is dropped) until the current one has been quiet for GAP seconds.
    While a talkgroup is held on one site, only that site plays.
    """
    GAP = 0.8

    def __init__(self, hub: AudioHub):
        self.hub, self.sites, self.owner, self.last = hub, [], None, 0.0
        self.on_owner = lambda: None

    def port(self, site):
        def publish(pcm):
            now = time.monotonic()
            if not site.link.state.get("hold") and any(s.link.state.get("hold") for s in self.sites if s is not site):
                return
            if self.owner is not site:
                if self.owner is not None and now - self.last < self.GAP:
                    return
                self.owner = site
                self.on_owner()
            self.last = now
            self.hub.publish(pcm)
        return publish

    def end(self, site):
        if self.owner is site:
            self.last = 0.0


class Station:
    """The sites whose audio and status every browser shares, with commands sent to the right site."""

    def __init__(self, sites, floor: Floor, off=()):
        self.sites, self.floor, self.hub = sites, floor, floor.hub
        self.off = list(off)        # groups that no tuner is on right now
        self.subscribers = set()
        floor.sites = sites
        floor.on_owner = self.broadcast
        for s in sites:
            s.link.on_change = self.broadcast
            s.gate.publish = floor.port(s)
            s.gate.on_end = (lambda site: lambda: floor.end(site))(s)

    @property
    def gate(self):
        return self.sites[0].gate

    @property
    def primary(self):
        """The site to show: the one whose call is playing, else one with a call, else the first."""
        o = self.floor.owner
        if o and o.link.state.get("tgid"):
            return o
        return next((s for s in self.sites if s.link.state.get("tgid")), self.sites[0])

    def status(self):
        p = self.primary
        st = p.link.state
        hold = st.get("hold") or next((s.link.state["hold"] for s in self.sites if s.link.state.get("hold")), None)
        return {"type": "status", **st, **p.gate.decorate(st), "hold": hold, "site": p.name,
                "sites": [{"name": s.name, "connected": s.link.state["connected"], "cc_rate": s.link.state["cc_rate"]}
                          for s in self.sites], "off": self.off}

    def groups_msg(self):
        return {**self.gate.groups_msg(), "off": self.off}

    def status_msg(self):
        return json.dumps(self.status())

    def broadcast(self):
        self.send_all(self.status_msg())

    def send_all(self, text):
        for q in list(self.subscribers):
            if not q.full():
                q.put_nowait(text)

    def set_groups(self, groups):
        groups = [g for g in groups if g not in self.off]
        for i, s in enumerate(self.sites):
            s.gate.set_groups(groups, save=i == 0)

    def site_for(self, tgid):
        """Which site a command about this talkgroup goes to."""
        if tgid:
            for s in self.sites:
                if s.link.state.get("tgid") == tgid:
                    return s
            members = self.gate.catalog.members
            for s in self.sites:
                if any(tgid in members.get(c, ()) for c in s.categories):
                    return s
            heard = [s for s in self.sites if tgid in s.gate.heard]
            if heard:
                return max(heard, key=lambda s: s.gate.heard[tgid])
        return self.primary

    async def command(self, cmd, tgid=0):
        tgid = int(tgid or 0)
        held = [s for s in self.sites if s.link.state.get("hold")]
        if cmd == "hold":
            if held and (tgid == 0 or any(s.link.state["hold"] == tgid for s in held)):
                for s in held:  # Release
                    await s.link.command("hold", 0)
                self.broadcast()
                return []
            target = self.site_for(tgid)
            for s in held:  # only one hold at a time across sites
                if s is not target:
                    await s.link.command("hold", 0)
            return await target.link.command("hold", tgid)
        site = self.site_for(tgid)
        if cmd == "lockout" and not site.gate.play_all and sum(len(self.gate.catalog.members.get(c, ())) for c in site.categories) == 1:
            # OP25 drops its whitelist when the last talkgroup is locked out, and would then play everything.
            raise ValueError(f"That is the only talkgroup on {site.name}. Untick its group under Listen to instead.")
        return await site.link.command(cmd, tgid)


# --------------------------------------------------------------------------- browsers
class Client:
    """One browser tab (its WebSocket and any /stream.wav it has open share the tab's id)."""

    def __init__(self, cid):
        self.cid, self.conns, self.streams, self.ws_audio = cid, 0, 0, False
        self.status_q = asyncio.Queue(maxsize=50)

    @property
    def listening(self):
        return self.ws_audio or self.streams > 0


class Room:
    """Every browser that is connected. They all share one radio, so they share one Station."""

    def __init__(self, station: Station):
        self.station = station
        self.clients = {}
        self._seq = 0

    def join(self, cid):
        if not cid:
            self._seq += 1
            cid = f"anon-{self._seq}"
        c = self.clients.get(cid)
        if c is None:
            c = self.clients[cid] = Client(cid)
            self.station.subscribers.add(c.status_q)
        c.conns += 1
        return c

    def leave(self, c):
        c.conns -= 1
        if c.conns <= 0:
            self.station.subscribers.discard(c.status_q)
            self.clients.pop(c.cid, None)

    @property
    def listeners(self):
        return sum(c.listening for c in self.clients.values())


# --------------------------------------------------------------------------- web handlers
# /stream.wav is sent at 48 kHz, not OP25's 8 kHz. Chrome won't start an <audio> stream until it
# has ~200-250 KB buffered: at 8 kHz (16 KB/s) that took ~14 s, at 48 kHz (96 KB/s) about 2 s.
STREAM_UP = 6
STREAM_RATE = SAMPLE_RATE * STREAM_UP
STREAM_BPS = STREAM_RATE * 2


def wav_header(rate=STREAM_RATE):
    # "Infinite" WAV header so the browser's <audio> element treats it as a live stream.
    data_size = 0x7FFFFFFF
    return (b"RIFF" + struct.pack("<I", data_size + 36) + b"WAVEfmt " +
            struct.pack("<IHHIIHH", 16, 1, 1, rate, rate * 2, 2, 16) +
            b"data" + struct.pack("<I", data_size))


class VoiceEnhancer:
    """
    Optional cleanup for P25 vocoder audio (8 kHz s16le mono), one instance per listener:
      - 250 Hz high-pass: rumble/hum, 3.4 kHz low-pass: vocoder hiss and artifacts above the voice band
      - +4 dB presence lift around 2 kHz (consonants)
      - slow AGC so quiet and loud talkers come out at a similar level (gain 0.7x-3x)
      - soft limiter so nothing clips
    """
    TARGET = 3500.0  # voice RMS to aim for (~11% of full scale; OP25 voice measured ~1700 RMS)

    def __init__(self, rate=SAMPLE_RATE):
        self.filters = [self._biquad("hp", 250, 0.707, rate), self._biquad("peak", 2000, 1.0, rate, 4.0),
                        self._biquad("lp", 3400, 0.707, rate)]
        self.state = [[0.0, 0.0, 0.0, 0.0] for _ in self.filters]
        self.env, self.gain = self.TARGET, 1.0
        self.att, self.rel = 1 - math.exp(-1 / (0.05 * rate)), 1 - math.exp(-1 / (0.6 * rate))

    @staticmethod
    def _biquad(kind, f0, q, fs, db=0.0):  # RBJ audio EQ cookbook
        w = 2 * math.pi * f0 / fs
        cw, alpha = math.cos(w), math.sin(w) / (2 * q)
        if kind == "lp":
            b = [(1 - cw) / 2, 1 - cw, (1 - cw) / 2]; a = [1 + alpha, -2 * cw, 1 - alpha]
        elif kind == "hp":
            b = [(1 + cw) / 2, -(1 + cw), (1 + cw) / 2]; a = [1 + alpha, -2 * cw, 1 - alpha]
        else:
            A = 10 ** (db / 40)
            b = [1 + alpha * A, -2 * cw, 1 - alpha * A]; a = [1 + alpha / A, -2 * cw, 1 - alpha / A]
        return [b[0] / a[0], b[1] / a[0], b[2] / a[0], a[1] / a[0], a[2] / a[0]]

    def __call__(self, pcm: bytes) -> bytes:
        src = array.array("h"); src.frombytes(pcm[: len(pcm) & ~1])
        out = array.array("h", bytes(len(src) * 2))
        fl, st = self.filters, self.state
        env, gain, att, rel, target = self.env, self.gain, self.att, self.rel, self.TARGET
        tanh = math.tanh
        for i, x in enumerate(src):
            x = float(x)
            for (b0, b1, b2, a1, a2), s in zip(fl, st):  # direct form I
                y = b0 * x + b1 * s[0] + b2 * s[1] - a1 * s[2] - a2 * s[3]
                s[1], s[0], s[3], s[2] = s[0], x, s[2], y
                x = y
            p = x * x
            env += (att if p > env * env else rel) * (math.sqrt(p) * 1.4 - env)  # ~RMS envelope
            if env > 400:  # only adapt on voice, so silence/noise between words isn't pumped up
                want = min(3.0, max(0.7, target / env))
                gain += 0.0005 * (want - gain)
            out[i] = int(32767 * tanh(x * gain / 32767))
        self.env, self.gain = env, gain
        return out.tobytes()


class Upsampler:
    """8 kHz -> 48 kHz s16le mono by linear interpolation (plenty for voice); keeps state across chunks."""
    def __init__(self, factor=STREAM_UP):
        self.f, self.prev = factor, 0

    def __call__(self, pcm: bytes) -> bytes:
        src = array.array("h"); src.frombytes(pcm[: len(pcm) & ~1])
        out = array.array("h", bytes(len(src) * self.f * 2))
        f, p, i = self.f, self.prev, 0
        for s in src:
            d = s - p
            for k in range(1, f + 1):
                out[i] = p + d * k // f; i += 1
            p = s
        self.prev = p
        return out.tobytes()


async def ws_handler(request):
    """One WebSocket per phone: binary frames = PCM audio, text frames = JSON status/groups."""
    app = request.app
    ws = web.WebSocketResponse(heartbeat=20)
    await ws.prepare(request)
    room, station = app["room"], app["room"].station
    client = room.join(request.query.get("cid"))
    audio_q = station.hub.subscribe()
    status_q = client.status_q
    await ws.send_str(json.dumps({"type": "hello", "version": page_version()}))
    await ws.send_str(json.dumps(station.groups_msg()))
    await ws.send_str(station.status_msg())
    if app["switcher"]:
        await ws.send_str(json.dumps(app["switcher"].msg()))

    want_audio = {"on": False}  # phone tells us when it's playing via WebSocket
    enhancer = {"fx": None}     # VoiceEnhancer while the phone has "Voice enhance" on

    async def pump_audio():
        while True:
            chunk = await audio_q.get()
            if want_audio["on"]:
                if enhancer["fx"] and len(chunk) > 2:
                    chunk = enhancer["fx"](chunk)
                await ws.send_bytes(chunk)

    async def pump_status():
        while True:
            await ws.send_str(await status_q.get())

    tasks = [asyncio.create_task(pump_audio()), asyncio.create_task(pump_status())]
    try:
        async for msg in ws:
            if msg.type != WSMsgType.TEXT:
                continue
            try:
                req = json.loads(msg.data)
                cmd = req.get("cmd")
                if cmd == "audio":
                    want_audio["on"] = bool(req.get("on"))
                    client.ws_audio = want_audio["on"]
                    if "enhance" in req:
                        on = bool(req["enhance"])
                        if on != bool(enhancer["fx"]):
                            enhancer["fx"] = VoiceEnhancer() if on else None
                elif cmd == "groups":
                    station.set_groups(req.get("on") or [])
                    station.send_all(json.dumps(station.groups_msg()))
                    station.broadcast()
                elif cmd == "switch" and app["switcher"]:
                    try:
                        app["switcher"].switch(req.get("tuners"))
                    except SwitchError as e:
                        await ws.send_str(json.dumps({"type": "notice", "message": str(e)}))
                        await ws.send_str(json.dumps(app["switcher"].msg()))
                elif cmd == "toggle" and app["switcher"]:
                    app["switcher"].toggle(req.get("key"), bool(req.get("on")))
                elif cmd in ("hold", "skip", "lockout", "whitelist"):
                    await station.command(cmd, int(req.get("tgid") or 0))
                    await ws.send_str(json.dumps({"type": "ack", "cmd": cmd}))
            except Exception as e:
                await ws.send_str(json.dumps({"type": "error", "message": str(e)}))
    finally:
        for t in tasks:
            t.cancel()
        station.hub.unsubscribe(audio_q)
        client.ws_audio = False
        room.leave(client)
    return ws


async def stream_wav(request):
    """Plain HTTP audio stream for background / screen-off playback (or VLC: http://pi:8000/stream.wav)."""
    resp = web.StreamResponse(headers={"Content-Type": "audio/wav", "Cache-Control": "no-cache"})
    await resp.prepare(request)
    await resp.write(wav_header())
    await resp.write(bytes(STREAM_BPS // 2))  # 0.5 s of silence up front so the phone starts playing sooner
    up = Upsampler()
    fx = VoiceEnhancer() if request.query.get("enhance") == "1" else None
    room = request.app["room"]
    client = room.join(request.query.get("cid"))
    q = room.station.hub.subscribe()
    client.streams += 1
    start, sent = time.monotonic(), 0
    try:
        while True:
            try:
                chunk = await asyncio.wait_for(q.get(), 0.05)
            except asyncio.TimeoutError:
                chunk = b""
            if chunk:
                chunk = up(fx(chunk) if fx and len(chunk) > 2 else chunk)
            else:
                # Between calls OP25 sends nothing: pad with silence so the stream keeps real-time pace.
                due = int((time.monotonic() - start) * STREAM_RATE) * 2 - sent
                if due > STREAM_BPS:  # fell far behind (e.g. we were stalled): resync instead of bursting
                    start, sent, due = time.monotonic(), 0, 0
                if due <= 0:
                    continue
                up.prev = 0
                chunk = bytes(min(due, STREAM_BPS // 10) & ~1)
            await resp.write(chunk)
            sent += len(chunk)
    except (ConnectionResetError, asyncio.CancelledError):
        pass
    finally:
        room.station.hub.unsubscribe(q)
        client.streams -= 1
        room.leave(client)
    return resp


async def api_status(request):
    room = request.app["room"]
    station = room.station
    return web.json_response({"state": station.status(), "groups": station.groups_msg(), "listeners": room.listeners,
                              "sites": [s.link.state for s in station.sites],
                              "raw": {s.name: s.link.raw for s in station.sites}})


async def api_command(request):
    body = await request.json()
    msgs = await request.app["room"].station.command(body["cmd"], int(body.get("tgid") or 0))
    return web.json_response({"ok": True, "response": msgs})


HOME_NETS = [ipaddress.ip_network(n) for n in (
    "127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16", "100.64.0.0/10",  # 100.64 = Tailscale
    "::1/128", "fc00::/7", "fe80::/10")]


@web.middleware
async def home_only(request, handler):
    """There is no password, so only answer the home network and VPNs, even if someone opens a router port.
    Also refuse other web sites that try to send commands through a visitor's browser."""
    try:
        ip = ipaddress.ip_address((request.remote or "").split("%")[0])
        ip = getattr(ip, "ipv4_mapped", None) or ip
        ok = any(ip in n for n in HOME_NETS)
    except ValueError:
        ok = False
    if not ok:
        raise web.HTTPForbidden(text="This scanner only answers its own home network. Use a VPN to reach it from elsewhere.")
    origin = request.headers.get("Origin")
    if origin and origin.partition("://")[2] != request.host:
        raise web.HTTPForbidden(text="Not from this page.")
    return await handler(request)


def page_version():
    """Short hash of index.html. An open page compares it with its own and reloads after an update."""
    return hashlib.sha1((STATIC_DIR / "index.html").read_bytes()).hexdigest()[:10]


async def index(request):
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8").replace("__APP_VERSION__", page_version())
    return web.Response(text=html, content_type="text/html", headers={"Cache-Control": "no-cache"})


async def sites_index(request):
    return web.FileResponse(STATIC_DIR / "sites.html", headers={"Cache-Control": "no-cache"})


async def api_sites(request):
    """Every site and its talkgroups, for the read-only /sites page."""
    if not request.app["switcher"]:
        return web.Response(status=503, text="the list of radio systems isn't available")
    return web.json_response(sites_page.build(request.app["system_dir"], request.app["switcher"], request.app["catalog"]),
                             headers={"Cache-Control": "no-store"})


# --------------------------------------------------------------------------- main
def main():
    p = argparse.ArgumentParser(description="Phone GUI + audio streaming for OP25")
    p.add_argument("--host", default="0.0.0.0", help="web bind address (default 0.0.0.0)")
    p.add_argument("--port", type=int, default=8000, help="web port (default 8000)")
    p.add_argument("--op25-url", default="http://127.0.0.1:8080/",
                   help="OP25 HTTP terminal URL, as set by rx.py -l http:HOST:PORT")
    p.add_argument("--udp-host", default="127.0.0.1", help="address to receive OP25 audio on")
    p.add_argument("--udp-port", type=int, default=23456,
                   help="OP25 audio UDP port (slot B is also read on port+2)")
    p.add_argument("--site-name", default="Main", help="name of the site above (shown on the phone)")
    p.add_argument("--site-groups", default="", help="talkgroup groups the site above carries, comma separated")
    p.add_argument("--site", action="append", default=[], metavar="NAME,URL,UDPPORT[,GROUP...]",
                   help="another OP25 instance (second receiver), e.g. Fire,http://127.0.0.1:8082/,23466,Fire. "
                        "GROUPs are the talkgroup groups it is dedicated to. Repeatable.")
    p.add_argument("--poll", type=float, default=1.0, help="seconds between OP25 status polls")
    p.add_argument("--system", default=None,
                   help="system folder with talkgroups.csv (default: first one under systems/)")
    p.add_argument("--demo", action="store_true", help="run without OP25: fake calls + tones")
    args = p.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    system_dir = Path(args.system) if args.system else Catalog.find_default()
    catalog = Catalog(system_dir)
    settings = (system_dir or HERE) / "listen_groups.json"
    gate = Gate(catalog, settings)
    link = DemoLink(gate, catalog) if args.demo else Op25Link(args.op25_url, args.poll)
    main_cats = [x.strip() for x in args.site_groups.split(",") if x.strip()]
    sites, udp = [Site(args.site_name, link, gate, main_cats)], [(gate, args.udp_port)]
    for spec in ([] if args.demo else args.site):
        name, url, port, *cats = [x.strip() for x in spec.split(",")]
        g = Gate(catalog, settings)
        sites.append(Site(name, Op25Link(url, args.poll), g, cats))
        udp.append((g, int(port)))
    # "Radio systems" on the panel (systems/<name>/choices.json): which system each tuner follows.
    switcher = None
    if system_dir and (system_dir / "choices.json").exists() and not args.demo:
        try:
            switcher = Switcher(HERE, system_dir, sites, catalog)
        except (OSError, ValueError, KeyError) as e:
            log.warning("system switch is off: %s", e)

    # Groups that no tuner is on: their buttons are greyed out, and a saved choice of one is dropped
    # (otherwise the panel would sit silent). Only when every site says which groups it carries.
    untuned = []
    if not args.demo and all(s.categories for s in sites):
        covered = set().union(*(s.categories for s in sites))
        untuned = [c for c in catalog.categories if c not in covered]
        for s in sites:
            s.gate.selected = [g for g in s.gate.selected if g not in untuned]

    app = web.Application(middlewares=[home_only])
    app["switcher"], app["system_dir"], app["catalog"] = switcher, system_dir, catalog

    async def on_startup(app):
        loop = asyncio.get_running_loop()
        app["room"] = Room(Station(sites, Floor(AudioHub()), off=untuned))
        if switcher:
            switcher.station = app["room"].station
        if system_dir:
            log.info("talkgroups: %d in %d groups from %s", len(catalog.tgs), len(catalog.categories), system_dir)
        log.info("listening to: %s", ", ".join(gate.selected) or "all groups")
        if not args.demo:
            for (g, base), site in zip(udp, sites):
                for port in (base, base + 2):
                    await loop.create_datagram_endpoint(lambda g=g: UdpAudio(g), local_addr=(args.udp_host, port))
                log.info("site %s: OP25 terminal %s, audio on udp %s:%d (+2)", site.name, site.link.url, args.udp_host, base)
        else:
            log.info("DEMO mode: no OP25 needed")
        for site in sites:
            await site.link.start()

    app.on_startup.append(on_startup)
    app.router.add_get("/", index)
    app.router.add_get("/ws", ws_handler)
    app.router.add_get("/stream.wav", stream_wav)
    app.router.add_get("/sites", sites_index)
    app.router.add_get("/api/sites", api_sites)
    app.router.add_get("/api/status", api_status)
    app.router.add_post("/api/command", api_command)
    app.router.add_static("/static/", STATIC_DIR)
    log.info("open http://<pi-address>:%d on your phone", args.port)
    web.run_app(app, host=args.host, port=args.port, print=None, access_log=None, shutdown_timeout=2)


if __name__ == "__main__":
    main()
