"""Who's home, from their phones being on the home Wi-Fi.

Every minute the dashboard pings each family phone it knows about and checks
the network's neighbour table (a phone that's asleep may ignore pings but
still answers the network's "who has this address?" question). A person is
home while any of their phones has been seen in the last `away_minutes`;
phones drop off the Wi-Fi for a few minutes now and then, so a shorter
absence doesn't count as leaving.

Phones are matched to people on the admin page, from the list of devices
seen on the network (by the name the router gives them). For this to work a
phone needs a fixed address on the home Wi-Fi: iPhones, Wi-Fi > (i) >
Private Wi-Fi Address: "Fixed" (not "Rotating"); Android, the network's
privacy setting: "Use randomised MAC" (not "non-persistent").

If this machine isn't on the home network (its Wi-Fi has dropped, or joined
another network with the same name), nobody's phone can be seen, which
says nothing about who's home: it reports `ok: false` and changes nobody
until it's back, and the heating and Blink don't act on it meanwhile. The
home network is the one the family's phones were first seen on (or
`subnet:` in config.yaml).

Phones with Tailscale on (the app, signed in to the family's tailnet) are
also asked over Tailscale each minute, which a sleeping phone answers far
more dependably than the Wi-Fi looks above. Tailscale says how it reached
the phone: through the home network (so it's home: as good as being seen on
the Wi-Fi) or from outside it (so it's out, at once, rather than after
away_minutes). Tailscale devices are matched to people on the admin page
too. Needs the `tailscale` command on this machine (no sudo).

Comings and goings are logged to data/energy/presence.jsonl, which the
heating assistant learns everyone's usual times from.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import re
import socket
import time
from datetime import timedelta
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from ..core.admin import admin
from ..core.config import DATA_DIR
from ..core.provider import Provider, register
from ..core.storage import load_json, save_private_json

log = logging.getLogger(__name__)

STATE_PATH = DATA_DIR / "presence.json"
LOG_PATH = DATA_DIR / "energy" / "presence.jsonl"
SWEEP_EVERY = 600  # seconds between pinging the whole network, to find phones that changed address
CONFIRMED_WITHIN = 30  # a neighbour-table answer this recent (seconds) counts as seen
FORGET_AFTER = 30 * 86400  # unassigned devices not seen for this long leave the list
MAC = re.compile(r"^([0-9a-f]{2}:){5}[0-9a-f]{2}$")

router = APIRouter(prefix="/api/presence", tags=["presence"])


async def run(*args: str, timeout: float = 10) -> tuple[int, str]:
    proc = await asyncio.create_subprocess_exec(*args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout)
    except asyncio.TimeoutError:
        try:
            proc.kill()
        except ProcessLookupError:
            pass  # it finished just as the time ran out (the Pi is busy starting up)
        return -1, ""
    return proc.returncode or 0, out.decode()


async def ping(ip: str) -> bool:
    code, _ = await run("ping", "-c", "1", "-W", "2", "-q", ip, timeout=5)
    return code == 0


async def neighbours() -> dict[str, dict[str, Any]]:
    """The neighbour (ARP) table: MAC -> {ip, confirmed (seconds ago), state}."""
    code, out = await run("ip", "-j", "-s", "-4", "neigh", "show")
    if code != 0:
        return {}
    found = {}
    for n in json.loads(out or "[]"):
        mac, state = (n.get("lladdr") or "").lower(), n.get("state") or []
        if MAC.match(mac) and "FAILED" not in state and "INCOMPLETE" not in state:
            found[mac] = {"ip": n["dst"], "confirmed": n.get("confirmed", 10**6), "state": state}
    return found


async def local_subnet() -> ipaddress.IPv4Network | None:
    """This machine's own network (e.g. 192.168.1.0/24), from its default route's interface."""
    code, out = await run("ip", "-j", "-4", "route", "show", "default")
    dev = (json.loads(out or "[]") or [{}])[0].get("dev") if code == 0 else None
    if not dev:
        return None
    code, out = await run("ip", "-j", "-4", "addr", "show", "dev", dev)
    for a in (json.loads(out or "[]") or [{}])[0].get("addr_info", []):
        net = ipaddress.ip_network(f"{a['local']}/{a['prefixlen']}", strict=False)
        if net.num_addresses <= 1024:  # don't sweep a huge network
            return net
    return None


def hostname(ip: str) -> str | None:
    """The router's name for a device ("Pixel-9.broadband" -> "Pixel-9")."""
    try:
        return socket.gethostbyaddr(ip)[0].split(".")[0]
    except OSError:
        return None


TS_PATH_RE = re.compile(r"^pong from \S+ \(([\d.]+)\) via (\S+)", re.M)


async def tailnet() -> dict[str, dict[str, Any]]:
    """The tailnet's other devices: id -> {name, ip, os, online}."""
    code, out = await run("tailscale", "status", "--json", timeout=10)
    if code != 0:
        return {}
    try:
        peers = (json.loads(out or "{}").get("Peer") or {}).values()
    except ValueError:
        return {}
    return {
        p["ID"]: {"name": p.get("HostName") or p.get("DNSName", "").split(".")[0], "ip": (p.get("TailscaleIPs") or [None])[0], "os": p.get("OS"), "online": p.get("Online")}
        for p in peers
        if p.get("ID") and p.get("TailscaleIPs")
    }


async def tailscale_path(ip: str, home: ipaddress.IPv4Network | None) -> str | None:
    """How Tailscale reaches a device: "home" (straight through the home network), "away"
    (straight from somewhere else), "relay" (through Tailscale's relay: could be either),
    or None (no answer: asleep, or Tailscale off)."""
    # A few tries: the first answers can come through the relay before the direct path is found.
    code, out = await run("tailscale", "ping", "--c", "4", "--timeout", "4s", ip, timeout=25)
    pongs = TS_PATH_RE.findall(out)
    if not pongs:
        return None
    via = pongs[-1][1]
    if via.startswith("DERP"):
        return "relay"
    host = via.rsplit(":", 1)[0].strip("[]")
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        return "relay"
    return "home" if home is not None and addr in home else "away"


def append_log(entry: dict[str, Any]) -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with LOG_PATH.open("a") as f:
        f.write(json.dumps(entry) + "\n")


def read_log(since: float = 0) -> list[dict[str, Any]]:
    if not LOG_PATH.exists():
        return []
    out = []
    for line in LOG_PATH.read_text().splitlines():
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if e.get("t", 0) >= since:
            out.append(e)
    return out


@register
class Presence(Provider):
    id = "presence"
    refresh = timedelta(minutes=1)
    router = router

    def __init__(self, *args: Any, **kwargs: Any):
        super().__init__(*args, **kwargs)
        self.state: dict[str, Any] = load_json(STATE_PATH) or {}
        self.state.setdefault("devices", {})
        self.state.setdefault("people", {})
        self.state.setdefault("tailscale", {})  # tailnet device id -> {person, name, last_seen, away_at, path}
        self._last_sweep = 0.0
        self._lock = asyncio.Lock()

    @property
    def away_seconds(self) -> float:
        return float(self.settings.get("away_minutes", 15)) * 60

    def members(self) -> list[dict[str, Any]]:
        family = self.hub.providers.get("family") if self.hub else None
        return family.members() if family else []

    async def sweep(self, net: ipaddress.IPv4Network) -> None:
        """Ping every address on the network once, so the neighbour table
        learns where each device is now."""
        hosts = [str(h) for h in net.hosts()]
        for i in range(0, len(hosts), 64):  # in batches, gentle on a small Pi
            await asyncio.gather(*(ping(h) for h in hosts[i : i + 64]))
        self._last_sweep = time.time()

    async def fetch(self) -> dict[str, Any]:
        async with self._lock:
            return await self._scan()

    async def _scan(self) -> dict[str, Any]:
        now = time.time()
        devices = self.state["devices"]
        tracked = {mac: d for mac, d in devices.items() if d.get("person")}

        net = await local_subnet()
        home_net = self.settings.get("subnet") or self.state.get("home_net")
        if net is None or (home_net and str(net) != str(ipaddress.ip_network(home_net, strict=False))):
            if not self.state.get("offline_since"):
                self.state["offline_since"] = now
                log.warning("presence: not on the home network (%s), so not changing who's home", net or "no network")
            save_private_json(STATE_PATH, self.state)
            return self.public(now)
        if self.state.pop("offline_since", None):
            self.state["resumed_at"] = now  # give phones time to be seen again before anyone counts as gone
            log.info("presence: back on the home network")

        table = await neighbours()
        lost = [mac for mac in tracked if mac not in table]
        if now - self._last_sweep > SWEEP_EVERY or (lost and now - self._last_sweep > 120):
            await self.sweep(ipaddress.ip_network(self.settings["subnet"], strict=False) if self.settings.get("subnet") else net)
            table = await neighbours()

        # Family phones: ping them, then take a fresh neighbour-table answer as seen too.
        results = await asyncio.gather(*(ping(table[mac]["ip"]) for mac in tracked if mac in table))
        pinged = {mac: ok for mac, ok in zip([m for m in tracked if m in table], results)}
        if tracked:
            table = await neighbours()
        loop = asyncio.get_running_loop()
        for mac, n in table.items():
            d = devices.get(mac)
            if d is None:
                d = devices[mac] = {"person": None, "first_seen": now, "last_seen": None, "name": None}
            if d.get("ip") != n["ip"] or not d.get("name"):
                d["ip"] = n["ip"]
                d["name"] = await loop.run_in_executor(None, hostname, n["ip"]) or d.get("name")
            if pinged.get(mac) or ("REACHABLE" in n["state"] and n["confirmed"] <= CONFIRMED_WITHIN):
                d["last_seen"] = now
                if d.get("person") and not self.state.get("home_net"):
                    self.state["home_net"] = str(net)  # where the family's phones are: the home network
        for mac in [m for m, d in devices.items() if not d.get("person") and now - (d.get("last_seen") or d["first_seen"]) > FORGET_AFTER]:
            del devices[mac]

        await self._tailscale(now, net)

        changed = self._update_people(now)
        save_private_json(STATE_PATH, self.state)
        if changed and self.hub:
            for pid in ("heating", "blink"):  # they act on comings and goings
                if pid in self.hub.providers:
                    self.hub.providers[pid].request_refresh()
        return self.public(now)

    async def _tailscale(self, now: float, net: ipaddress.IPv4Network) -> None:
        """Ask each family device on the tailnet how it's reachable."""
        ts = self.state["tailscale"]
        tracked = {k: d for k, d in ts.items() if d.get("person")}
        if not tracked:
            return
        peers = await tailnet()
        home_net = ipaddress.ip_network(self.settings["subnet"], strict=False) if self.settings.get("subnet") else net
        ids = [k for k in tracked if peers.get(k, {}).get("ip")]
        paths = await asyncio.gather(*(tailscale_path(peers[k]["ip"], home_net) for k in ids))
        for k, path in zip(ids, paths):
            d = ts[k]
            d["name"] = peers[k]["name"] or d.get("name")
            d["path"], d["asked_at"] = path, now
            if path == "home":
                d["last_seen"] = now
            elif path == "away":
                d["away_at"] = now

    def _update_people(self, now: float) -> bool:
        """Mark each person home or away, logging the change. Departures are
        logged at the time their phone was last seen, not when we gave up."""
        people, changed = self.state["people"], False
        for m in self.members():
            phones = [d for d in self.state["devices"].values() if d.get("person") == m["id"]]
            tailnet_phones = [d for d in self.state["tailscale"].values() if d.get("person") == m["id"]]
            if not phones and not tailnet_phones:
                people.pop(m["id"], None)
                continue
            seen = max((d.get("last_seen") or 0) for d in phones + tailnet_phones)
            p = people.get(m["id"])
            if p and p["home"]:  # time off the home network doesn't count as time away
                seen = max(seen, self.state.get("resumed_at") or 0)
            # Tailscale reached their phone from outside since it was last seen at home: out now.
            away_at = max((d.get("away_at") or 0) for d in tailnet_phones) if tailnet_phones else 0
            # A phone Tailscale reaches straight from outside has gone out with its owner, whatever
            # another of their phones left on the home Wi-Fi says (27 Dec: the work iPhone stayed
            # home, and every check it answered marked them home again, so in and out every
            # 2 minutes). It counts until that phone is seen at home again, through Tailscale or on
            # the Wi-Fi under the same name, or for an hour without another answer from outside.
            out_phones = [d for d in tailnet_phones if self._out_via_tailscale(d, phones, now)]
            home = not out_phones and now - seen <= self.away_seconds and not away_at > seen + 60
            if out_phones:  # gone when that phone was last at home, not the one left behind
                seen = max(self._home_seen(d, phones) for d in out_phones) or seen
            if p is None:  # newly tracked: no log entry, we don't know when they came or went
                people[m["id"]] = {"home": home, "since": now if home else seen or now}
                continue
            if p["home"] != home:
                at = now if home else seen
                w = self.hub.providers.get("welcome") if self.hub else None
                if home and w:
                    try:
                        w.arrived(m["id"], m["name"], now - p["since"], self.state.get("resumed_at") or 0)
                    except Exception:  # a welcome mustn't get in the way of who's home
                        log.exception("presence: the welcome failed")
                p.update(home=home, since=at)
                append_log({"t": at, "person": m["id"], "event": "arrived" if home else "left"})
                log.info("presence: %s %s", m["name"], "came home" if home else "went out")
                changed = True
        return changed

    @staticmethod
    def _home_seen(ts: dict[str, Any], phones: list[dict[str, Any]]) -> float:
        """When a Tailscale phone was last seen at home: through Tailscale, or on the Wi-Fi as
        the same phone (names match bar spaces and dashes: "Pixel 9" and "Pixel-9")."""
        key = re.sub(r"[^a-z0-9]", "", (ts.get("name") or "").lower())
        twins = [d.get("last_seen") or 0 for d in phones if key and re.sub(r"[^a-z0-9]", "", (d.get("name") or "").lower()) == key]
        return max([ts.get("last_seen") or 0, *twins])

    def _out_via_tailscale(self, ts: dict[str, Any], phones: list[dict[str, Any]], now: float) -> bool:
        away = ts.get("away_at") or 0
        return away > self._home_seen(ts, phones) and now - away <= 3600

    def public(self, now: float) -> dict[str, Any]:
        names = {m["id"]: m["name"] for m in self.members()}
        people = [
            {"id": pid, "name": names.get(pid, pid), "home": p["home"], "since": p["since"]}
            for pid, p in self.state["people"].items()
            if pid in names
        ]
        return {
            "ok": not self.state.get("offline_since"),  # false: off the home network, so who's home isn't known
            "people": people,
            "anyone_home": any(p["home"] for p in people),
            "tracked": bool(people),
            # When the house became empty (everyone's latest departure), if it is.
            "empty_since": None if not people or any(p["home"] for p in people) else max(p["since"] for p in people),
        }


class Assign(BaseModel):
    person: str | None


@router.get("/tailscale", dependencies=admin)
async def list_tailscale(request: Request):
    """The tailnet's devices, for matching phones to people."""
    p: Presence | None = request.app.state.hub.providers.get("presence")
    if p is None:
        raise HTTPException(404, "Presence isn't enabled in config.yaml")
    peers = await tailnet()
    ts = p.state["tailscale"]
    out = []
    for k, peer in peers.items():
        d = ts.get(k, {})
        out.append({"id": k, **peer, "person": d.get("person"), "last_seen": d.get("last_seen"), "path": d.get("path"), "away_at": d.get("away_at")})
    for k, d in ts.items():  # assigned, but no longer on the tailnet
        if k not in peers and d.get("person"):
            out.append({"id": k, "name": d.get("name"), "ip": None, "os": None, "online": False, "person": d["person"], "last_seen": d.get("last_seen"), "path": None, "away_at": d.get("away_at")})
    out.sort(key=lambda d: (not d.get("person"), str(d.get("name")).lower()))
    return {"devices": out, "available": bool(peers)}


@router.put("/tailscale/{node}", dependencies=admin)
async def assign_tailscale(node: str, body: Assign, request: Request):
    p: Presence | None = request.app.state.hub.providers.get("presence")
    if p is None:
        raise HTTPException(404, "Presence isn't enabled in config.yaml")
    if body.person and body.person not in {m["id"] for m in p.members()}:
        raise HTTPException(400, "Unknown person")
    ts = p.state["tailscale"]
    if body.person:
        peers = await tailnet()
        if node not in peers and node not in ts:
            raise HTTPException(404, "No such Tailscale device")
        ts.setdefault(node, {}).update(person=body.person, name=(peers.get(node) or {}).get("name") or ts.get(node, {}).get("name"))
    elif node in ts:
        del ts[node]
    save_private_json(STATE_PATH, p.state)
    p.request_refresh()
    return {"ok": True}


@router.get("/devices", dependencies=admin)
def list_devices(request: Request):
    """Everything seen on the network, most recently seen first, for matching phones to people."""
    p: Presence | None = request.app.state.hub.providers.get("presence")
    if p is None:
        raise HTTPException(404, "Presence isn't enabled in config.yaml")
    devices = [{"mac": mac, **d} for mac, d in p.state["devices"].items()]
    devices.sort(key=lambda d: (not d.get("person"), -(d.get("last_seen") or 0)))
    return {"devices": devices, "members": [{"id": m["id"], "name": m["name"]} for m in p.members()]}


@router.put("/devices/{mac}", dependencies=admin)
async def assign(mac: str, body: Assign, request: Request):
    p: Presence | None = request.app.state.hub.providers.get("presence")
    if p is None:
        raise HTTPException(404, "Presence isn't enabled in config.yaml")
    """Say whose a device is. A phone not seen yet can be added by its MAC
    address (the phone's own Wi-Fi settings show it), in either 3a:30:... or
    3A-30-... form."""
    mac = mac.strip().lower().replace("-", ":")
    if not MAC.match(mac):
        raise HTTPException(400, "That isn't a MAC address (it looks like aa:bb:cc:dd:ee:03)")
    if body.person and body.person not in {m["id"] for m in p.members()}:
        raise HTTPException(400, "Unknown person")
    if mac not in p.state["devices"]:
        if not body.person:
            raise HTTPException(404, "No such device")
        p.state["devices"][mac] = {"person": None, "first_seen": time.time(), "last_seen": None, "name": None}
    p.state["devices"][mac]["person"] = body.person or None
    save_private_json(STATE_PATH, p.state)
    p.request_refresh()
    return {"ok": True}
