#!/usr/bin/env python3
"""Devices: per-service unblocks, Reset, the Shield left alone, and following devices by MAC.

No server, no network, fake AdGuard. Run:

    python scripts/test_devices.py

## What is being guarded

* **Unblocking one service on one device does exactly that** — group writes leave that
  service on that device alone and still reach everything else.
* **An unblock ends at the scheduled reset, or its own clock** — and the device goes
  back IN LINE with its group (a held switch, its peers, the rules' last word), never
  simply blocked: a 2-hour unblock ending at 22:00 must not block the one device while
  the evening's streaming is on for everyone else.
* **Reset clears every manual control** — holds, device unblocks, quick-action timers —
  and puts each switch back to the rules' last word, replayed from their records; a
  disabled rule's old decisions don't count; switches no rule has decided are left.
* **`unmanaged:` is absolute** — the Shield carries device_tv but no write reaches it.
* **Devices are followed by MAC** — the 2026-10-22 failure replayed: the TV's MAC turns
  up at the laptop's address; Warden moves the address to the TV, takes it off the
  laptop (a device it follows itself), and says so. A client it doesn't follow is
  reported, never overwritten.
* **Warnings without leases** — gone quiet; an address that now looks like a different
  kind of device.
* **Bringing a device under control** — a new AdGuard client in the group's tags, lined
  up with the group at once; or an existing client given the tags.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import sys
import tempfile
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path

with contextlib.suppress(Exception):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
TMP = Path(tempfile.mkdtemp(prefix="warden-devices-"))

from warden import leases as L                                         # noqa: E402
from warden.adguard.service import AdGuardService                      # noqa: E402
from warden.config import Settings                                     # noqa: E402
from warden.db import DB                                               # noqa: E402
from warden.devicewatch import DeviceWatch                             # noqa: E402
from warden.models import (                                            # noqa: E402
    ClientConfig, DeviceOverride, GroupConfig, HostConfig, NetworkConfig,
    ServiceConfig, ServiceState, WardenConfig, utcnow,
)
from warden.overrides import DeviceUnblocks                            # noqa: E402
from warden.reset import last_words, plan, reset                       # noqa: E402
from warden.rules.dispatch import Dispatcher                           # noqa: E402
from warden.rules.schema import SetGroupAction, SetServiceAction       # noqa: E402
from warden.rules.v2.spec import (                                     # noqa: E402
    ActionResult, Automation, Evaluation, RuleSpec, TriggerSpec,
)

PASS, FAIL = [], []
B, A = ServiceState.blocked, ServiceState.allowed


def check(name, got, want):
    if got == want:
        PASS.append(name)
        print(f"  PASS  {name}")
    else:
        FAIL.append(name)
        print(f"  FAIL  {name}\n          got  {got!r}\n          want {want!r}")


def check_true(name, got):
    check(name, bool(got), True)


SVCS = ["youtube", "netflix", "disneyplus"]


def config(**kw) -> WardenConfig:
    return WardenConfig(
        groups=[GroupConfig(name="kids", match_tags=["user_child"]),
                GroupConfig(name="tv", match_tags=["device_tv"])],
        clients=[ClientConfig(name="Living Room TV", group="tv", ids=["10.7.11.155"])],
        services=[ServiceConfig(id=s, name=s.title(), groups=["kids", "tv"]) for s in SVCS],
        unmanaged=["Shield"],
        hosts=[HostConfig(name="pfsense", address="10.7.11.2", user_env="X", password_env="Y")],
        network=NetworkConfig(**kw),
    )


async def make(tag: str, **net):
    settings = Settings(db_path=str(TMP / f"{tag}.db"), tz="Europe/London",
                        adguard_mode="fake")
    cfg = config(**net)
    db = DB(settings.db_path)
    ag = AdGuardService(settings, cfg)
    await ag.connect()
    ag.exemptions = lambda: db.live_unblocks(utcnow().isoformat())
    fake = ag._fake
    fake._clients["Living Room TV"]["blocked_services"] = list(SVCS)
    fake._clients["Living Room TV"]["tags"] = ["device_tv"]
    await fake.add_client({"name": "surfacelaptop7", "ids": ["10.7.11.54", "10.7.11.151"],
                           "tags": ["user_child"], "blocked_services": list(SVCS)})
    await fake.add_client({"name": "Asta iPad", "ids": ["10.7.11.31"],
                           "tags": ["user_child"], "blocked_services": list(SVCS)})
    await fake.add_client({"name": "Shield", "ids": ["10.7.11.30"], "tags": ["device_tv"],
                           "blocked_services": []})
    audits: list[tuple] = []

    async def audit(actor, action, target="", detail="", ok=True, ref=""):
        audits.append((actor, action, target, detail, ok))

    async def after_change(reason=""):
        return None

    ctx = types.SimpleNamespace(settings=settings, config=cfg, db=db, adguard=ag,
                                audit=audit, after_change=after_change, hosts=None,
                                querylog=None, engine=None)
    ctx.unblocks = DeviceUnblocks(ctx)
    ctx.dispatch = Dispatcher(ctx)
    await ctx.dispatch.start()
    return ctx, fake, audits


def blocked(fake, name):
    return sorted(fake._clients[name]["blocked_services"])


def record(ctx, aid, at, actions, enabled=True, name=None):
    """A rule's firing, as the engine stores it — what Reset replays."""
    if ctx.db.get_automation(aid) is None:
        ctx.db.upsert_automation(Automation(
            id=aid, name=name or aid, enabled=enabled,
            trigger=TriggerSpec(mode="text", text="x"), rule=RuleSpec(mode="always")))
    ctx.db.add_automation_evaluation(Evaluation(
        automation_id=aid, at=at, status="acted", mode="on",
        results=[ActionResult(action=a.model_dump(mode="json"), status="applied")
                 for a in actions]))


# ── 1. the Shield, and one service on one device ─────────────────────────────
async def test_unblocks():
    print("-- unmanaged, and per-service unblocks ------------------------------")
    ctx, fake, audits = await make("unblocks")
    groups = {c.name: c.group for c in await ctx.adguard.resolve_clients()}
    check("the Shield is in no group, though it carries device_tv", groups.get("Shield"), None)
    await ctx.adguard.set_group("tv", B)
    check("…so the 8pm switch-off never reaches it", blocked(fake, "Shield"), [])
    devs = {d.name: d for d in await ctx.adguard.list_devices()}
    check("…and the Devices page says it's left alone on purpose",
          (devs["Shield"].group, devs["Shield"].unmanaged), (None, True))

    await ctx.unblocks.unblock("Living Room TV", ["disneyplus"], "reset", "user:cliff")
    check("unblocking Disney+ on the TV allows just that",
          blocked(fake, "Living Room TV"), ["netflix", "youtube"])
    await ctx.adguard.set_group("tv", B)
    check("a group block leaves the unblocked service alone…",
          blocked(fake, "Living Room TV"), ["netflix", "youtube"])
    await ctx.adguard.set_group("tv", A)
    await ctx.adguard.set_service("tv", "youtube", B)
    check("…and still reaches the device's other services",
          blocked(fake, "Living Room TV"), ["youtube"])
    try:
        await ctx.unblocks.unblock("Living Room TV", ["tiktok"], "reset", "u")
        check("a service the group doesn't manage → refused", False, True)
    except ValueError:
        check("a service the group doesn't manage → refused", True, True)
    try:
        await ctx.unblocks.unblock("Shield", [], "reset", "u")
        check("the Shield can't be unblocked — it isn't managed", False, True)
    except ValueError:
        check("the Shield can't be unblocked — it isn't managed", True, True)
    try:
        await ctx.unblocks.unblock("Living Room TV", [], "forever", "u")
        check("there is no 'forever' any more", False, True)
    except ValueError:
        check("there is no 'forever' any more", True, True)
    u = ctx.db.list_unblocks()
    check("one row per device and service, until the reset",
          [(x.client, x.service, x.until) for x in u], [("Living Room TV", "disneyplus", "reset")])
    check_true("…with a 04:00 safety net", u[0].expires_at > utcnow().isoformat())


async def test_endings():
    print("-- how an unblock ends: the reset, or its clock — then back in line --")
    ctx, fake, audits = await make("endings")
    await ctx.unblocks.unblock("Living Room TV", ["disneyplus"], "reset", "user:cliff")
    await ctx.dispatch.execute(SetGroupAction(group="tv", state=B), fired_by="reset")
    check("the 8pm switch-off (a reset write) ends it and blocks the TV too",
          (ctx.db.list_unblocks(), blocked(fake, "Living Room TV")), ([], sorted(SVCS)))
    check_true("…and says which unblock it ended",
               any(a[1] == "device.unblock_ended" and "disneyplus on Living Room TV" in a[3]
                   for a in audits))

    await ctx.unblocks.unblock("Living Room TV", ["disneyplus"], "reset", "user:cliff")
    await ctx.dispatch.execute(SetGroupAction(group="tv", state=B), fired_by="signal")
    check("a rule reacting to data (respects holds) doesn't end it",
          [u.service for u in ctx.db.list_unblocks()], ["disneyplus"])

    # the 2-hour one runs out while the kids' streaming is on for the evening
    kids = await make("endings-kids")
    k, kfake, _ = kids
    await k.adguard.set_service("kids", "youtube", A)              # 21:15: streaming on
    await k.unblocks.unblock("surfacelaptop7", ["netflix"], "2h", "user:cliff")
    row = k.db.list_unblocks()[0]
    k.db.add_unblock(row.model_copy(update={"expires_at": utcnow().isoformat()}))
    await asyncio.sleep(0.01)
    check("a 2-hour unblock past its time is swept", await k.unblocks.sweep(), 1)
    check("…and the laptop goes back IN LINE with the kids (peers: netflix blocked, "
          "youtube allowed) — not blocked outright",
          blocked(kfake, "surfacelaptop7"), ["disneyplus", "netflix"])

    # a held switch outranks the peers
    k.db.pin_switch("kids", "netflix", "allowed", "user:cliff",
                    (utcnow() + timedelta(hours=3)).isoformat())
    await k.unblocks.unblock("surfacelaptop7", ["netflix"], "reset", "u")
    changed = await k.unblocks.reblock("surfacelaptop7", ["netflix"], "user:cliff")
    check("re-blocking by hand with the group's switch held 'allowed' follows the hold",
          ("netflix" in blocked(kfake, "surfacelaptop7"), changed), (False, []))

    # the old model, converted once
    ctx.db.upsert_override(DeviceOverride(client="Shield", created_at="x", expires_at=None))
    ctx.db.upsert_override(DeviceOverride(client="Living Room TV", created_at="x",
                                          expires_at=None, actor="user:cliff"))
    n = await ctx.unblocks.migrate_legacy()
    check("old whole-device overrides: both read and removed", (n, ctx.db.list_overrides()),
          (2, []))
    check("…the TV's becomes per-service unblocks until the next reset, the Shield's goes",
          sorted((u.client, u.service) for u in ctx.db.list_unblocks()),
          sorted(("Living Room TV", s) for s in SVCS))


# ── 2. Reset ──────────────────────────────────────────────────────────────────
async def test_reset():
    print("-- Reset: every manual control away, back to the rules' last word ---")
    ctx, fake, audits = await make("reset")
    t = datetime.now(timezone.utc)
    record(ctx, "seed-1", t - timedelta(hours=3), [SetGroupAction(group="kids", state=B),
                                                   SetGroupAction(group="tv", state=B)],
           name="8pm switch-off")
    record(ctx, "streaming", t - timedelta(hours=1),
           [SetServiceAction(group="kids", service="youtube", state=A)],
           name="9.15pm streaming on")
    record(ctx, "old", t - timedelta(minutes=30),
           [SetGroupAction(group="tv", state=A)], enabled=False, name="a switched-off rule")
    switches, devices = await last_words(ctx)
    check("the last word per switch, oldest first, later wins",
          (switches[("kids", "youtube")].state, switches[("kids", "netflix")].state,
           switches[("tv", "youtube")].state), (A, B, B))
    check("…a disabled rule's decisions don't count",
          switches[("tv", "youtube")].by, "seed-1")

    # the morning's pile-up: TV switches by hand, a device unblock, a 2h quick action
    await ctx.adguard.set_group("tv", A)
    ctx.db.pin_switch("tv", "youtube", "allowed", "user:asta",
                      (t + timedelta(hours=5)).isoformat())
    await ctx.unblocks.unblock("surfacelaptop7", ["disneyplus"], "reset", "user:asta")
    ctx.dispatch.arm_quick_revert("streaming_on_2h", "Streaming on (2h)",
                                  [("kids", "netflix", B)], 120)
    p = await plan(ctx)
    check("the preview counts what will be cleared",
          (len(p["holds"]), len(p["unblocks"]), len(p["timers"])), (1, 1, 1))
    check("…and lists what will change, and why",
          sorted((c["device"], c["service"], c["to"]) for c in p["changes"]),
          sorted([("Living Room TV", s, "blocked") for s in SVCS]
                 + [("surfacelaptop7", "disneyplus", "blocked"),
                    ("surfacelaptop7", "youtube", "allowed"),
                    ("Asta iPad", "youtube", "allowed")]))
    check("the preview changed nothing", blocked(fake, "Living Room TV"), [])

    await reset(ctx, "user:cliff")
    check("Reset: holds, unblocks and timers all gone",
          (ctx.db.active_pins(utcnow().isoformat()), ctx.db.list_unblocks(),
           ctx.dispatch.pending_quick_reverts()), ({}, [], []))
    check("…the TV back to the 8pm switch-off", blocked(fake, "Living Room TV"), sorted(SVCS))
    check("…the laptop back to 'streaming on' (YouTube) with the rest blocked",
          blocked(fake, "surfacelaptop7"), ["disneyplus", "netflix"])
    check("…the Shield untouched", blocked(fake, "Shield"), [])
    line = next(a for a in audits if a[1] == "reset")
    check_true("…one line in the feed, naming what it cleared and which rules it followed",
               "1 hand-set switch" in line[3] and "8pm switch-off" in line[3])
    p2 = await plan(ctx)
    check("a second Reset has nothing to do", (p2["changes"], p2["holds"]), ([], []))


# ── 3. leases ─────────────────────────────────────────────────────────────────
ISC = """
lease 10.7.11.155 {
  starts 3 2026/10/21 08:00:00;
  ends 3 2026/10/22 08:00:00;
  binding state free;
  hardware ethernet AA:BB:CC:00:00:01;
  client-hostname "samsung";
}
lease 10.7.11.151 {
  starts 3 2026/10/22 18:00:00;
  ends never;
  binding state active;
  hardware ethernet aa:bb:cc:00:00:01;
  client-hostname "samsung";
}
lease 10.7.11.54 {
  starts 3 2026/11/04 07:00:00;
  ends never;
  binding state active;
  hardware ethernet 11:22:33:44:55:66;
  client-hostname "surface";
}
"""
KEA = ("address,hwaddr,client_id,valid_lifetime,expire,subnet_id,fqdn_fwd,fqdn_rev,"
       "hostname,state,user_context,pool_id\n"
       "10.7.11.166,da:00:00:00:00:09,,7200,4102444800,1,0,0,fire-tablet.home.arpa,0,,0\n"
       "10.7.11.170,de:ad:be:ef:00:01,,7200,1000,1,0,0,astasurface,0,,0\n")
NAMES = """
local-data: "surface.home.arpa. 240000 IN A 10.7.11.54"
local-data: "54.11.7.10.in-addr.arpa. 240000 IN PTR surface.home.arpa."
local-data: "surface.home.arpa. 240000 IN A 10.7.11.170"
local-data: "170.11.7.10.in-addr.arpa. 240000 IN PTR surface.home.arpa."
local-data: "AP-036614123657.home.arpa. 240000 IN A 10.7.11.184"
local-data: "184.11.7.10.in-addr.arpa. 240000 IN PTR AP-036614123657.home.arpa."
local-data: "printer.home.arpa. 240000 IN A 10.7.11.99"
"""
ARP = ("? (10.7.11.30) at 00:04:4b:00:00:30 on igb1 expires in 1135 seconds [ethernet]\n"
       "? (10.7.11.2) at 00:00:00:00:00:02 on igb1 permanent [ethernet]\n"
       "? (10.7.11.99) at (incomplete) on igb1 expired [ethernet]\n")


def test_leases():
    print("-- leases: ISC, Kea and ARP ------------------------------------------")
    isc = {l.ip: l for l in L.parse_isc(ISC)}
    check("ISC: an ended/free lease is not holding its address", isc["10.7.11.155"].active,
          False)
    check("…the active one is, MAC normalised, hostname kept",
          (isc["10.7.11.151"].active, isc["10.7.11.151"].mac, isc["10.7.11.151"].hostname),
          (True, "aa:bb:cc:00:00:01", "samsung"))
    kea = {l.ip: l for l in L.parse_kea(KEA)}
    check("Kea: a live lease, hostname without the domain",
          (kea["10.7.11.166"].active, kea["10.7.11.166"].hostname), (True, "fire-tablet"))
    check("…an expired one isn't live", kea["10.7.11.170"].active, False)
    arp = L.parse_arp(ARP)
    check("ARP: the router's own and incomplete entries skipped",
          [(a.ip, a.mac) for a in arp], [("10.7.11.30", "00:04:4b:00:00:30")])
    out = (f"{L._ISC_MARK}\n{ISC}\n{L._KEA_MARK}\n\n{L._ARP_MARK}\n{ARP}")
    leases, server = L.parse_output(out)
    check("the whole command's output: ISC leases plus ARP for the rest",
          (server, sorted(l.ip for l in leases if l.active)),
          ("isc", ["10.7.11.151", "10.7.11.30", "10.7.11.54"]))
    both = f"{L._ISC_MARK}\n{ISC}\n{L._KEA_MARK}\n{KEA}\n{L._ARP_MARK}\n"
    check("Kea wins when both files are there (a migrated box keeps the old one)",
          L.parse_output(both)[1], "kea")
    check("MAC spellings", (L.norm_mac("AA-BB-CC-1-2-3"), L.norm_mac("nope")),
          ("aa:bb:cc:01:02:03", None))
    check("a phone's private Wi-Fi address is recognised",
          (L.randomised("da:00:00:00:00:09"), L.randomised("00:04:4b:00:00:30")), (True, False))
    check_true("the command runs under /bin/sh (a pfSense shell account is tcsh)",
               L.COMMAND.startswith("/bin/sh -c "))
    check_true("…and reads pfSense's registered names", L.NAMES_FILE in L.COMMAND)

    # pfSense 2.9's resolver registrations — the live names (Kea's file went stale)
    names = L.parse_names(NAMES)
    check("registered names: PTR per address, A fills the gaps, first label, lower case",
          names, {"10.7.11.54": "surface", "10.7.11.170": "surface",
                  "10.7.11.184": "ap-036614123657", "10.7.11.99": "printer"})
    stale = ("address,hwaddr,client_id,valid_lifetime,expire,subnet_id,fqdn_fwd,fqdn_rev,"
             "hostname,state,user_context,pool_id\n"
             "10.7.11.170,70:a8:d3:77:be:b5,,720000,1000,1,0,0,astasurface,0,,0\n")
    out = (f"{L._ISC_MARK}\n{L._KEA_MARK}\n{stale}{L._NAMES_MARK}\n{NAMES}\n"
           f"{L._ARP_MARK}\n? (10.7.11.170) at a0:4a:5e:e6:45:fd on igc2 expires in 900 "
           f"seconds [ethernet]\n")
    leases, server = L.parse_output(out)
    check("a Kea file with nothing live in it doesn't count: ARP, named by pfSense",
          (server, [(l.ip, l.mac, l.hostname, l.source) for l in leases if l.active]),
          ("arp", [("10.7.11.170", "a0:4a:5e:e6:45:fd", "surface", "arp")]))
    check("…and the stale lease's old name (astasurface) is not what .170 is called",
          [l.hostname for l in leases if l.ip == "10.7.11.170" and l.active], ["surface"])
    check("sections cut right even with a mark missing (an older command)",
          L.parse_output(f"{L._KEA_MARK}\n{KEA}\n{L._ARP_MARK}\n{ARP}")[1], "kea")


# ── 4. following, warnings, sorting ──────────────────────────────────────────
class FakeQuerylog:
    def __init__(self, book):
        self.book = book

    def address_book(self):
        return self.book


def lease(ip, mac, host="", active=True, source="dhcp"):
    return L.Lease(ip, mac, host, active, source=source)


async def test_follow():
    print("-- following by MAC: the 22 October failure, replayed --------------")
    ctx, fake, audits = await make("follow", leases_host="pfsense")
    tv_mac, dock_mac, wifi_mac = "aa:bb:cc:00:00:01", "11:22:33:44:55:66", "11:22:33:44:55:77"
    watch = DeviceWatch(ctx)
    watch._read_leases = _no_read                     # leases set by hand below
    # before: TV at .155, the laptop on its dock (.54) and WiFi (.151)
    watch.leases = [lease("10.7.11.155", tv_mac, "samsung"),
                    lease("10.7.11.54", dock_mac, "surface"),
                    lease("10.7.11.151", wifi_mac, "surface")]
    ctx.querylog = FakeQuerylog({})
    await watch.run()
    ids = ctx.db.list_identities()
    check("first sight: each device bound to its MAC(s) and hostname",
          (ids["Living Room TV"]["macs"], sorted(ids["surfacelaptop7"]["macs"]),
           ids["surfacelaptop7"]["hostname"]),
          ([tv_mac], sorted([dock_mac, wifi_mac]), "surface"))
    check("…and nothing moved", [a for a in audits if a[1] == "device.moved"], [])

    # 22 Oct: the laptop's WiFi lease lapses, the TV is given .151
    watch.leases = [lease("10.7.11.151", tv_mac, "samsung"),
                    lease("10.7.11.54", dock_mac, "surface")]
    res = await watch.run()
    check("the TV is followed to .151", fake._clients["Living Room TV"]["ids"], ["10.7.11.151"])
    check("…which is taken off the laptop (a device Warden follows itself)",
          fake._clients["surfacelaptop7"]["ids"], ["10.7.11.54"])
    check_true("…and the feed says so",
               any(a[1] == "device.moved" and a[2] == "Living Room TV" and "10.7.11.155 → "
                   "10.7.11.151" in a[3] for a in audits))
    check("…one move reported", [m["device"] for m in res["moves"]], ["Living Room TV"])

    # the laptop's WiFi comes back on a new address, same hostname
    watch.leases.append(lease("10.7.11.160", wifi_mac, "surface"))
    await watch.run()
    check("the laptop's WiFi adapter is followed to its new address",
          sorted(fake._clients["surfacelaptop7"]["ids"]), ["10.7.11.160", "10.7.11.54"])

    # a brand-new adapter announcing the laptop's distinctive hostname
    watch.leases.append(lease("10.7.11.161", "11:22:33:44:55:88", "surface"))
    await watch.run()
    check("a new adapter with the laptop's hostname is adopted",
          sorted(fake._clients["surfacelaptop7"]["ids"]),
          ["10.7.11.160", "10.7.11.161", "10.7.11.54"])
    # …but a generic hostname proves nothing
    watch.leases.append(lease("10.7.11.162", "aa:bb:cc:00:00:02", "samsung"))
    await watch.run()
    check("…while a second 'samsung' is NOT taken for the TV",
          fake._clients["Living Room TV"]["ids"], ["10.7.11.151"])

    # an address a client Warden doesn't follow still claims
    await fake.add_client({"name": "Occulus Quest", "ids": ["10.7.11.176"], "tags": []})
    watch.leases = [lease("10.7.11.176", tv_mac, "samsung"),
                    lease("10.7.11.54", dock_mac, "surface")]
    await watch.run()
    check("an address held by a client Warden doesn't follow is not taken",
          (fake._clients["Living Room TV"]["ids"], fake._clients["Occulus Quest"]["ids"]),
          (["10.7.11.151"], ["10.7.11.176"]))
    check_true("…it's reported instead, with the fix offered",
               any(i["kind"] == "cant_follow" and i["device"] == "Living Room TV"
                   for i in watch.issues))
    out = await watch.move("Living Room TV", "10.7.11.176", "user:cliff")
    check("the one-click move takes it, from that client",
          (fake._clients["Living Room TV"]["ids"], out["taken_from"],
           fake._clients["Occulus Quest"]["ids"]),
          (["10.7.11.176"], "Occulus Quest", []))


async def test_dock():
    print("-- docks: known by name, never by the dock's MAC (6 November, replayed) --")
    ctx, fake, audits = await make("dock", leases_host="pfsense")
    wifi, asta_dock = "78:86:2e:3d:25:38", "a0:4a:5e:e6:45:fd"
    fake._clients["surfacelaptop7"]["ids"] = ["10.7.11.54"]
    watch = DeviceWatch(ctx)
    watch._read_leases = _no_read
    ctx.querylog = FakeQuerylog({})
    laptop = lambda: sorted(fake._clients["surfacelaptop7"]["ids"])           # noqa: E731
    holders = lambda ip: [n for n, c in fake._clients.items() if ip in c["ids"]]  # noqa: E731

    # Asta's work laptop on her dock; Luke's laptop on WiFi at .54
    watch.leases = [lease("10.7.11.54", wifi, source="arp"),
                    lease("10.7.11.170", asta_dock, source="arp")]
    watch.names = {"10.7.11.54": "surface", "10.7.11.170": "ap-036614123657"}
    await watch.run()
    ident = ctx.db.list_identities()["surfacelaptop7"]
    check("first sight: the laptop is bound to its WiFi MAC and its name",
          (ident["macs"], ident["hostname"]), ([wifi], "surface"))
    check("…Asta's dock address is nobody's", holders("10.7.11.170"), [])

    # 17:59 — Luke plugs his laptop into Asta's dock: the dock's MAC, his name
    watch.names["10.7.11.170"] = "surface"
    await watch.run()
    check("his laptop is followed onto Asta's dock, by name", laptop(),
          ["10.7.11.170", "10.7.11.54"])
    check_true("…and the feed says how",
               any(a[1] == "device.moved" and "by name “surface”" in a[3] for a in audits))
    check("…so the kids' blocks reach him there",
          blocked(fake, "surfacelaptop7"), sorted(SVCS))

    # 19:25 — off the dock, back on WiFi; the registration lingers, nobody else has .170
    watch.leases = [lease("10.7.11.54", wifi, source="arp")]
    await watch.run()
    check("off the dock: nothing changes while .170 is still registered to him", laptop(),
          ["10.7.11.170", "10.7.11.54"])

    # Asta docks her work laptop: .170 registers as hers
    watch.leases = [lease("10.7.11.54", wifi, source="arp"),
                    lease("10.7.11.170", asta_dock, source="arp")]
    watch.names["10.7.11.170"] = "ap-036614123657"
    await watch.run()
    check("Asta docks: .170 is given up at once — her laptop never gets his rules",
          (laptop(), holders("10.7.11.170")), (["10.7.11.54"], []))
    check_true("…and the feed says whose it is now",
               any(a[1] == "device.moved" and "gave up 10.7.11.170 (now “ap-036614123657”)"
                   in a[3] for a in audits))

    # even with the dock's MAC wrongly bound to the laptop, the name wins
    ctx.db.set_identity("surfacelaptop7", macs=[wifi, asta_dock], hostname="surface",
                        kind="Windows PC")
    await watch.run()
    check("a dock MAC bound to the laptop still can't take Asta's registered address",
          (laptop(), holders("10.7.11.170")), (["10.7.11.54"], []))

    # the laptop switched off, and the one address it had is now someone else's
    fake._clients["surfacelaptop7"]["ids"] = ["10.7.11.170"]
    ctx.db.set_identity("surfacelaptop7", macs=[wifi], hostname="surface", kind="Windows PC")
    watch.leases = [lease("10.7.11.170", asta_dock, source="arp")]
    watch.names = {"10.7.11.170": "ap-036614123657"}
    await watch.run()
    check("every address it had is another device's: parked on its own MAC, address freed",
          (laptop(), holders("10.7.11.170")), ([wifi], []))
    # and picked up again the moment it registers anywhere
    watch.leases = [lease("10.7.11.54", wifi, source="arp")]
    watch.names = {"10.7.11.54": "surface", "10.7.11.170": "ap-036614123657"}
    await watch.run()
    check("…and found again when it's back", laptop(), sorted([wifi, "10.7.11.54"]))

    # a generic name is never followed by name alone
    watch.names["10.7.11.190"] = "samsung"
    await watch.run()
    check("a second 'samsung' registration is not taken for the TV",
          "10.7.11.190" in fake._clients["Living Room TV"]["ids"], False)


async def _no_read():
    return None


async def test_warnings():
    print("-- warnings without leases ------------------------------------------")
    ctx, fake, audits = await make("warn")
    old = (utcnow() - timedelta(days=13)).isoformat()
    fresh = utcnow().isoformat()
    ctx.querylog = FakeQuerylog({
        "10.7.11.155": {"client": "10.7.11.155", "last_seen": old, "lookups": 900,
                        "hints": {"Samsung TV": 600}},
        "10.7.11.54": {"client": "10.7.11.54", "last_seen": fresh, "lookups": 500,
                       "hints": {"Windows PC": 300}},
        "10.7.11.151": {"client": "10.7.11.151", "last_seen": fresh, "lookups": 700,
                        "hints": {"Windows PC": 40}},
        "10.7.11.31": {"client": "10.7.11.31", "last_seen": fresh, "hints": {}},
        "10.7.11.166": {"client": "10.7.11.166", "last_seen": fresh, "lookups": 300,
                        "hints": {"Fire TV / Fire tablet": 50}},
        "10.7.11.50": {"client": "10.7.11.50", "last_seen": fresh, "lookups": 9,
                       "hints": {"Printer": 5}},
    })
    fake._auto_clients = [{"ip": "10.7.11.151", "name": "samsung.home.arpa", "source": "rDNS"},
                          {"ip": "10.7.11.155", "name": "samsung.home.arpa", "source": "rDNS"},
                          {"ip": "10.7.11.54", "name": "surface.home.arpa", "source": "rDNS"},
                          {"ip": "10.7.11.166", "name": "", "source": "ARP"}]
    watch = DeviceWatch(ctx)
    await watch.run()                                   # binds: laptop = Windows PC
    kinds = {n: d["kind"] for n, d in ctx.db.list_identities().items()}
    check("bound with what each looks like", (kinds["surfacelaptop7"], kinds["Living Room TV"]),
          ("Windows PC", "Samsung TV"))
    silent = [i for i in watch.issues if i["kind"] == "silent"]
    check("the TV, quiet for 13 days at .155, is reported",
          [i["device"] for i in silent], ["Living Room TV"])
    # the TV takes the laptop's WiFi address
    ctx.querylog.book["10.7.11.151"]["hints"] = {"Windows PC": 40, "Samsung TV": 900}
    await watch.run()
    diff = [i for i in watch.issues if i["kind"] == "looks_different"]
    check("an address of the laptop's that now looks like a Samsung TV is reported",
          [(i["device"], i["ip"]) for i in diff], [("surfacelaptop7", "10.7.11.151")])
    check("no warning for a device behaving as it always did",
          [i for i in watch.issues if i["device"] == "Asta iPad"], [])

    v = await watch.view()
    check("'to sort' lists the unknown addresses, watchable ones first",
          [u["ip"] for u in v["unknown"]], ["10.7.11.166", "10.7.11.50"])
    check("…with what they look like", v["unknown"][0]["looks_like"], "Fire TV / Fire tablet")
    await watch.ignore("ip:10.7.11.50", "the office printer", "user:cliff")
    v = await watch.view()
    check("'leave alone' takes it off the list",
          ([u["ip"] for u in v["unknown"]], [u["ip"] for u in v["ignored"]]),
          (["10.7.11.166"], ["10.7.11.50"]))

    out = await watch.manage(ip="10.7.11.166", group="tv", name="Fire TV", who="user:cliff")
    c = fake._clients["Fire TV"]
    check("bringing it under control: a new AdGuard client with the TV group's tag",
          (c["ids"], c["tags"]), (["10.7.11.166"], ["device_tv"]))
    groups = {x.name: x.group for x in await ctx.adguard.resolve_clients()}
    check("…which puts it in the TV group", groups.get("Fire TV"), "tv")
    check_true("…lined up with the group straight away (blocked, like the TV)",
               set(SVCS) <= set(c["blocked_services"]))
    check("…and it's off the to-sort list",
          [u["ip"] for u in (await watch.view())["unknown"]], [])
    await fake.add_client({"name": "Asta Surface", "ids": ["10.7.11.170"], "tags": []})
    await watch.manage(ip="", client="Asta Surface", group="kids", who="user:cliff")
    check("an existing AdGuard client is brought in by giving it the group's tag",
          {x.name: x.group for x in await ctx.adguard.resolve_clients()}.get("Asta Surface"),
          "kids")
    try:
        await watch.manage(ip="10.7.11.54", group="kids", name="x", who="u")
        check("an address another client has can't become a new device", False, True)
    except ValueError:
        check("an address another client has can't become a new device", True, True)
    try:
        await watch.manage(ip="", client="Shield", group="tv", who="u")
        check("an unmanaged: device can't be brought in from here", False, True)
    except ValueError:
        check("an unmanaged: device can't be brought in from here", True, True)


def test_api():
    print("-- the API: parents only -------------------------------------------")
    import os
    os.environ.update({
        "WARDEN_DB": str(TMP / "api.db"), "ADGUARD_MODE": "fake", "ADGUARD_USER": "",
        "ADGUARD_PASS": "", "WARDEN_LLM": "off", "ANTHROPIC_API_KEY": "",
        "WARDEN_USERS": "cliff:cliff-pw", "WARDEN_KIDS": "luke:luke-pw",
        "WARDEN_USERNAME": "admin", "WARDEN_PASSWORD": "", "WARDEN_SECRET": "pinned",
        "WARDEN_PUBLIC_VIEW": "1"})
    from fastapi.testclient import TestClient
    from warden.main import build_app
    app = build_app()
    anon = TestClient(app)
    for method, path in (("GET", "/api/devices"), ("GET", "/api/actions/reset"),
                         ("POST", "/api/actions/reset"), ("POST", "/api/devices/unblock"),
                         ("POST", "/api/devices/manage"), ("POST", "/api/devices/move")):
        check(f"{method} {path}, signed out → 401",
              anon.request(method, path, json={}).status_code, 401)
    # No `with`: the lifespan stays unrun — it would start the real scanner-folder
    # watcher and source polls from this machine.
    parent = TestClient(app)
    if True:
        parent.post("/login", data={"username": "cliff", "password": "cliff-pw"},
                    follow_redirects=False)
        r = parent.get("/api/devices")
        check("a parent reads the Devices page", r.status_code, 200)
        body = r.json()
        check_true("…with the to-sort list and the watch's status",
                   "unknown" in body and "watch" in body)
        check("…each device's switches listed by group",
              sorted(body["groups"]), sorted(g.name for g in app.state.ctx.config.groups))
        r = parent.get("/api/actions/reset")
        check("…the Reset preview", r.status_code, 200)
        r = parent.post("/api/devices/unblock", json={"client": "nope", "services": []})
        check("unblocking a device Warden doesn't manage → 400", r.status_code, 400)
        r = parent.post("/api/actions/reset")
        check("Reset", (r.status_code, sorted(r.json())[:3]),
              (200, ["changes", "failed", "holds"]))
        state = parent.get("/api/state").json()
        check_true("/api/state carries device unblocks alongside the holds",
                   "unblocks" in state and "holds" in state)


async def main():
    await test_unblocks()
    await test_endings()
    await test_reset()
    test_leases()
    await test_follow()
    await test_dock()
    await test_warnings()
    test_api()
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    if FAIL:
        sys.exit(1)


if __name__ == "__main__":
    asyncio.run(main())
