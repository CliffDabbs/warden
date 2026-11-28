#!/usr/bin/env python3
"""Timeouts: one service taken away from one child for a run of days, the work still expected.

No server, no network, no LLM, fake AdGuard. Run:

    python scripts/test_timeouts.py

## What is being guarded

* **Nothing opens the switch while it stands.** A rule's set_group "everything back on",
  a rule's set_service, a hand-set switch, a quick action, a device unblock, Reset: the
  timeout's service stays blocked on every device in its groups, the other services
  move as asked, and each caller's note says what it kept.
* **Every evening, a day without the work adds a day** — judged once per local day, by
  the WORK RULE's own verdict that day (any true = done); a dry test run or yesterday's
  verdict doesn't count; a timeout started after the evening check waits for tomorrow.
* **It lifts on its day**, and an early end puts the switch back to the rules' last
  word, as Reset would — never simply "allowed".
* **The API**: parents only for the reasons and the writes; the child's strip and the
  dashboard carry what and until when, never the reason.
"""
from __future__ import annotations

import asyncio
import contextlib
import os
import sys
import tempfile
import types
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

with contextlib.suppress(Exception):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
TMP = Path(tempfile.mkdtemp(prefix="warden-timeouts-"))

# Set BEFORE importing warden.main (the API part): build_app() reads the environment
# at import time and load_dotenv never overrides what is already set.
os.environ.update({
    "WARDEN_DB": str(TMP / "api.db"), "ADGUARD_MODE": "fake",
    "ADGUARD_USER": "", "ADGUARD_PASS": "", "WARDEN_LLM": "off", "ANTHROPIC_API_KEY": "",
    "WARDEN_USERS": "cliff:cliff-pw", "WARDEN_USERNAME": "admin", "WARDEN_PASSWORD": "",
    "WARDEN_SECRET": "test-secret-pinned", "WARDEN_PUBLIC_VIEW": "1",
})

from warden.adguard.service import AdGuardService                      # noqa: E402
from warden.config import Settings                                     # noqa: E402
from warden.db import DB                                               # noqa: E402
from warden.models import (                                            # noqa: E402
    ClientConfig, GroupConfig, ServiceConfig, ServiceState, SubjectConfig, WardenConfig,
    utcnow,
)
from warden.overrides import DeviceUnblocks                            # noqa: E402
from warden.reset import plan, reset                                   # noqa: E402
from warden.rules.dispatch import Dispatcher                           # noqa: E402
from warden.rules.schema import (                                      # noqa: E402
    SetClientAction, SetGroupAction, SetServiceAction,
)
from warden.rules.v2.spec import (                                     # noqa: E402
    ActionResult, Automation, Evaluation, RuleSpec, TriggerSpec, Verdict,
)
from warden.timeouts import Timeouts                                   # noqa: E402

PASS, FAIL = [], []
B, A = ServiceState.blocked, ServiceState.allowed
LONDON = ZoneInfo("Europe/London")
SVCS = ["youtube", "netflix", "disneyplus"]


def check(name, got, want):
    if got == want:
        PASS.append(name)
        print(f"  PASS  {name}")
    else:
        FAIL.append(name)
        print(f"  FAIL  {name}\n          got  {got!r}\n          want {want!r}")


def check_true(name, got):
    check(name, bool(got), True)


def config() -> WardenConfig:
    return WardenConfig(
        groups=[GroupConfig(name="kids", match_tags=["user_child"]),
                GroupConfig(name="tv", match_tags=["device_tv"])],
        clients=[ClientConfig(name="Living Room TV", group="tv", ids=["10.7.11.151"])],
        services=[ServiceConfig(id=s, name=s.title(), groups=["kids", "tv"]) for s in SVCS],
        subjects=[SubjectConfig(id="luke", name="Luke Dabbs"),
                  SubjectConfig(id="asta", name="Asta Dabbs")],
        unmanaged=["Shield"],
    )


class Clock:
    """A local wall clock the test moves by hand."""
    def __init__(self, at: datetime) -> None:
        self.at = at

    def set(self, day: date, hhmm: str) -> None:
        hh, mm = hhmm.split(":")
        self.at = datetime.combine(day, time(int(hh), int(mm)), LONDON)


async def make(tag: str, clock: Clock):
    settings = Settings(db_path=str(TMP / f"{tag}.db"), tz="Europe/London",
                        adguard_mode="fake")
    cfg = config()
    db = DB(settings.db_path)
    ag = AdGuardService(settings, cfg)
    await ag.connect()
    ag.exemptions = lambda: db.live_unblocks(utcnow().isoformat())
    fake = ag._fake
    fake._clients["Living Room TV"]["blocked_services"] = list(SVCS)
    fake._clients["Living Room TV"]["tags"] = ["device_tv"]
    await fake.add_client({"name": "surfacelaptop7", "ids": ["10.7.11.54"],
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
    ctx.timeouts = Timeouts(ctx)
    ctx.timeouts.now = lambda: clock.at
    ag.banned = ctx.timeouts.banned
    ag.spared = lambda: db.live_unblocks(utcnow().isoformat(), despite_only=True)
    return ctx, fake, audits


def blocked(fake, name):
    return sorted(fake._clients[name]["blocked_services"])


def verdict(ctx, aid, at: datetime, value, mode="on", enabled=True):
    """The work rule judging, as the engine records it."""
    if ctx.db.get_automation(aid) is None:
        ctx.db.upsert_automation(Automation(
            id=aid, name="Screens follow Luke's daily work", enabled=enabled,
            trigger=TriggerSpec(mode="text", text="x"), rule=RuleSpec(mode="always")))
    ctx.db.add_automation_evaluation(Evaluation(
        automation_id=aid, at=at.astimezone(timezone.utc), status="acted", mode=mode,
        verdict=Verdict(value=value, by="judge")))


def word(ctx, aid, at: datetime, actions, name="x"):
    """A rule's firing with results — what Reset and a release replay."""
    if ctx.db.get_automation(aid) is None:
        ctx.db.upsert_automation(Automation(
            id=aid, name=name, enabled=True,
            trigger=TriggerSpec(mode="text", text="x"), rule=RuleSpec(mode="always")))
    ctx.db.add_automation_evaluation(Evaluation(
        automation_id=aid, at=at.astimezone(timezone.utc), status="acted", mode="on",
        results=[ActionResult(action=a.model_dump(mode="json"), status="applied")
                 for a in actions]))


# ── 1. nothing opens the switch ──────────────────────────────────────────────
async def test_holds_shut():
    print("-- a timeout holds the switch shut through everything ---------------")
    day = date(2026, 11, 16)                       # a Monday
    clock = Clock(datetime.combine(day, time(17, 0), LONDON))
    ctx, fake, audits = await make("shut", clock)
    tmo = ctx.timeouts
    ag = ctx.adguard

    # the house as it would be at 5pm with the work done: everything on
    await ag.set_group("kids", A)
    await ag.set_group("tv", A)
    ctx.db.pin_switch("kids", "youtube", "allowed", "user:asta", "2099-01-01T00:00:00+00:00")
    await ctx.unblocks.unblock("Living Room TV", ["youtube"], "reset", "user:asta")
    check("(before: youtube allowed everywhere)",
          [blocked(fake, n) for n in ("surfacelaptop7", "Asta iPad", "Living Room TV")],
          [[], [], []])

    t = await tmo.start_timeout("luke", "youtube", 5, "warned twice about it", "user:cliff")
    check("5 days from Mon 16 Nov: back on Saturday 21st", t.until, "2026-11-21")
    check("…in every group that has the switch", t.groups, ["kids", "tv"])
    check("…youtube blocked on every device in them, the rest untouched",
          [blocked(fake, n) for n in ("surfacelaptop7", "Asta iPad", "Living Room TV", "Shield")],
          [["youtube"], ["youtube"], ["youtube"], []])
    check("…the hand-set hold on it is gone", ctx.db.active_pins(utcnow().isoformat()), {})
    check("…and the TV's device unblock of it", ctx.db.list_unblocks(), [])
    check("…what the write layer refuses to open", tmo.banned(),
          {"kids": {"youtube"}, "tv": {"youtube"}})
    check_true("…a line in the feed, with the reason and the rule", any(
        a[1] == "timeout.start" and "Youtube off for Luke for 5 days" in a[3]
        and "back Saturday 21 November" in a[3] and "A day without the work adds 1 day"
        in a[3] and "warned twice" in a[3] for a in audits))
    try:
        await tmo.start_timeout("luke", "youtube", 2, "", "user:cliff")
        check("a second one for the same thing → refused", False, True)
    except ValueError as e:
        check("a second one for the same thing → refused", "already has a timeout" in str(e), True)
    for bad in (("nobody", "youtube", 5), ("luke", "tiktok", 5), ("luke", "netflix", 0)):
        try:
            await tmo.start_timeout(*bad, "", "user:cliff")
            check(f"{bad} → refused", False, True)
        except ValueError:
            check(f"{bad} → refused", True, True)

    # a rule switching everything back on (seed-3's when_true, hold policy reset)
    note = await ctx.dispatch.execute(SetGroupAction(kind="set_group", group="kids", state=A),
                                      "reset", "automation:seed-3")
    check("a rule's 'everything on' for kids: netflix and disney open, youtube stays shut",
          [blocked(fake, n) for n in ("surfacelaptop7", "Asta iPad")],
          [["youtube"], ["youtube"]])
    check("…and its note says so", note,
          "youtube kept blocked — Luke's timeout until Sat 21 Nov")
    note = await ctx.dispatch.execute(
        SetServiceAction(kind="set_service", group="tv", service="youtube", state=A),
        "reset", "automation:fb63ac4f")
    check("a rule's set_service youtube allowed on the TVs: still shut, note",
          (blocked(fake, "Living Room TV"), note),
          (["youtube"], "youtube kept blocked — Luke's timeout until Sat 21 Nov"))
    note = await ctx.dispatch.execute(
        SetServiceAction(kind="set_service", group="tv", service="netflix", state=A),
        "reset", "automation:fb63ac4f")
    check("…another service: as asked, no note", (blocked(fake, "Living Room TV"), note),
          (["youtube"], None))
    note = await ctx.dispatch.execute(
        SetClientAction(kind="set_client", client="surfacelaptop7", state=A), "signal", "r")
    check("a rule opening a whole device: everything but youtube",
          (blocked(fake, "surfacelaptop7"), note),
          (["youtube"], "youtube kept blocked — Luke's timeout until Sat 21 Nov"))
    # a signal-fired rule with a hold elsewhere in the group: spared AND kept
    ctx.db.pin_switch("kids", "netflix", "blocked", "user:asta", "2099-01-01T00:00:00+00:00")
    await ag.set_service("kids", "netflix", B)
    note = await ctx.dispatch.execute(SetGroupAction(kind="set_group", group="kids", state=A),
                                      "signal", "r")
    check("a signal rule: the held switch spared, the timeout's kept — both in the note",
          (blocked(fake, "surfacelaptop7"), note),
          (["netflix", "youtube"], "spared 1 manually-held switch(es); youtube kept blocked "
                                   "— Luke's timeout until Sat 21 Nov"))
    ctx.db.clear_all_pins()

    # the hand: a device unblock
    try:
        await ctx.unblocks.unblock("surfacelaptop7", ["youtube"], "2h", "user:asta")
        check("a device unblock of youtube by name → refused", False, True)
    except ValueError as e:
        check("a device unblock of youtube by name → refused, saying whose and until when",
              str(e), "Youtube is in a timeout for Luke until Saturday 21 November — end "
                      "the timeout first")
    rows = await ctx.unblocks.unblock("surfacelaptop7", [], "reset", "user:asta")
    check("'all of them' on a device: the others, youtube left out and said",
          (sorted(r.service for r in rows), blocked(fake, "surfacelaptop7")),
          (["disneyplus", "netflix"], ["youtube"]))
    check_true("…in the audit line", any(a[1] == "device.unblock" and "youtube kept blocked"
                                        in a[3] for a in audits))
    # the write layer itself, every door
    await ag.set_device_states("Asta iPad", {"youtube": A, "netflix": A})
    check("set_device_states: youtube stays", blocked(fake, "Asta iPad"), ["youtube"])
    await ag.set_client_service("Asta iPad", "youtube", A)
    check("set_client_service: youtube stays", blocked(fake, "Asta iPad"), ["youtube"])
    await ag.set_client("Asta iPad", A)
    check("set_client allowed: youtube stays", blocked(fake, "Asta iPad"), ["youtube"])
    # Reset neither promises nor does it
    word(ctx, "seed-3", clock.at - timedelta(hours=1),
         [SetGroupAction(kind="set_group", group="kids", state=A)])
    p = await plan(ctx)
    check("Reset's plan never proposes opening it",
          [c for c in p["changes"] if c["service"] == "youtube"], [])
    await reset(ctx, "user:cliff")
    check("…and after Reset it is still shut",
          [blocked(fake, n) for n in ("surfacelaptop7", "Asta iPad")],
          [["youtube"], ["youtube"]])
    # a view for the strip
    v = tmo.view("luke")
    check("his view: what, until when, days to go — no reason",
          {k: v[0][k] for k in ("service", "service_name", "until", "days_left", "extended",
                                "subject_name")} | {"reason": "reason" in v[0]},
          {"service": "youtube", "service_name": "Youtube", "until": "2026-11-21",
           "days_left": 5, "extended": 0, "subject_name": "Luke", "reason": False})
    check("a parent's view carries the reason and the record",
          (tmo.view(parent=True)[0]["reason"], len(tmo.view(parent=True)[0]["history"])),
          ("warned twice about it", 1))
    check("someone else's view is empty", tmo.view("asta"), [])


# ── 1b. the one door: a parent opens it on ONE device, for a while ───────────
async def test_spared():
    print("-- a parent opens it on one device for a while; the hold is back after -")
    day = date(2026, 11, 16)
    clock = Clock(datetime.combine(day, time(17, 0), LONDON))
    ctx, fake, audits = await make("spared", clock)
    tmo, ag = ctx.timeouts, ctx.adguard
    await ag.set_group("kids", A)
    await ag.set_group("tv", A)
    t = await tmo.start_timeout("luke", "youtube", 5, "warned", "user:cliff")
    check("(before: youtube shut on every device in kids and tv)",
          [blocked(fake, n) for n in ("surfacelaptop7", "Asta iPad", "Living Room TV")],
          [["youtube"], ["youtube"], ["youtube"]])

    # the door, by name
    rows = await ctx.unblocks.unblock("Living Room TV", ["youtube"], "2h", "user:cliff",
                                      despite=True)
    check("'despite' by name: youtube open on the TV, and only there",
          [blocked(fake, n) for n in ("Living Room TV", "surfacelaptop7", "Asta iPad")],
          [[], ["youtube"], ["youtube"]])
    check("…the row remembers which timeout it was opened in spite of",
          [(r.client, r.service, r.until, r.despite) for r in rows],
          [("Living Room TV", "youtube", "2h", t.id)])
    check_true("…the audit line says so, and for whom it opens", any(
        a[1] == "device.unblock" and a[2] == "Living Room TV"
        and "youtube opened despite Luke's timeout — for anyone using this device" in a[3]
        for a in audits))
    check("…the write layer spares just that device", ag.spared(), {"Living Room TV": {"youtube"}})
    check("…but the hold itself is unchanged", tmo.banned(), {"kids": {"youtube"}, "tv": {"youtube"}})
    pv = tmo.view(parent=True)[0]
    check("a parent's view says where it is open",
          [(o["client"], o["until"], o["actor"]) for o in pv["open_on"]],
          [("Living Room TV", "2h", "user:cliff")])
    check("the child's view never does", "open_on" in tmo.view("luke")[0], False)

    # every write that would normally shut it leaves the spared device alone — the
    # 9:15pm streaming rule included: a SCHEDULED rule opening a switch doesn't end
    # the unblocks on it (only a scheduled shut-off does), so it can't slam the door
    await ctx.unblocks.unblock("Living Room TV", ["netflix"], "reset", "user:cliff")
    note = await ctx.dispatch.execute(
        SetServiceAction(kind="set_service", group="tv", service="youtube", state=A),
        "reset", "automation:fb63ac4f")
    check("a rule opening youtube on the TVs: the TV stays open, the Shield untouched, "
          "note for the rest", (blocked(fake, "Living Room TV"), blocked(fake, "Shield"), note),
          ([], [], "youtube kept blocked — Luke's timeout until Sat 21 Nov"))
    await ctx.dispatch.execute(SetGroupAction(kind="set_group", group="tv", state=A),
                               "reset", "automation:fb63ac4f")
    check("…a scheduled 'everything on' leaves every unblock standing — the door and the ordinary one",
          sorted((u.service, u.despite is not None) for u in ctx.db.list_unblocks()
                 if u.client == "Living Room TV"), [("netflix", False), ("youtube", True)])
    ctx.db.delete_unblocks("Living Room TV", ["netflix"])
    await ag.set_service("tv", "youtube", B)
    check("a group write BLOCKING youtube: the TV's unblock outranks it, as any unblock does",
          blocked(fake, "Living Room TV"), [])
    await ag.set_client("Living Room TV", A)
    check("set_client allowed on the TV: open stays open", blocked(fake, "Living Room TV"), [])
    await ag.set_client_service("Living Room TV", "youtube", A)
    check("set_client_service allowed on the TV: open", blocked(fake, "Living Room TV"), [])
    await ag.set_client_service("surfacelaptop7", "youtube", A)
    check("…and on the laptop still refused", blocked(fake, "surfacelaptop7"), ["youtube"])

    # what doesn't open it
    rows = await ctx.unblocks.unblock("surfacelaptop7", [], "reset", "user:cliff", despite=True)
    check("'all of them' never opens it, despite or not — left out and said",
          (sorted(r.service for r in rows), blocked(fake, "surfacelaptop7")),
          (["disneyplus", "netflix"], ["youtube"]))
    ctx.db.delete_unblocks("surfacelaptop7")
    try:
        await ctx.unblocks.unblock("Asta iPad", ["youtube"], "2h", "user:cliff")
        check("without 'despite' it is still refused by name", False, True)
    except ValueError as e:
        check("without 'despite' it is still refused by name", "end the timeout first" in str(e), True)

    # how it ends: its clock
    row = next(u for u in ctx.db.list_unblocks() if u.client == "Living Room TV")
    ctx.db.add_unblock(row.model_copy(update={"expires_at": utcnow().isoformat()}))
    check("its 2 hours up: swept", await ctx.unblocks.sweep(), 1)
    check("…and the hold is back on the TV", blocked(fake, "Living Room TV"), ["youtube"])
    check("…the parent's view shows nothing open", tmo.view(parent=True)[0]["open_on"], [])
    check_true("…the ending is in the feed, back in line", any(
        a[1] == "device.unblock_ended" and a[2] == "Living Room TV" and "youtube" in a[3]
        for a in audits))
    # how it ends: the 8pm reset
    await ctx.unblocks.unblock("Living Room TV", ["youtube"], "reset", "user:asta", despite=True)
    check("(open again, until the reset)", blocked(fake, "Living Room TV"), [])
    await ctx.dispatch.execute(SetGroupAction(kind="set_group", group="tv", state=B),
                               "reset", "automation:seed-1")
    check("the 8pm reset ends it and shuts youtube with the rest",
          (blocked(fake, "Living Room TV"), ctx.db.list_unblocks()),
          (sorted(SVCS), []))
    # how it ends: a parent closing it
    await ag.set_group("tv", A)
    await ctx.unblocks.unblock("Living Room TV", ["youtube"], "2h", "user:cliff", despite=True)
    changed = await ctx.unblocks.reblock("Living Room TV", ["youtube"], "user:cliff")
    check("'close it': back in line — which, under a timeout, is shut",
          (changed, blocked(fake, "Living Room TV")), (["youtube"], ["youtube"]))
    # how it ends: Reset
    await ctx.unblocks.unblock("Living Room TV", ["youtube"], "2h", "user:cliff", despite=True)
    word(ctx, "fb63ac4f", clock.at - timedelta(hours=1),
         [SetServiceAction(kind="set_service", group="tv", service="youtube", state=A)])
    p = await plan(ctx)
    check("Reset's preview lists the door to clear, and the switch going back SHUT — by "
          "the timeout, never a rule opening it",
          ([(u["client"], u["service"]) for u in p["unblocks"]],
           [(c["device"], c["from"], c["to"], c["by"]) for c in p["changes"]
            if c["service"] == "youtube"]),
          ([("Living Room TV", "youtube")],
           [("Living Room TV", "allowed", "blocked", "Luke's timeout")]))
    await reset(ctx, "user:cliff")
    check("…after Reset: shut", blocked(fake, "Living Room TV"), ["youtube"])
    # how it ends: a fresh timeout on the same service
    await ctx.unblocks.unblock("Living Room TV", ["youtube"], "2h", "user:cliff", despite=True)
    await tmo.end_timeout(t.id, "user:cliff", "let off")
    check("the timeout ended early: the unblock just stands, an ordinary one now",
          (blocked(fake, "Living Room TV"), [u.service for u in ctx.db.list_unblocks()]),
          ([], ["youtube"]))
    t2 = await tmo.start_timeout("luke", "youtube", 1, "again", "user:cliff")
    check("a fresh timeout shuts it everywhere, the old door included",
          (blocked(fake, "Living Room TV"), ctx.db.list_unblocks()), (["youtube"], []))
    check("…and nothing is open on it", tmo.view(parent=True)[0]["open_on"], [])
    await ctx.dispatch.stop()
    return t2


# ── 2. the evening: a day without the work adds a day ────────────────────────
async def test_evening():
    print("-- every evening, a day without the work adds a day -------------------")
    mon = date(2026, 11, 16)
    clock = Clock(datetime.combine(mon, time(17, 0), LONDON))
    ctx, fake, audits = await make("evening", clock)
    tmo = ctx.timeouts
    t = await tmo.start_timeout("luke", "youtube", 5, "", "user:cliff")
    check("started at 5pm: tonight is judged", t.checked_day, None)
    check("no work rule yet → work_done is None", tmo.work_done(mon), None)

    clock.set(mon, "19:30")
    r = await tmo.tick()
    check("7:30pm: nothing judged yet", (r, ctx.db.get_timeout(t.id).until),
          ({"lifted": 0, "judged": 0}, "2026-11-21"))
    clock.set(mon, "20:00")
    r = await tmo.tick()
    t = ctx.db.get_timeout(t.id)
    check("8pm, no rule to ask → counted as not done: +1 day",
          (r["judged"], t.until, t.checked_day), (1, "2026-11-22", "2026-11-16"))
    check_true("…the feed says why", any(
        a[1] == "timeout.extend" and "did not do today's work" in a[3]
        and "no rule 'seed-3' to ask" in a[3] and "now back Sunday 22 November" in a[3]
        and a[4] is False for a in audits))
    clock.set(mon, "21:00")
    r = await tmo.tick()
    check("judged once a day, not once an hour", (r["judged"], ctx.db.get_timeout(t.id).until),
          (0, "2026-11-22"))
    check("his view counts the days added", tmo.view("luke")[0]["extended"], 1)
    check("…and that tonight has been judged", tmo.view("luke")[0]["checked_today"], True)

    # Tuesday: the rule judges him done at 16:00 — no day added
    tue = mon + timedelta(days=1)
    verdict(ctx, "seed-3", datetime.combine(mon, time(19, 0), LONDON), False)   # yesterday
    verdict(ctx, "seed-3", datetime.combine(tue, time(16, 0), LONDON), True, mode="dry")
    clock.set(tue, "16:30")
    check("a dry Test run and yesterday's verdict don't count", tmo.work_done(tue), False)
    verdict(ctx, "seed-3", datetime.combine(tue, time(17, 0), LONDON), True)
    check("a true verdict today does", tmo.work_done(tue), True)
    verdict(ctx, "seed-3", datetime.combine(tue, time(18, 0), LONDON), False)
    check("…and a later false one doesn't take it back (he did it)", tmo.work_done(tue), True)
    check("his view says today's work is done", tmo.view("luke")[0]["today_done"], True)
    clock.set(tue, "20:00")
    r = await tmo.tick()
    t = ctx.db.get_timeout(t.id)
    check("8pm Tuesday: judged, nothing added",
          (r["judged"], t.until, t.checked_day), (1, "2026-11-22", "2026-11-17"))
    check_true("…and said", any(a[1] == "timeout.kept" and "did today's work — no day added"
                               in a[3] for a in audits))

    # Wednesday: only false verdicts → +1
    wed = tue + timedelta(days=1)
    verdict(ctx, "seed-3", datetime.combine(wed, time(16, 0), LONDON), False)
    verdict(ctx, "seed-3", datetime.combine(wed, time(19, 0), LONDON), None)
    clock.set(wed, "20:05")
    await tmo.tick()
    t = ctx.db.get_timeout(t.id)
    check("Wednesday, never judged done: +1 → Monday 23rd", t.until, "2026-11-23")
    check_true("…saying the rule never judged it done", any(
        a[1] == "timeout.extend" and "seed-3 never judged it done today" in a[3] for a in audits))
    check("the record: started, +1, kept, +1",
          [(x["by"], x["change"]) for x in t.history],
          [("user:cliff", 5), ("warden", 1), ("warden", 0), ("warden", 1)])
    check("two days added in all", tmo.view("luke")[0]["extended"], 2)

    # started AFTER the evening check: today isn't judged
    t2 = await tmo.start_timeout("luke", "netflix", 2, "", "user:cliff")
    check("a timeout started at 8:05pm skips tonight's judging", t2.checked_day, "2026-11-18")
    r = await tmo.tick()
    check("…so a tick now adds nothing to it", (r["judged"], ctx.db.get_timeout(t2.id).until),
          (0, "2026-11-20"))


# ── 3. lifting, and ending early ─────────────────────────────────────────────
async def test_ending():
    print("-- it lifts on its day; an early end goes back to the rules -----------")
    mon = date(2026, 11, 16)
    clock = Clock(datetime.combine(mon, time(17, 0), LONDON))
    ctx, fake, audits = await make("ending", clock)
    tmo = ctx.timeouts
    t = await tmo.start_timeout("luke", "youtube", 2, "", "user:cliff")
    check("2 days: back Wednesday", t.until, "2026-11-18")

    # a parent's changes
    t = await tmo.change(t.id, 1, "user:cliff", "answered back")
    check("+1 by hand → Thursday, with the why", (t.until, t.history[-1]["why"]),
          ("2026-11-19", "answered back"))
    t = await tmo.change(t.id, -2, "user:asta")
    check("−2 by hand → Tuesday", (t.until, t.history[-1]["why"]),
          ("2026-11-17", "shortened by hand"))
    try:
        await tmo.change(t.id, 0, "user:cliff")
        check("0 days → refused", False, True)
    except ValueError:
        check("0 days → refused", True, True)
    check("still standing Monday evening", len(tmo.standing()), 1)

    # midnight into Tuesday: it lifts; the switch isn't opened (everything is off then)
    verdict(ctx, "seed-3", datetime.combine(mon, time(16, 0), LONDON), True)
    clock.set(mon, "20:00")
    await tmo.tick()
    check("(the work was done Monday: no day added)", ctx.db.get_timeout(t.id).until,
          "2026-11-17")
    word(ctx, "3eb03218", datetime.combine(mon, time(23, 45), LONDON),
         [SetServiceAction(kind="set_service", group="kids", service="youtube", state=B),
          SetServiceAction(kind="set_service", group="tv", service="youtube", state=B)])
    clock.set(mon + timedelta(days=1), "00:00")
    r = await tmo.tick()
    t = ctx.db.get_timeout(t.id)
    check("Tuesday 00:00: lifted", (r["lifted"], t.ended_by, bool(t.ended_at)), (1, "time", True))
    check("…nothing holds the switch any more", tmo.banned(), {})
    check("…the rules' last word was 'blocked' (11:45pm), so it stays blocked",
          blocked(fake, "surfacelaptop7"), ["disneyplus", "netflix", "youtube"])
    check_true("…and the feed says it ran its course", any(
        a[1] == "timeout.end" and "ran its course" in a[3] for a in audits))
    check("…and it is in the recent list, not the live one",
          (len(tmo.standing()), [x["id"] for x in tmo.recent()]), (0, [t.id]))
    await ctx.adguard.set_service("kids", "youtube", A)
    check("the next write that opens it is no longer refused",
          blocked(fake, "surfacelaptop7"), ["disneyplus", "netflix"])

    # an early end at 6pm, when the rules' last word is "on": the switch opens again
    await ctx.adguard.set_group("kids", B)
    t = await tmo.start_timeout("luke", "youtube", 3, "", "user:cliff")
    tue = mon + timedelta(days=1)
    word(ctx, "seed-3", datetime.combine(tue, time(16, 0), LONDON),
         [SetGroupAction(kind="set_group", group="kids", state=A)], name="Screens follow")
    await ctx.adguard.set_group("kids", A)          # the rule's write, youtube kept shut
    check("(youtube shut, the rest on)", blocked(fake, "surfacelaptop7"), ["youtube"])
    clock.set(tue, "18:00")
    t = await tmo.end_timeout(t.id, "user:cliff", "he apologised")
    check("ended early by a parent", (t.ended_by, t.history[-1]["why"]),
          ("user:cliff", "he apologised"))
    check("…kids' youtube back to the rule's last word: allowed",
          blocked(fake, "surfacelaptop7"), [])
    check("…the TV's, which no rule had decided, left blocked",
          blocked(fake, "Living Room TV"), ["disneyplus", "netflix", "youtube"])
    check_true("…the feed names what went back and by whose word", any(
        a[1] == "timeout.end" and "he apologised" in a[3]
        and "youtube on surfacelaptop7 → allowed (Screens follow Luke's daily work)" in a[3]
        for a in audits))
    try:
        await tmo.end_timeout(t.id, "user:cliff")
        check("ending it twice → KeyError", False, True)
    except KeyError:
        check("ending it twice → KeyError", True, True)

    # taking it down to today or before ends it
    t = await tmo.start_timeout("luke", "netflix", 1, "", "user:cliff")
    t = await tmo.change(t.id, -1, "user:cliff")
    check("−1 on a 1-day timeout: it ends now", (bool(t.ended_at), t.history[-1]["why"]),
          (True, "taken down to today"))


# ── 4. days off, earned ──────────────────────────────────────────────────────
async def test_credit():
    print("-- days off, earned: credit moves the date; down to today ends it -------")
    mon = date(2026, 11, 16)
    clock = Clock(datetime.combine(mon, time(11, 0), LONDON))
    ctx, fake, audits = await make("credit", clock)
    tmo = ctx.timeouts
    t = await tmo.start_timeout("luke", "youtube", 5, "", "user:cliff")
    check("5 days: back Saturday", t.until, "2026-11-21")
    t = await tmo.credit(t.id, 1, "Luke's extra page (97% read back)", what="page:7")
    check("a day off: until moves back a day", t.until, "2026-11-20")
    check("…in the record as Warden's own change, marked as earned",
          (t.history[-1]["by"], t.history[-1]["change"], t.history[-1]["why"],
           t.history[-1].get("credit")),
          ("warden", -1, "Luke's extra page (97% read back)", True))
    check_true("…and in the feed, with the page as its reference", any(
        a[1] == "timeout.credit" and a[3] == "1 day off — Luke's extra page (97% read back); "
        "Youtube back Friday 20 November for Luke" for a in audits))
    v = tmo.view("luke")[0]
    check("his view counts it, apart from days added",
          (v["credited"], v["extended"], v["days_left"]), (1, 0, 4))
    check("the switch is still shut", "youtube" in blocked(fake, "surfacelaptop7"), True)

    # the evening adds a day on top, and the two are told apart
    clock.set(mon, "20:00")
    await tmo.tick()
    v = tmo.view("luke")[0]
    check("+1 that evening: one added, one off", (v["extended"], v["credited"], v["until"]),
          (1, 1, "2026-11-21"))

    # given back (a parent threw the page out): +1, still not "added for work not done"
    t = await tmo.credit(t.id, -1, "the page was thrown out by cliff")
    check("given back: +1", (t.until, t.history[-1]["change"], t.history[-1].get("credit")),
          ("2026-11-22", 1, True))
    v = tmo.view("luke")[0]
    check("…net nothing off, the evening's day still counted",
          (v["credited"], v["extended"]), (0, 1))
    check_true("…feed: a change, not a credit", any(
        a[1] == "timeout.change" and a[3].startswith("+1 day — the page was thrown out by cliff")
        for a in audits))
    try:
        await tmo.credit(t.id, 0, "nothing")
        check("0 days → refused", False, True)
    except ValueError:
        check("0 days → refused", True, True)

    # enough days off to reach today: it ends now, back to the rules' last word
    tue = mon + timedelta(days=1)
    clock.set(tue, "17:00")
    word(ctx, "seed-3", datetime.combine(tue, time(16, 0), LONDON),
         [SetGroupAction(kind="set_group", group="kids", state=A)], name="Screens follow")
    await ctx.adguard.set_group("kids", A)          # the rule's write, youtube kept shut
    check("(youtube shut, the rest on)", blocked(fake, "surfacelaptop7"), ["youtube"])
    t = await tmo.credit(t.id, 6, "six extra pages")
    check("six days off a timeout with six to go: it ends now",
          (bool(t.ended_at), t.ended_by, t.history[-1]["why"]), (True, "warden", "six extra pages"))
    check("…and the switch goes back to the rule's last word", blocked(fake, "surfacelaptop7"), [])
    try:
        await tmo.credit(t.id, 1, "more")
        check("crediting an ended timeout → KeyError", False, True)
    except KeyError:
        check("crediting an ended timeout → KeyError", True, True)


# ── 4. the API ───────────────────────────────────────────────────────────────
def test_api():
    print("-- the API: parents write and read the reasons; the strip shows what ------")
    from fastapi.testclient import TestClient
    from warden.auth import COOKIE
    from warden.main import build_app

    app = build_app()
    client = TestClient(app)                 # no `with`: the lifespan stays unrun
    ctx = app.state.ctx
    parent = {"Cookie": f"{COOKIE}={ctx.auth.make_token('cliff')}"}

    check("GET /api/timeouts signed out → 401", client.get("/api/timeouts").status_code, 401)
    check("POST /api/timeouts signed out → 401",
          client.post("/api/timeouts", json={"subject": "luke", "service": "youtube"}).status_code, 401)
    r = client.get("/api/timeouts", headers=parent)
    check("a parent reads the (empty) list, with the settings",
          (r.status_code, r.json()["timeouts"], r.json()["config"]["work_rule"],
           r.json()["config"]["default_days"]), (200, [], "seed-3", 5))
    r = client.post("/api/timeouts", headers=parent,
                    json={"subject": "luke", "service": "youtube", "days": 5,
                          "reason": "warned about it"})
    check("a parent starts one", (r.status_code, len(r.json()["timeouts"])), (200, 1))
    t = r.json()["timeouts"][0]
    tid = r.json()["started"]
    check("…5 days to go, the reason and the record with it",
          (t["days_left"], t["reason"], len(t["history"]), t["service_name"]),
          (5, "warned about it", 1, "YouTube"))
    r = client.post("/api/timeouts", headers=parent,
                    json={"subject": "luke", "service": "youtube", "days": 5})
    check("…a second for the same thing → 400", r.status_code, 400)
    r = client.post("/api/timeouts", headers=parent,
                    json={"subject": "luke", "service": "youtube", "days": 0})
    check("…0 days → 422", r.status_code, 422)

    st = client.get("/api/state").json()
    check("/api/state carries it for everyone — without the reason",
          [(x["service"], x["subject"], x["until"] == t["until"], "reason" in x)
           for x in st["timeouts"]], [("youtube", "luke", True, False)])
    kids = next(g for g in st["groups"] if g["name"] == "kids")
    check("…and the kids' youtube switch reads blocked",
          next(s for s in kids["services"] if s["id"] == "youtube")["state"], "blocked")
    today = client.get("/api/practice/today").json()
    check("his strip carries what and until when, no reason",
          [(x["service_name"], x["days_left"], "reason" in x, "today_done" in x)
           for x in today["timeouts"]], [("YouTube", 5, False, True)])

    r = client.post("/api/actions/service", headers=parent,
                    json={"group": "kids", "service": "youtube", "state": "allowed"})
    check("a parent flipping the switch on → 409, saying why",
          (r.status_code, "in a timeout for Luke" in r.json()["detail"]), (409, True))
    r = client.post("/api/actions/group", headers=parent, json={"group": "kids", "state": "allowed"})
    kids = next(g for g in r.json()["groups"] if g["name"] == "kids")
    check("the whole group on: everything but youtube",
          sorted(s["id"] for s in kids["services"] if s["state"] == "blocked"), ["youtube"])
    check("…and no hold recorded on the timeout's switch",
          [k for k in client.get("/api/state").json()["holds"] if k.endswith("/youtube")], [])
    r = client.post("/api/actions/quick/streaming_on", headers=parent)
    check("a quick action: youtube left out", r.status_code, 200)
    check_true("…and the feed line says so", any(
        a.action == "quick_action" and "youtube kept blocked" in a.detail
        for a in ctx.db.list_audit(20)))

    # the one door: a parent opens it on one device, by name, despite the timeout
    r = client.post("/api/devices/unblock", headers=parent,
                    json={"client": "Living Room TV", "services": ["youtube"], "until": "2h"})
    check("a device unblock of the held switch by name → 400", r.status_code, 400)
    r = client.post("/api/devices/unblock", headers=parent,
                    json={"client": "Living Room TV", "services": ["youtube"], "until": "2h",
                          "despite": True})
    check("…with 'despite' → 200, the row naming the timeout",
          (r.status_code, [(u["service"], u["despite"]) for u in r.json()["unblocks"]]),
          (200, [("youtube", tid)]))
    r = client.get("/api/timeouts", headers=parent)
    check("a parent's listing says where it is open",
          [(o["client"], o["until"], o["actor"]) for o in r.json()["timeouts"][0]["open_on"]],
          [("Living Room TV", "2h", "user:cliff")])
    st = client.get("/api/state").json()
    check("the public views never carry it",
          ("open_on" in st["timeouts"][0],
           "open_on" in client.get("/api/practice/today").json()["timeouts"][0],
           st["unblocks"]["Living Room TV"][0]["despite"] == tid),
          (False, False, True))
    r = client.request("DELETE", "/api/devices/unblock", headers=parent,
                       json={"client": "Living Room TV", "services": ["youtube"]})
    check("closing it again", (r.status_code, r.json()["changed"]), (200, ["youtube"]))
    check("…and the listing shows nothing open",
          client.get("/api/timeouts", headers=parent).json()["timeouts"][0]["open_on"], [])

    r = client.post(f"/api/timeouts/{tid}/change", headers=parent, json={"days": 1})
    check("+1 day", (r.status_code, r.json()["timeouts"][0]["days_left"]), (200, 6))
    check("the views carry the days off, earned (none yet)",
          (r.json()["timeouts"][0]["credited"],
           client.get("/api/practice/today").json()["timeouts"][0]["credited"]), (0, 0))
    r = client.post(f"/api/timeouts/{tid}/end", headers=parent, json={"why": "fine"})
    check("end it", (r.status_code, r.json()["timeouts"], len(r.json()["ended"])), (200, [], 1))
    r = client.post(f"/api/timeouts/{tid}/end", headers=parent, json={})
    check("…twice → 404", r.status_code, 404)
    check("the strip is clear again", client.get("/api/practice/today").json()["timeouts"], [])


async def main():
    await test_holds_shut()
    await test_spared()
    await test_evening()
    await test_ending()
    await test_credit()
    test_api()
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    if FAIL:
        print("FAILED:\n  - " + "\n  - ".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    asyncio.run(main())
