"""Talks to a running scanner the way the page does. For use with fake_rx.py and two systems, a and b, on two receivers
(a = first), plus a third, c. Run on the scanner itself: python3 tests/live_page.py"""
import asyncio, json, sys, time
from aiohttp import ClientSession

URL = "http://127.0.0.1:8000"


async def main():
    seen = {"tg": set(), "bytes": 0}
    async with ClientSession() as s, s.ws_connect(URL + "/ws?cid=t") as ws:
        await ws.send_json({"cmd": "audio", "on": True, "enhance": True})
        msgs = {}

        async def run(seconds, until=None):
            seen["tg"].clear(); seen["bytes"] = 0
            end = time.time() + seconds
            while time.time() < end and not (until and until()):
                try:
                    m = await ws.receive(timeout=1)
                except asyncio.TimeoutError:
                    continue
                if isinstance(m.data, bytes):
                    seen["bytes"] += len(m.data)
                elif isinstance(m.data, str):
                    d = json.loads(m.data)
                    msgs[d["type"]] = d
                    if d["type"] == "status" and d.get("tgid") and not d["muted"]:
                        seen["tg"].add(d["tgid"])
            return set(seen["tg"]), seen["bytes"]

        def check(name, ok, info=""):
            print("ok  " if ok else "FAIL", name, info)
            if not ok:
                sys.exit(1)

        # An earlier run that stopped halfway can have left these on.
        await ws.send_json({"cmd": "groups", "on": []})
        await ws.send_json({"cmd": "toggle", "key": "a", "on": False})
        await run(4)
        tgs, n = await run(12)
        check("both systems play listed talkgroups only", tgs and tgs <= {1, 2, 3}, tgs)
        check("sound arrives", n > 20000, n)
        await ws.send_json({"cmd": "groups", "on": ["Fire"]})
        await run(4)
        tgs, _ = await run(9)
        check("group filter", tgs == {1}, tgs)
        await ws.send_json({"cmd": "groups", "on": []})
        await ws.send_json({"cmd": "toggle", "key": "a", "on": True})
        await run(3)
        tgs, _ = await run(90, lambda: 777 in seen["tg"])
        check("all talkgroups on", 777 in tgs, tgs)
        await ws.send_json({"cmd": "toggle", "key": "a", "on": False})
        await run(1)
        check("three systems offered", [t["current"] for t in msgs["systems"]["tuners"]] == ["a", "b"] and
              len(msgs["systems"]["tuners"][0]["options"]) == 3)
        await ws.send_json({"cmd": "switch", "tuners": ["a", "c"]})
        await run(3)
        check("switching", msgs["systems"]["busy"], msgs.get("notice", ""))
        t = time.time()
        await run(60, lambda: not msgs["systems"]["busy"])
        check("switched", not msgs["systems"]["busy"] and not msgs["systems"]["note"], f"{time.time() - t:.0f}s {msgs['systems']['note']}")
        tgs, _ = await run(12)
        check("the new system plays", 5 in tgs, tgs)
        async with s.get(URL + "/stream.wav") as r:
            data = await r.content.readexactly(150000)
            check("screen-off stream", data[:4] == b"RIFF")
        async with s.get(URL + "/api/sites") as r:
            d = await r.json()
            check("sites page", [x["tuner"] for x in d["sites"]] == ["Tuner 1", None, "Tuner 2"], [x["tuner"] for x in d["sites"]])

asyncio.run(main())
