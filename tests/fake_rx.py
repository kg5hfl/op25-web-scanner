#!/usr/bin/env python3
"""Stands in for OP25's rx.py: takes the same options, answers the same web commands, and sends test tones as calls.

It "hears" the control channel only if the list has FAKE_CC (MHz). The rate depends on the gain: best at LNA:36.
"""
import csv, json, math, os, random, signal, socket, struct, sys, threading, time
from http.server import BaseHTTPRequestHandler, HTTPServer

opt = {a: sys.argv[i + 1] for i, a in enumerate(sys.argv) if a.startswith("-") and i + 1 < len(sys.argv)}
tdma, need_tdma = "--tdma-cc" in sys.argv, os.environ.get("FAKE_TDMA") == "1"
cc = float(os.environ.get("FAKE_CC", "770.35625"))
sysname, freqs, tags, white, black = "", [], {}, "", ""
if "-T" in opt:
    rows = list(csv.reader(open(opt["-T"]), delimiter="\t"))
    sysname, freqs = rows[1][0], [float(f) for f in rows[1][1].split(",")]
    tags = {int(r[0]): r[1] for r in csv.reader(open(rows[1][5]), delimiter="\t")}
    white, black = rows[1][6], rows[1][7]
ids = lambda f: {int(x) for x in open(f).read().split("\n") if x.strip().isdigit()}
state = {"white": ids(white) if white else set(), "tgid": None, "hold": None, "skip": False, "cmds": []}
gain = opt.get("-N", "")
g = int(gain.split(":")[1].split(",")[0]) if ":" in gain else 0
rate = max(2, 38 - abs(g - 36)) if any(abs(f - cc) < 1e-6 for f in freqs) and tdma == need_tdma else 0
start = time.time()
error = 1800 - 850 * float(opt.get("-q", 0))      # right at about 2 ppm


class H(BaseHTTPRequestHandler):
    def do_POST(self):
        out = []
        for m in json.loads(self.rfile.read(int(self.headers["Content-Length"]))):
            c = m["command"]
            if c == "quit":
                os._exit(0)
            if c == "reload":
                state["white"] = ids(white)
            if c == "skip":
                state["skip"] = True
            if c != "update":
                state["cmds"].append(c)
        tg = state["tgid"]
        out.append({"json_type": "change_freq", "freq": cc * 1e6, "tgid": tg, "tag": tags.get(tg, ""), "system": sysname, "error": error})
        out.append({"json_type": "trunk_update", "nac": 0x1A0, "srcaddr": 4242 if tg else None, "grpaddr": tg, "encrypted": 0,
                    "416": {"top_line": "NAC 0x1a0", "tsbks": int(rate * (time.time() - start)), "rxchan": cc * 1e6}})
        body = json.dumps(out).encode()
        self.send_response(200); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)

    def log_message(self, *a):
        pass


def calls():
    s, port = socket.socket(socket.AF_INET, socket.SOCK_DGRAM), int(opt["-u"])
    while True:
        time.sleep(1)
        pool = sorted(state["white"]) or [t for t in list(tags) + [777] if t not in ids(black)]
        if not rate:
            continue
        state["tgid"], state["skip"] = random.choice(pool), False
        end, n = time.time() + 3, 0
        while time.time() < end and not state["skip"]:
            s.sendto(b"".join(struct.pack("<h", int(6000 * math.sin((n + i) * 0.3))) for i in range(160)), ("127.0.0.1", port))
            n += 160; time.sleep(0.02)
        s.sendto(b"\0\0", ("127.0.0.1", port)); state["tgid"] = None


threading.Thread(target=calls, daemon=True).start()
print("fake rx.py", sys.argv[1:], file=sys.stderr, flush=True)
HTTPServer(("127.0.0.1", int(opt["-l"].split(":")[-1])), H).serve_forever()
