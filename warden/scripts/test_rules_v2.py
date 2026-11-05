#!/usr/bin/env python3
"""The rules engine, offline. No server, no network, no model, no real AdGuard.

    python scripts/test_rules_v2.py

Every model call is stubbed with a scripted reply, so what is under test is Warden's
own logic: which automations a firing selects, when a verdict may be re-used, how a
guard differs from a rule, what a selector expands to against the current config, which
writes are skipped as no-ops, and what happens when the data is not live.

These are the invariants the engine is built on, and several of them exist because the
old one-prompt engine got them wrong in this house:

  * an UNDECIDED rule never fires an outcome (a missing fact is not a "no")
  * a verdict survives an identical poll and dies at midnight
  * a fact change wakes only the automations WATCHING that fact
  * a guard says "don't look"; a rule says "look, the answer is no"
  * a write that would change nothing is skipped rather than re-sent
  * a plain sentence parses offline into the same picked shape (seeding, no model)
  * a dry run (the Test button) decides everything and applies nothing
"""
from __future__ import annotations

import asyncio
import json
import sys
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# A Windows console defaults to cp1252 and this output has box-drawing in it.
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except (AttributeError, ValueError):            # already utf-8, or not a real stream
    pass

from warden.models import (                                          # noqa: E402
    ClientState, GroupState, Signal, SignalType, ServiceState, ServiceToggle,
    AdGuardStatus, StateSnapshot, utcnow,
)
from warden.rules.schema import (                                    # noqa: E402
    CompiledRule, ManualTrigger as V1Manual, ScheduleTrigger, SetGroupAction,
    SetHostServiceAction, SetServiceAction, SignalTrigger,
)
from warden.rules.v2 import expr as expr_mod                         # noqa: E402
from warden.rules.v2.describe import from_parsed                     # noqa: E402
from warden.rules.v2.engine import RuleEngine as RulesV2             # noqa: E402
from warden.rules.v2.facts import FactSnapshot                       # noqa: E402
from warden.rules.v2.outcomes import Outcomes                        # noqa: E402
from warden.rules.v2.planner import Planner                          # noqa: E402
from warden.rules.v2.spec import (                                   # noqa: E402
    AllOf, AnyOf, AtTrigger, Automation, FactTest, OnFactTrigger, OutcomeSpec,
    RuleSpec, SetSelector, TimeTest, TriggerSpec, Verdict,
)

PASS, FAIL = [], []


def check(name: str, got, want) -> None:
    if got == want:
        PASS.append(name)
        print(f"  PASS  {name}")
    else:
        FAIL.append(name)
        print(f"  FAIL  {name}\n          got  {got!r}\n          want {want!r}")


def check_true(name: str, got) -> None:
    check(name, bool(got), True)


# ─────────────────────────────────────────────────────────────────────────────
# A house, in miniature: two groups, four services, one child with a laptop.
# ─────────────────────────────────────────────────────────────────────────────
def build_config():
    from warden.models import (
        GroupConfig, ClientConfig, ServiceConfig, SubjectConfig, SourceConfig,
        SignalDef, WardenConfig, ManagedServiceConfig,
    )
    return WardenConfig(
        groups=[GroupConfig(name="kids"), GroupConfig(name="tv")],
        clients=[
            ClientConfig(name="Asta iPad", group="kids", subject="asta"),
            ClientConfig(name="surfacelaptop7", group="kids", subject="luke"),
            ClientConfig(name="Living Room TV", group="tv"),
        ],
        services=[
            ServiceConfig(id="youtube", name="YouTube", groups=["kids", "tv"],
                          category="streaming"),
            ServiceConfig(id="netflix", name="Netflix", groups=["kids", "tv"],
                          category="streaming"),
            ServiceConfig(id="plex", name="Plex", groups=["kids", "tv"],
                          category="streaming"),
            ServiceConfig(id="xboxlive", name="Xbox", groups=["kids", "tv"]),
        ],
        subjects=[SubjectConfig(id="luke", name="Luke"), SubjectConfig(id="asta", name="Asta")],
        sources=[SourceConfig(key="atom", adapter="atom", enabled=True),
                 SourceConfig(key="weduc", adapter="weduc", enabled=True)],
        signals=[
            SignalDef(key="atom.luke.on_track", type=SignalType.bool, source="atom",
                      subject="luke", describe="Luke is on track"),
            SignalDef(key="atom.luke.islands_completed_today", type=SignalType.number,
                      source="atom", subject="luke", describe="islands today"),
            SignalDef(key="weduc.luke.school_day_today", type=SignalType.bool,
                      source="weduc", subject="luke", describe="at school today"),
            SignalDef(key="practice.luke.numbers_done_today", type=SignalType.bool,
                      source="practice", subject="luke", describe="numbers done today"),
        ],
        managed_services=[ManagedServiceConfig(
            id="plex_server", name="Plex server", host="qnap",
            start="s", stop="t")],
    )


class FakeDB:
    """Just enough store for the engine: automations, evaluations, kv, pins, hashes."""

    def __init__(self):
        self.autos: dict[str, Automation] = {}
        self.evals: list = []
        self.kv: dict[str, str] = {}
        self.pins: dict = {}
        self.hashes: dict[str, str] = {}
        self.rules: list[Rule] = []

    # automations
    def upsert_automation(self, a):
        a.created_at = a.created_at or utcnow().isoformat()
        a.updated_at = utcnow().isoformat()
        self.autos[a.id] = a.model_copy(deep=True)

    def get_automation(self, aid):
        a = self.autos.get(aid)
        return a.model_copy(deep=True) if a else None

    def list_automations(self):
        return [a.model_copy(deep=True) for a in self.autos.values()]

    def delete_automation(self, aid):
        self.autos.pop(aid, None)

    def add_automation_evaluation(self, ev):
        self.evals.append(ev)
        return len(self.evals)

    def automation_evaluations(self, aid=None, limit=25):
        rows = [e for e in self.evals if aid is None or e.automation_id == aid]
        return list(reversed(rows))[:limit]

    # the rest
    def get_kv(self, k):
        return self.kv.get(k)

    def set_kv(self, k, v):
        self.kv[k] = v

    def active_pins(self, now_iso):
        return dict(self.pins)

    def clear_pins(self, switches):
        for s in switches:
            self.pins.pop(tuple(s), None)
        return 0

    def latest_state_hash(self, source):
        return self.hashes.get(source)

    def list_rules(self):
        return list(self.rules)


class FakeBus:
    def __init__(self, values: dict):
        self._v = {}
        self.subs = []
        for k, val in values.items():
            self._v[k] = Signal(key=k, value=val)

    def all(self):
        return list(self._v.values())

    def get(self, k):
        return self._v.get(k)

    def subscribe(self, cb):
        self.subs.append(cb)

    async def emit(self, sig: Signal):
        prev = self._v.get(sig.key)
        changed = prev is None or prev.value != sig.value
        self._v[sig.key] = sig
        for cb in list(self.subs):
            res = cb(sig, changed, prev)
            if res is not None:
                await res
        return changed, "changes"


class FakeAdGuard:
    """Tracks blocked services per device and answers snapshots from that."""

    def __init__(self, config):
        self.config = config
        self.blocked: dict[str, set[str]] = {
            "Asta iPad": {"youtube", "netflix", "plex", "xboxlive"},
            "surfacelaptop7": {"youtube", "netflix", "plex", "xboxlive"},
            "Living Room TV": {"youtube", "netflix", "plex", "xboxlive"},
        }
        self.writes: list[str] = []
        self.protection = True

    def _members(self, group):
        return [c.name for c in self.config.clients if c.group == group]

    async def snapshot(self):
        groups = []
        for g in self.config.groups:
            members = self._members(g.name)
            toggles = []
            for s in self.config.services_for_group(g.name):
                on = [m for m in members if s.id in self.blocked.get(m, set())]
                allb = len(on) == len(members) and members
                toggles.append(ServiceToggle(
                    id=s.id, name=s.name, icon="x",
                    state=ServiceState.blocked if allb else ServiceState.allowed,
                    mixed=bool(on) and not allb, blocked_on=on if not allb else []))
            clients = [ClientState(name=m, ids=[], group=g.name,
                                   subject=next((c.subject for c in self.config.clients
                                                 if c.name == m), None),
                                   blocked_services=sorted(self.blocked.get(m, set())))
                       for m in members]
            groups.append(GroupState(name=g.name, services=toggles, clients=clients))
        return StateSnapshot(adguard=AdGuardStatus(reachable=True, mode="fake",
                                                   protection_enabled=self.protection),
                             groups=groups)

    async def list_devices(self, overrides=None):
        from warden.models import DeviceInfo
        out = []
        for c in self.config.clients:
            blocked = sorted(self.blocked.get(c.name, set()))
            managed = [s.id for s in self.config.services_for_group(c.group)]
            out.append(DeviceInfo(name=c.name, group=c.group,
                                  blocked_services=blocked,
                                  managed_blocked=[s for s in managed if s in blocked],
                                  managed_total=len(managed)))
        return out

    async def set_service(self, group, service, state):
        for m in self._members(group):
            self._set(m, service, state)
        self.writes.append(f"set_service {group}/{service}={state.value}")

    async def set_group(self, group, state):
        for m in self._members(group):
            for s in self.config.services_for_group(group):
                self._set(m, s.id, state)
        self.writes.append(f"set_group {group}={state.value}")

    async def set_client(self, client, state):
        cc = next(c for c in self.config.clients if c.name == client)
        for s in self.config.services_for_group(cc.group):
            self._set(client, s.id, state)
        self.writes.append(f"set_client {client}={state.value}")

    async def set_client_service(self, client, service, state):
        self._set(client, service, state)
        self.writes.append(f"set_client_service {client}/{service}={state.value}")

    async def set_protection(self, enabled):
        self.protection = enabled
        self.writes.append(f"protection={enabled}")

    def _set(self, client, service, state):
        cur = self.blocked.setdefault(client, set())
        cur.add(service) if state is ServiceState.blocked else cur.discard(service)


class ScriptedCompiler:
    """Stands in for the LLM. Replies are queued per purpose prefix."""

    def __init__(self):
        self.replies: dict[str, list[dict]] = {}
        self.calls: list[tuple[str, dict]] = []
        self.backend = True

    def has_llm(self):
        return self.backend

    def queue(self, purpose_prefix: str, reply: dict):
        self.replies.setdefault(purpose_prefix, []).append(reply)

    async def complete_json(self, system, user, model=None, purpose="llm", **kw):
        self.calls.append((purpose, json.loads(user)))
        for prefix, queue in self.replies.items():
            if purpose.startswith(prefix) and queue:
                return queue.pop(0)
        raise RuntimeError(f"no scripted reply for {purpose!r}")


def build_ctx(*, signals=None, atom_state=None, weduc_state=None):
    config = build_config()
    db = FakeDB()
    bus = FakeBus(signals or {})
    ag = FakeAdGuard(config)
    db.kv["state:atom"] = json.dumps(atom_state if atom_state is not None else {
        "data_quality": {"live": True, "collected_at": "now"},
        "week_to_date": {"target": {"weekly_islands": 18}, "completed_week_to_date": 15},
    })
    db.kv["state:weduc"] = json.dumps(weduc_state if weduc_state is not None else {
        "data_quality": {"live": True},
        "school": {"next_school_day": "2026-09-23",
                   "upcoming_days": [{"date": "2026-09-22", "is_school_day": True}]},
    })
    db.hashes["atom"] = "atomhash1"
    db.hashes["weduc"] = "weduchash1"
    ctx = types.SimpleNamespace(
        settings=types.SimpleNamespace(
            tz="Europe/London", plan_model="", judge_model="",
            resolve_model="", collect_wait_sec=1),
        config=config, db=db, bus=bus, adguard=ag,
        compiler=ScriptedCompiler(), engine=None, registry=None,
        hosts=None,
    )
    ctx.audit = _noop_audit(ctx)
    ctx.after_change = _noop(ctx)
    ctx.dispatch = FakeDispatcher(ctx)
    return ctx


def _noop_audit(ctx):
    ctx.audits = []

    async def audit(actor, action, target="", detail="", ok=True, ref=""):
        ctx.audits.append((actor, action, target, detail, ok))
    return audit


def _noop(ctx):
    async def after_change(reason=""):
        ctx.changed = getattr(ctx, "changed", []) + [reason]
    return after_change


class FakeDispatcher:
    """Stands in for rules/dispatch.py — the hold handling is what matters here."""

    def __init__(self, ctx):
        self.ctx = ctx

    async def execute(self, action, fired_by="reset", who="system"):
        ag = self.ctx.adguard
        holds = self.ctx.db.active_pins("") if fired_by == "signal" else {}
        k = action.kind
        if k == "set_service":
            if (action.group, action.service) in holds:
                return "spared: manual hold"
            await ag.set_service(action.group, action.service, action.state)
        elif k == "set_group":
            svcs = [s.id for s in self.ctx.config.services_for_group(action.group)]
            held = [s for s in svcs if (action.group, s) in holds]
            if held:
                for s in svcs:
                    if s not in held:
                        await ag.set_service(action.group, s, action.state)
                return f"spared {len(held)} manually-held switch(es)"
            await ag.set_group(action.group, action.state)
        elif k == "set_client":
            await ag.set_client(action.client, action.state)
        elif k == "set_client_service":
            await ag.set_client_service(action.client, action.service, action.state)
        elif k == "set_protection":
            await ag.set_protection(action.enabled)
        elif k == "set_host_service":
            raise RuntimeError("set QNAP_SSH_USER and QNAP_SSH_PASS in .env")
        return None


# ═════════════════════════════════════════════════════════════════════════════
# 1. Expressions — three-valued, and a missing fact is never a "no"
# ═════════════════════════════════════════════════════════════════════════════
async def test_expressions():
    print("\n── expressions ──────────────────────────────────────────────")
    ctx = build_ctx(signals={"atom.luke.on_track": False,
                             "atom.luke.islands_completed_today": 3,
                             "weduc.luke.school_day_today": True})
    facts = await FactSnapshot.build(ctx)

    v = expr_mod.evaluate(FactTest(fact="atom.luke.on_track", op="is"), facts)
    check("a false bool fact is FALSE", v.value, False)

    v = expr_mod.evaluate(FactTest(fact="atom.luke.islands_completed_today",
                                   op=">=", value=3), facts)
    check("a numeric comparison holds", v.value, True)

    v = expr_mod.evaluate(FactTest(fact="atom.luke.nonexistent", op="is"), facts)
    check("a MISSING fact is UNDECIDED, not false", v.value, None)
    check("…and it says what was missing", v.missing, ["atom.luke.nonexistent"])

    v = expr_mod.evaluate(AllOf(of=[
        FactTest(fact="weduc.luke.school_day_today", op="is"),
        FactTest(fact="atom.luke.nonexistent", op="is"),
    ]), facts)
    check("all(true, undecided) is UNDECIDED", v.value, None)

    v = expr_mod.evaluate(AllOf(of=[
        FactTest(fact="atom.luke.on_track", op="is"),
        FactTest(fact="atom.luke.nonexistent", op="is"),
    ]), facts)
    check("all(false, undecided) is FALSE — one no is enough", v.value, False)

    v = expr_mod.evaluate(AnyOf(of=[
        FactTest(fact="weduc.luke.school_day_today", op="is"),
        FactTest(fact="atom.luke.nonexistent", op="is"),
    ]), facts)
    check("any(true, undecided) is TRUE", v.value, True)

    # a dotted path into a source's state of play, not just a signal key
    v = expr_mod.evaluate(
        FactTest(fact="atom.week_to_date.completed_week_to_date", op="==", value=15),
        facts)
    check("a path into source state resolves", v.value, True)

    check("the explanation names the value it saw",
          "is 3" in expr_mod.evaluate(
              FactTest(fact="atom.luke.islands_completed_today", op=">=", value=3),
              facts).explanation, True)


# ═════════════════════════════════════════════════════════════════════════════
# 2. The verdict cache — survives an identical poll, dies when the facts move
# ═════════════════════════════════════════════════════════════════════════════
async def test_verdict_cache():
    print("\n── the verdict cache ────────────────────────────────────────")
    ctx = build_ctx(signals={"atom.luke.on_track": False})
    v2 = RulesV2(ctx)
    auto = Automation(id="a1", name="cache",
                      trigger=TriggerSpec(mode="picked",
                                          picked=[OnFactTrigger(fact="atom.luke.on_track")]),
                      rule=RuleSpec(mode="text", text="Luke is on track"),
                      when_true=OutcomeSpec(mode="picked",
                                            picked=[SetSelector(state=ServiceState.allowed,
                                                                groups=["kids"])]))
    ctx.db.upsert_automation(auto)

    ctx.compiler.queue("rule:", {"value": False, "explanation": "15 of 18 due",
                                 "facts_used": ["atom.week_to_date"], "missing": []})
    facts = await FactSnapshot.build(ctx)
    first = await v2.judge.verdict(ctx.db.get_automation("a1"), facts)
    check("first judgement calls the model", first.by, "judge")
    auto.verdict = first
    ctx.db.upsert_automation(auto)

    # an identical poll: same state hash, so the verdict stands
    facts2 = await FactSnapshot.build(ctx)
    again = await v2.judge.verdict(ctx.db.get_automation("a1"), facts2)
    check("an identical poll re-uses the verdict", again.by, "cache")
    check("…and does not call the model", len(ctx.compiler.calls), 1)

    # the source's facts move
    ctx.db.hashes["atom"] = "atomhash2"
    ctx.compiler.queue("rule:", {"value": True, "explanation": "18 of 18",
                                 "facts_used": ["atom.week_to_date"], "missing": []})
    facts3 = await FactSnapshot.build(ctx)
    moved = await v2.judge.verdict(ctx.db.get_automation("a1"), facts3)
    check("new facts invalidate the verdict", moved.by, "judge")
    check("…and the answer changes", moved.value, True)

    # midnight: the same facts, a new day
    auto.verdict = moved
    ctx.db.upsert_automation(auto)
    facts4 = await FactSnapshot.build(ctx)
    facts4.clock["date"] = "2099-01-01"
    check("a new day invalidates a verdict about 'today'",
          v2.judge.cached(ctx.db.get_automation("a1"), facts4), None)

    # a judge that named nothing must never be re-used
    v = v2.judge._validate({"value": True, "explanation": "because", "facts_used": []},
                           "some rule", facts)
    check("a verdict naming no facts has no fingerprint", v.fingerprint, {})
    auto.verdict = v
    ctx.db.upsert_automation(auto)
    check("…so it is never cached",
          v2.judge.cached(ctx.db.get_automation("a1"), facts), None)


# ═════════════════════════════════════════════════════════════════════════════
# 3. Watch lists — a fact wakes only what is watching it
# ═════════════════════════════════════════════════════════════════════════════
async def test_watch_lists():
    print("\n── watch lists ──────────────────────────────────────────────")
    ctx = build_ctx(signals={"atom.luke.on_track": False,
                             "weduc.luke.school_day_today": True})
    v2 = RulesV2(ctx)

    watcher = Automation(
        id="watcher", name="watches atom",
        trigger=TriggerSpec(mode="picked", picked=[OnFactTrigger(fact="atom.luke.on_track")]),
        rule=RuleSpec(mode="picked", expr=FactTest(fact="atom.luke.on_track", op="is")),
        when_true=OutcomeSpec(mode="picked",
                              picked=[SetSelector(state=ServiceState.allowed, groups=["kids"])]),
        when_false=OutcomeSpec(mode="picked",
                               picked=[SetSelector(state=ServiceState.blocked, groups=["kids"])]))
    sleeper = Automation(
        id="sleeper", name="watches nothing",
        trigger=TriggerSpec(mode="picked", picked=[AtTrigger(at="20:00")]),
        rule=RuleSpec(mode="always"),
        when_true=OutcomeSpec(mode="picked",
                              picked=[SetSelector(state=ServiceState.blocked, groups=["tv"])]))
    ctx.db.upsert_automation(watcher)
    ctx.db.upsert_automation(sleeper)

    check("the watcher watches its fact", v2.watch_keys(ctx.db.get_automation("watcher")),
          ["atom.luke.on_track"])
    check("a clock-only automation watches nothing",
          v2.watch_keys(ctx.db.get_automation("sleeper")), [])

    await v2.start()
    ctx.db.hashes["atom"] = "moved"
    await ctx.bus.emit(Signal(key="atom.luke.on_track", value=True))
    fired = {e.automation_id for e in ctx.db.evals}
    check("a fact change wakes the automation watching it", "watcher" in fired, True)
    check("…and leaves the clock-driven one asleep", "sleeper" in fired, False)

    # an unrelated fact must wake nothing. This is the seed-3 bug: a ParentPay club
    # booking used to re-evaluate a rule that had nothing to do with it, at ~22k tokens.
    before = len(ctx.db.evals)
    await ctx.bus.emit(Signal(key="parentpay.luke.club_booked_tomorrow", value=True))
    check("an unwatched fact wakes nothing", len(ctx.db.evals), before)
    await v2.stop()


# ═════════════════════════════════════════════════════════════════════════════
# 4. Guard vs rule — "don't look" is not "the answer is no"
# ═════════════════════════════════════════════════════════════════════════════
async def test_guard_vs_rule():
    print("\n── guard vs rule ────────────────────────────────────────────")
    # Not a school day. The guard should stop the look entirely; the same condition
    # written into the RULE would instead answer "false" and block the child.
    ctx = build_ctx(signals={"weduc.luke.school_day_today": False,
                             "atom.luke.on_track": True})
    v2 = RulesV2(ctx)
    guarded = Automation(
        id="guarded", name="school days only",
        trigger=TriggerSpec(mode="picked", picked=[AtTrigger(at="16:00")],
                            guard=FactTest(fact="weduc.luke.school_day_today", op="is")),
        rule=RuleSpec(mode="picked", expr=FactTest(fact="atom.luke.on_track", op="is")),
        when_true=OutcomeSpec(mode="picked",
                              picked=[SetSelector(state=ServiceState.allowed, groups=["kids"])]),
        when_false=OutcomeSpec(mode="picked",
                               picked=[SetSelector(state=ServiceState.blocked, groups=["kids"])]))
    ctx.db.upsert_automation(guarded)
    ev = await v2.fire("guarded", "time")
    check("a failing guard stops the look", ev.status, "guarded")
    check("…and applies nothing", ctx.adguard.writes, [])
    check("…and never reaches the rule", ev.verdict, None)

    # The same condition written into the RULE instead. Streaming is currently on, and
    # the non-school day now reads as "not on track" and takes it away — which is the
    # whole reason a guard and a rule have to stay different things.
    for device in ctx.adguard.blocked.values():
        device.clear()
    misplaced = guarded.model_copy(deep=True)
    misplaced.id = "misplaced"
    misplaced.trigger = TriggerSpec(mode="picked", picked=[AtTrigger(at="16:00")])
    misplaced.rule = RuleSpec(mode="picked", expr=AllOf(of=[
        FactTest(fact="weduc.luke.school_day_today", op="is"),
        FactTest(fact="atom.luke.on_track", op="is")]))
    ctx.db.upsert_automation(misplaced)
    ev = await v2.fire("misplaced", "time")
    check("the same test in the RULE blocks instead", ev.branch, "when_false")
    check("…and really does take streaming away on a day off",
          ctx.adguard.writes, ["set_group kids=blocked"])


# ═════════════════════════════════════════════════════════════════════════════
# 5. Selector expansion — resolved against config, at fire time
# ═════════════════════════════════════════════════════════════════════════════
async def test_selectors():
    print("\n── outcome selectors ────────────────────────────────────────")
    ctx = build_ctx()
    facts = await FactSnapshot.build(ctx)
    out = Outcomes(ctx)

    acts = out.expand([SetSelector(state=ServiceState.allowed, category="streaming",
                                   groups=["kids", "tv"])], facts)
    check("a category expands to its services in each group",
          sorted(f"{a.group}/{a.service}" for a in acts),
          ["kids/netflix", "kids/plex", "kids/youtube",
           "tv/netflix", "tv/plex", "tv/youtube"])
    check("…and leaves the uncategorised service alone",
          any(a.service == "xboxlive" for a in acts), False)

    acts = out.expand([SetSelector(state=ServiceState.blocked, groups=["kids"])], facts)
    check("no service named means the whole group", [a.kind for a in acts], ["set_group"])

    acts = out.expand([SetSelector(state=ServiceState.blocked, service="youtube",
                                   device_of="luke")], facts)
    check("device_of resolves to that subject's devices",
          [(a.kind, a.client, a.service) for a in acts],
          [("set_client_service", "surfacelaptop7", "youtube")])
    check("…and does not touch the sibling's iPad",
          any(getattr(a, "client", "") == "Asta iPad" for a in acts), False)

    # A new service appearing in config is picked up with no edit to the automation —
    # the thing eight frozen set_service actions cannot do.
    from warden.models import ServiceConfig
    ctx.config.services.append(ServiceConfig(id="disneyplus", name="Disney+",
                                             groups=["kids", "tv"], category="streaming"))
    acts = out.expand([SetSelector(state=ServiceState.allowed, category="streaming",
                                   groups=["kids"])], facts)
    check("a service added to config joins the category automatically",
          any(a.service == "disneyplus" for a in acts), True)


# ═════════════════════════════════════════════════════════════════════════════
# 6. Idempotence and holds
# ═════════════════════════════════════════════════════════════════════════════
async def test_apply():
    print("\n── applying ─────────────────────────────────────────────────")
    ctx = build_ctx()
    facts = await FactSnapshot.build(ctx)
    out = Outcomes(ctx)
    auto = Automation(id="ap", trigger=TriggerSpec(mode="picked",
                                                   picked=[AtTrigger(at="20:00")]))

    # everything already blocked -> a "block" is a no-op
    results = await out.apply(auto, [SetGroupAction(group="kids",
                                                    state=ServiceState.blocked)],
                              facts, who="test")
    check("a write that changes nothing is skipped", [r.status for r in results],
          ["already"])
    check("…and nothing reaches AdGuard", ctx.adguard.writes, [])

    results = await out.apply(auto, [SetGroupAction(group="kids",
                                                    state=ServiceState.allowed)],
                              facts, who="test")
    check("a real change is applied", [r.status for r in results], ["applied"])
    check("…and reaches AdGuard once", ctx.adguard.writes, ["set_group kids=allowed"])

    # A manual hold, under the two policies. The parent has unblocked YouTube by hand,
    # so the switch really is allowed and a "block" would genuinely move it.
    ctx2 = build_ctx()
    for name in ("Asta iPad", "surfacelaptop7"):
        ctx2.adguard.blocked[name].discard("youtube")
    ctx2.db.pins[("kids", "youtube")] = {"state": "allowed", "actor": "user",
                                         "created_at": "now"}
    facts2 = await FactSnapshot.build(ctx2)
    out2 = Outcomes(ctx2)
    respectful = Automation(id="r", holds="respect",
                            trigger=TriggerSpec(mode="picked",
                                                picked=[OnFactTrigger(fact="x")]))
    res = await out2.apply(respectful, [SetServiceAction(group="kids", service="youtube",
                                                         state=ServiceState.blocked)],
                           facts2, who="test")
    check("a fact-driven automation spares a parent's hold",
          [r.status for r in res], ["spared"])

    resetting = Automation(id="s", holds="reset",
                           trigger=TriggerSpec(mode="picked",
                                               picked=[AtTrigger(at="20:00")]))
    res = await out2.apply(resetting, [SetServiceAction(group="kids", service="youtube",
                                                        state=ServiceState.blocked)],
                           facts2, who="test")
    check("a scheduled automation IS the reset the hold waits for",
          [r.status for r in res], ["applied"])

    check("the default policy for a clock trigger is reset",
          resetting.model_copy(update={"holds": None}).hold_policy(), "reset")
    check("the default policy for a fact trigger is respect",
          respectful.model_copy(update={"holds": None}).hold_policy(), "respect")


# ═════════════════════════════════════════════════════════════════════════════
# 7. Stale data, undecided rules, unresolved outcomes
# ═════════════════════════════════════════════════════════════════════════════
async def test_refusals():
    print("\n── refusing to act ──────────────────────────────────────────")
    # Atom is serving fixtures against a dead session — the real incident that put the
    # kids' blocks on all day after Luke had finished his work.
    ctx = build_ctx(atom_state={"data_quality": {"live": False, "note": "session expired"},
                                "week_to_date": {"completed_week_to_date": 5}})
    v2 = RulesV2(ctx)
    auto = Automation(
        id="stale", trigger=TriggerSpec(mode="picked", picked=[AtTrigger(at="16:00")]),
        rule=RuleSpec(mode="picked", expr=FactTest(fact="atom.week_to_date.completed_week_to_date",
                                                   op=">=", value=18)),
        when_false=OutcomeSpec(mode="picked",
                               picked=[SetSelector(state=ServiceState.blocked, groups=["kids"])]))
    ctx.db.upsert_automation(auto)
    ev = await v2.fire("stale", "time")
    check("stale data refuses the evaluation", ev.status, "refused")
    check("…naming the source", "atom" in ev.detail, True)
    check("…and moves nothing", ctx.adguard.writes, [])

    # An automation that reads a DIFFERENT source is unaffected — v1 paused every
    # dynamic rule when any one source went stale.
    other = Automation(
        id="other", trigger=TriggerSpec(mode="picked", picked=[AtTrigger(at="16:00")]),
        rule=RuleSpec(mode="picked",
                      expr=FactTest(fact="weduc.luke.school_day_today", op="is")),
        when_true=OutcomeSpec(mode="picked",
                              picked=[SetSelector(state=ServiceState.allowed, groups=["tv"])]))
    ctx.bus._v["weduc.luke.school_day_today"] = Signal(
        key="weduc.luke.school_day_today", value=True, source="weduc")
    ctx.db.upsert_automation(other)
    ev = await v2.fire("other", "time")
    check("one stale source does not pause an unrelated automation",
          ev.status in ("acted", "noop"), True)

    # an undecided rule fires nothing
    ctx2 = build_ctx()
    v2b = RulesV2(ctx2)
    undecided = Automation(
        id="u", trigger=TriggerSpec(mode="picked", picked=[AtTrigger(at="16:00")]),
        rule=RuleSpec(mode="picked", expr=FactTest(fact="atom.luke.nothing_here", op="is")),
        when_false=OutcomeSpec(mode="picked",
                               picked=[SetSelector(state=ServiceState.blocked, groups=["kids"])]))
    ctx2.db.upsert_automation(undecided)
    ev = await v2b.fire("u", "time")
    check("an UNDECIDED rule fires no outcome", ev.status, "undecided")
    check("…and takes nothing away", ctx2.adguard.writes, [])

    # an outcome that cannot be resolved leaves the verdict unacted, so the next
    # firing retries rather than waiting for the answer to change
    ctx3 = build_ctx(signals={"atom.luke.on_track": True})
    v2c = RulesV2(ctx3)
    ctx3.compiler.backend = False
    unresolvable = Automation(
        id="x", trigger=TriggerSpec(mode="picked", picked=[AtTrigger(at="16:00")]),
        rule=RuleSpec(mode="picked", expr=FactTest(fact="atom.luke.on_track", op="is")),
        when_true=OutcomeSpec(mode="text", text="switch the streaming back on"))
    ctx3.db.upsert_automation(unresolvable)
    ev = await v2c.fire("x", "time")
    check("an unresolvable outcome is recorded, not guessed", ev.status, "unresolved")
    check("…and the verdict is NOT marked as acted on",
          ctx3.db.get_automation("x").last_acted_value, None)


# ═════════════════════════════════════════════════════════════════════════════
# 7b. The payload's own spellings, and the wait before a written rule judges
# ═════════════════════════════════════════════════════════════════════════════
async def test_payload_spellings():
    print("\n── facts named the way the judge sees them ──────────────────")
    # 2026-10-22, 19:00: the judge cited `sources.atom.…` (that is where for_judge puts
    # it), nothing recognised the prefix, so the wait for Atom's on-the-hour poll was
    # skipped and Luke was judged on the previous hour's islands.
    ctx = build_ctx()
    facts = await FactSnapshot.build(ctx)
    check("sources.<key>.… resolves into that source's state",
          facts.fact_value("sources.atom.week_to_date.completed_week_to_date"), (True, 15))
    check("…and is attributed to the source", facts.source_of("sources.atom.week_to_date"),
          "atom")
    check("now.… resolves to the clock", facts.fact_value("now.date"),
          (True, facts.clock["date"]))
    check("a verdict citing sources.atom.… is stamped with Atom's state hash",
          facts.fingerprint(["sources.atom.week_to_date"]).get("src:atom"), "atomhash1")

    stale_ctx = build_ctx(atom_state={"data_quality": {"live": False, "note": "expired"}})
    stale = (await FactSnapshot.build(stale_ctx)).stale_among(["sources.atom.week_to_date"])
    check("…and is refused when Atom is not live", [s["source"] for s in stale], ["atom"])

    # A written rule waits for collection whatever the last verdict happened to cite.
    waits = []

    async def ensure_fresh(timeout=None):
        waits.append(True)
        return ["atom"]
    ctx.registry = types.SimpleNamespace(ensure_fresh=ensure_fresh)
    v2 = RulesV2(ctx)
    auto = Automation(
        id="written", trigger=TriggerSpec(mode="picked", picked=[AtTrigger(at="19:00")]),
        rule=RuleSpec(mode="text", text="Luke has done all three pieces of work"),
        when_true=OutcomeSpec(mode="picked",
                              picked=[SetSelector(state=ServiceState.allowed, groups=["kids"])]),
        verdict=Verdict(value=False, explanation="numbers not done",
                        facts_used=["practice.luke.numbers_done_today"],
                        at=utcnow(), by="judge"))
    ctx.db.upsert_automation(auto)
    ctx.compiler.queue("rule:", {"value": True, "explanation": "all three done",
                                 "facts_used": ["sources.atom.week_to_date"], "missing": []})
    ev = await v2.fire("written", "time")
    check("a written rule waits for collection though its last verdict cited no source",
          (waits, ev.waited_for), ([True], ["atom"]))


async def test_judge_model_fallback():
    print("\n── which model judges ───────────────────────────────────────")
    import os
    from warden.config import Settings
    saved = {k: os.environ.get(k) for k in ("WARDEN_JUDGE_MODEL", "WARDEN_EVAL_MODEL")}
    try:
        # .env ships the line blank; blank must mean "fall back", as the docs say.
        os.environ["WARDEN_JUDGE_MODEL"] = ""
        os.environ["WARDEN_EVAL_MODEL"] = "claude-sonnet-5"
        check("a blank WARDEN_JUDGE_MODEL falls back to WARDEN_EVAL_MODEL",
              Settings.from_env().judge_model, "claude-sonnet-5")
        os.environ["WARDEN_JUDGE_MODEL"] = "claude-opus-5-5"
        check("…and a set one wins", Settings.from_env().judge_model, "claude-opus-5-5")
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


# ═════════════════════════════════════════════════════════════════════════════
# 8. act-on-change
# ═════════════════════════════════════════════════════════════════════════════
async def test_act_on_change():
    print("\n── acting only when the answer moves ────────────────────────")
    ctx = build_ctx(signals={"atom.luke.on_track": True})
    v2 = RulesV2(ctx)
    auto = Automation(
        id="c", trigger=TriggerSpec(mode="picked",
                                    picked=[OnFactTrigger(fact="atom.luke.on_track")]),
        rule=RuleSpec(mode="picked", expr=FactTest(fact="atom.luke.on_track", op="is")),
        when_true=OutcomeSpec(mode="picked",
                              picked=[SetSelector(state=ServiceState.allowed, groups=["kids"])]))
    ctx.db.upsert_automation(auto)
    ev = await v2.fire("c", "fact:atom.luke.on_track")
    check("the first firing acts", ev.status, "acted")
    ev = await v2.fire("c", "fact:atom.luke.on_track")
    check("the same answer again changes nothing", ev.status, "unchanged")
    check("…and issues no second write", len(ctx.adguard.writes), 1)

    # a clock trigger re-asserts regardless — the 8pm switch-off must always land
    at_eight = Automation(
        id="eight", trigger=TriggerSpec(mode="picked", picked=[AtTrigger(at="20:00")]),
        rule=RuleSpec(mode="always"),
        when_true=OutcomeSpec(mode="picked",
                              picked=[SetSelector(state=ServiceState.blocked, groups=["kids"])]))
    ctx.db.upsert_automation(at_eight)
    check("a clock trigger acts every time", at_eight.trigger.act_mode(), "always")
    ev = await v2.fire("eight", "time")
    check("…and re-asserts the block", ev.status, "acted")


async def test_asked():
    """Luke's "check now": wakes only the rules watching his work, and acts like a
    watched fact — only when the answer moves."""
    print("\n── a child asking \"check now\" ─────────────────────────────")
    from warden.checknow import CheckNow
    from warden.rules.v2.spec import Plan

    ctx = build_ctx(signals={"practice.luke.numbers_done_today": True})
    v2 = RulesV2(ctx)
    ctx.engine = v2
    allow = OutcomeSpec(mode="picked",
                        picked=[SetSelector(state=ServiceState.allowed, groups=["kids"])])
    numbers = FactTest(fact="practice.luke.numbers_done_today", op="is")
    ctx.db.upsert_automation(Automation(
        id="his", name="Screens follow Luke's work",
        trigger=TriggerSpec(mode="picked",
                            picked=[OnFactTrigger(fact="practice.luke.numbers_done_today")]),
        rule=RuleSpec(mode="picked", expr=numbers), when_true=allow))
    # a written trigger whose plan is watching his facts right now (seed-3 by day)…
    ctx.db.upsert_automation(Automation(
        id="planned", trigger=TriggerSpec(mode="text", text="hourly till 7pm"),
        rule=RuleSpec(mode="picked", expr=numbers), when_true=allow,
        plan=Plan(watch=["handwriting.luke.up_to_date"])))
    # …and the same once the planner has stopped watching (seed-3 after 7pm)
    ctx.db.upsert_automation(Automation(
        id="asleep", trigger=TriggerSpec(mode="text", text="hourly till 7pm"),
        rule=RuleSpec(mode="picked", expr=numbers), when_true=allow,
        plan=Plan(next_at=utcnow() + timedelta(hours=14), watch=[])))
    ctx.db.upsert_automation(Automation(
        id="timed", trigger=TriggerSpec(mode="picked", picked=[
            OnFactTrigger(fact="practice.luke.numbers_done_today")]),
        rule=RuleSpec(mode="always"), when_true=allow))
    ctx.db.upsert_automation(Automation(
        id="off", enabled=False, trigger=TriggerSpec(mode="picked", picked=[
            OnFactTrigger(fact="practice.luke.numbers_done_today")]),
        rule=RuleSpec(mode="picked", expr=numbers), when_true=allow))
    ctx.db.upsert_automation(Automation(
        id="hers", trigger=TriggerSpec(mode="picked",
                                       picked=[OnFactTrigger(fact="atom.asta.on_track")]),
        rule=RuleSpec(mode="picked", expr=numbers), when_true=allow))

    check("waiting on Luke: the rules watching his facts right now — no timed action, "
          "nothing switched off, nothing asleep, nobody else's",
          sorted(a.id for a in v2.waiting_on("luke")), ["his", "planned"])
    check("…and only Asta's for Asta", [a.id for a in v2.waiting_on("asta")], ["hers"])

    ev = await v2.fire("his", "asked:luke")
    check("asking acts on a first answer", ev.status, "acted")
    ev = await v2.fire("his", "asked:luke")
    check("…and asking again with the same answer re-applies nothing", ev.status,
          "unchanged")
    ev = await v2.fire("his", "manual")
    check("(a parent's Run still goes through to the outcome — already allowed, so "
          "nothing to write)", ev.status, "noop")

    # the button itself, against the same house
    ctx.db.upsert_automation(ctx.db.get_automation("planned").model_copy(
        update={"enabled": False}))
    ctx.db.upsert_automation(ctx.db.get_automation("his").model_copy(
        update={"last_acted_value": None}))
    await ctx.adguard.set_group("kids", ServiceState.blocked)       # the 8am block
    check_now = CheckNow(ctx)
    check("the strip offers the button while a rule is waiting",
          check_now.status("luke")["available"], True)
    out = await check_now.run("luke")
    check("pressing it wakes the waiting rule as asked:luke",
          [(r["id"], r["answer"], r["status"]) for r in out["rules"]],
          [("his", True, "acted")])
    check_true("…recorded as the child asking",
               ctx.db.evals[-1].fired_by == "asked:luke")
    check_true("…with a line in the feed", any(a[1] == "check_now" for a in ctx.audits))
    before = len(ctx.db.evals)
    again = await check_now.run("luke")
    check("a second press inside the cooldown gets the last answer, not another look",
          (again.get("repeat"), len(ctx.db.evals)), (True, before))
    check_true("…and says how long until it can look again", again["cooldown_left"] > 0)

    for aid in ("his", "timed", "hers"):
        ctx.db.upsert_automation(ctx.db.get_automation(aid).model_copy(
            update={"enabled": False}))
    idle = CheckNow(ctx)
    st = idle.status("luke")
    check("with nothing waiting on him the button is not offered", st["available"], False)
    check_true("…and the strip can say when Warden looks next", st["next_look"])
    before = len(ctx.db.evals)
    out = await idle.run("luke")
    check("…and a press anyway wakes nothing", (out["rules"], len(ctx.db.evals)),
          ([], before))


async def test_asked_settled():
    """A press with nothing new to show costs nothing: a written rule's guard and judge
    are ~30k tokens, and a seven-year-old can press the button all afternoon."""
    print("\n── \"check now\" with nothing new: no model call ─────────────")
    from warden.checknow import CheckNow

    ctx = build_ctx(signals={})
    # as published live: a service, not a scraped source, so it has no state hash
    ctx.bus._v["practice.luke.numbers_done_today"] = Signal(
        key="practice.luke.numbers_done_today", value=False, source="practice")
    v2 = RulesV2(ctx)
    ctx.engine = v2
    ctx.db.upsert_automation(Automation(
        id="seed-3", name="Screens follow Luke's daily work",
        trigger=TriggerSpec(mode="picked",
                            picked=[OnFactTrigger(fact="practice.luke.numbers_done_today")]),
        rule=RuleSpec(mode="text", text="Luke has done his numbers today."),
        when_true=OutcomeSpec(mode="picked", picked=[
            SetSelector(state=ServiceState.allowed, groups=["kids"])]),
        when_false=OutcomeSpec(mode="picked", picked=[
            SetSelector(state=ServiceState.blocked, groups=["kids"])])))
    ctx.compiler.queue("rule:", {"value": False, "explanation": "numbers not done",
                                 "facts_used": ["practice.luke.numbers_done_today"],
                                 "missing": []})
    ev = await v2.fire("seed-3", "time")
    check("the hourly look judges: not yet (already blocked, so nothing to write)",
          (ev.status, ev.verdict.value), ("noop", False))
    calls, evals = len(ctx.compiler.calls), len(ctx.db.evals)

    out = await CheckNow(ctx).run("luke")
    r = out["rules"][0]
    check("a press with nothing new is answered from that look",
          (r["answer"], r["status"], r.get("settled"), r["explanation"]),
          (False, "unchanged", True, "numbers not done"))
    check("…with no model call and no firing",
          (len(ctx.compiler.calls), len(ctx.db.evals)), (calls, evals))

    ctx.bus._v["practice.luke.numbers_done_today"] = Signal(
        key="practice.luke.numbers_done_today", value=True,
        source="practice")                                            # he did them
    ctx.compiler.queue("rule:", {"value": True, "explanation": "numbers done",
                                 "facts_used": ["practice.luke.numbers_done_today"],
                                 "missing": []})
    out = await CheckNow(ctx).run("luke")
    r = out["rules"][0]
    check("a press after he has done something is judged afresh, and acts",
          (r["answer"], r["status"], r["applied"], r.get("settled")),
          (True, "acted", True, None))
    check("…which is the one model call", len(ctx.compiler.calls), calls + 1)

    # a verdict that was never acted on (the outcome failed, say) must be retried
    auto = ctx.db.get_automation("seed-3")
    ctx.db.upsert_automation(auto.model_copy(update={"last_acted_value": None}))
    snap = await FactSnapshot.build(ctx)
    check("a verdict not yet acted on is never 'settled'",
          v2.settled(ctx.db.get_automation("seed-3"), snap), None)


# ═════════════════════════════════════════════════════════════════════════════
# 9. A parsed sentence becomes a picked rule (first-boot seeding, no model)
# ═════════════════════════════════════════════════════════════════════════════
async def test_parsed():
    print("\n── a parsed sentence as a rule ──────────────────────────────")
    text = ("At 8pm every day, block everything for the kids group and for the TVs, "
            "and stop the Plex server.")
    a = from_parsed("seed-1", text, CompiledRule(
        trigger=ScheduleTrigger(cron="0 20 * * *"),
        actions=[SetGroupAction(group="kids", state=ServiceState.blocked),
                 SetGroupAction(group="tv", state=ServiceState.blocked),
                 SetHostServiceAction(service="plex_server", running=False)]))
    check("a cron becomes a picked `at` trigger", [t.kind for t in a.trigger.picked], ["at"])
    check("…at the right time", a.trigger.picked[0].at, "20:00")
    check("…with nothing to decide", a.rule.mode, "always")
    check("…and the same actions, in order",
          [x.kind for x in a.when_true.picked],
          ["set_group", "set_group", "set_host_service"])
    check("…holding the 'reset' policy that clears a manual hold", a.hold_policy(), "reset")
    check("…and keeping the sentence it came from", a.origin_text, text)

    a = from_parsed("w", "weekday rule", CompiledRule(
        trigger=ScheduleTrigger(cron="30 15 * * 1-5"),
        actions=[SetServiceAction(group="kids", service="youtube", state=ServiceState.blocked)]))
    check("cron day-of-week converts to Monday-first days",
          a.trigger.picked[0].days, [0, 1, 2, 3, 4])

    a = from_parsed("o", "odd", CompiledRule(
        trigger=ScheduleTrigger(cron="*/15 9-17 * * *"),
        actions=[SetGroupAction(group="tv", state=ServiceState.blocked)]))
    check("a cron `at` can't express keeps the raw expression", a.trigger.picked[0].kind, "cron")

    a = from_parsed("s", "when luke finishes", CompiledRule(
        trigger=SignalTrigger(signal="atom.luke.daily_complete", edge="becomes_true"),
        actions=[SetServiceAction(group="kids", service="youtube", state=ServiceState.allowed)]))
    check("a signal trigger becomes an on_fact trigger",
          (a.trigger.picked[0].kind, a.trigger.picked[0].fact),
          ("on_fact", "atom.luke.daily_complete"))
    check("…and takes the 'respect' hold policy", a.hold_policy(), "respect")

    a = from_parsed("m", "block youtube", CompiledRule(
        trigger=V1Manual(),
        actions=[SetServiceAction(group="kids", service="youtube", state=ServiceState.blocked)]))
    check("no recognised trigger says so rather than guessing",
          ([t.kind for t in a.trigger.picked], bool(a.notes)), (["manual"], True))


# ═════════════════════════════════════════════════════════════════════════════
# 10. The planner — picked arithmetic, and validation of what a model returns
# ═════════════════════════════════════════════════════════════════════════════
async def test_planner():
    print("\n── planning ─────────────────────────────────────────────────")
    ctx = build_ctx()
    p = Planner(ctx)
    check("an `at` becomes the right cron", Planner._at_cron(AtTrigger(at="16:05")),
          "5 16 * * *")
    check("…with Monday-first days mapped to cron's Sunday-first",
          Planner._at_cron(AtTrigger(at="08:00", days=[0, 6])), "0 8 * * 1,0")

    auto = Automation(id="p1", trigger=TriggerSpec(
        mode="picked", picked=[AtTrigger(at="20:00"),
                               OnFactTrigger(fact="atom.luke.on_track")]))
    plan = p.plan_picked(auto)
    check("a picked plan needs no model", plan.by, "picked")
    check("…and watches the fact it was given", plan.watch, ["atom.luke.on_track"])
    check("…and schedules the clock trigger", plan.next_at is not None, True)

    facts = await FactSnapshot.build(ctx)
    tomorrow = (datetime.now(timezone.utc) + timedelta(days=1)).strftime("%Y-%m-%d")
    got = p._validate({"next_at_local": f"{tomorrow} 16:00",
                       "watch": ["atom.luke.on_track", "made.up.key"],
                       "why": "school day"}, facts)
    check("an unknown fact to watch is dropped", got.watch, ["atom.luke.on_track"])
    check("…and the drop is said out loud", "made.up.key" in got.note, True)

    got = p._validate({"next_at_local": "2020-01-01 09:00", "watch": [], "why": ""}, facts)
    check("a time in the past is clamped forward",
          got.next_at > utcnow() + timedelta(minutes=4), True)
    check("…and says so", "clamped" in got.note, True)

    got = p._validate({"next_at_local": None, "watch": [], "why": "nothing"}, facts)
    check("no time and nothing to watch falls back to an hour",
          got.next_at is not None, True)

    # the planner is given the fact MENU, never the source payloads
    slice_ = facts.for_planner()
    check("the planner never sees a source's state of play",
          "sources" in slice_, False)
    check("…but does see the school calendar", "school_calendar" in slice_, True)
    check("the judge does see the sources", "sources" in facts.for_judge(), True)
    check("…and never sees the switches", "switches" in facts.for_judge(), False)
    check("the resolver sees the switches", "switches" in facts.for_resolver(), True)
    check("…and never the sources", "sources" in facts.for_resolver(), False)


# ═════════════════════════════════════════════════════════════════════════════
# 11. A dry run (the Test button) applies nothing and records nothing
# ═════════════════════════════════════════════════════════════════════════════
async def test_dry():
    print("\n── a dry run ────────────────────────────────────────────────")
    ctx = build_ctx(signals={"atom.luke.on_track": True})
    v2 = RulesV2(ctx)
    auto = Automation(
        id="sh", trigger=TriggerSpec(mode="picked", picked=[AtTrigger(at="16:00")]),
        rule=RuleSpec(mode="picked", expr=FactTest(fact="atom.luke.on_track", op="is")),
        when_true=OutcomeSpec(mode="picked",
                              picked=[SetSelector(state=ServiceState.allowed, groups=["kids"])]))
    ctx.db.upsert_automation(auto)
    ev = await v2.fire("sh", "manual", dry=True)
    check("a dry run says what it would do", ev.status, "would_act")
    check("…marked as dry", ev.mode, "dry")
    check("…and touches nothing", ctx.adguard.writes, [])
    check("…and records no evaluation", len(ctx.db.evals), 0)

    ev = await v2.fire("sh", "time")
    check("the same firing for real acts", ev.status, "acted")
    check("…marked as on", ev.mode, "on")
    check("…and writes the switch", len(ctx.adguard.writes) > 0, True)


# ═════════════════════════════════════════════════════════════════════════════
# 12. A written automation end to end, with scripted model replies
# ═════════════════════════════════════════════════════════════════════════════
async def test_text_end_to_end():
    print("\n── a written automation, end to end ─────────────────────────")
    ctx = build_ctx(signals={"atom.luke.on_track": False})
    v2 = RulesV2(ctx)
    auto = Automation(
        id="seed-3", name="Streaming follows Atom",
        trigger=TriggerSpec(mode="text",
                            text="On school days first look at 4pm, then hourly until 7pm."),
        rule=RuleSpec(mode="text", text="Luke is on track with his Atom learning."),
        when_true=OutcomeSpec(mode="text", text="Switch everything back on for the kids "
                                                "group and the TVs."),
        when_false=OutcomeSpec(mode="text", text="Everything off for the kids group and "
                                                 "the TVs."),
        holds="respect")
    ctx.db.upsert_automation(auto)

    ctx.compiler.queue("rule:", {"value": True, "explanation": "18 of 18 islands done",
                                 "facts_used": ["atom.week_to_date"], "missing": []})
    ctx.compiler.queue("outcome:", {"actions": [
        {"kind": "set_group", "group": "kids", "state": "allowed"},
        {"kind": "set_group", "group": "tv", "state": "allowed"}],
        "reason": "on track, so everything back on"})
    tomorrow = (datetime.now(timezone.utc) + timedelta(days=1)).strftime("%Y-%m-%d")
    ctx.compiler.queue("trigger:", {"next_at_local": f"{tomorrow} 16:00",
                                    "watch": ["atom.luke.on_track"],
                                    "why": "next school day at 4pm"})

    ev = await v2.fire("seed-3", "time")
    check("the whole thing acts", ev.status, "acted")
    check("both groups are switched on — not one of them",
          sorted(ctx.adguard.writes), ["set_group kids=allowed", "set_group tv=allowed"])
    check("the branch is recorded", ev.branch, "when_true")
    check("the verdict's reasoning is kept", ev.verdict.explanation, "18 of 18 islands done")
    check("the plan is re-armed from the trigger", ev.plan.watch, ["atom.luke.on_track"])

    purposes = [p for p, _ in ctx.compiler.calls]
    check("exactly three calls, one per decision", len(purposes), 3)
    check("…and each is filed under its own purpose",
          [p.split(":")[0] for p in purposes], ["rule", "outcome", "trigger"])

    # the judge's payload carries the facts and nothing about actions
    rule_payload = next(u for p, u in ctx.compiler.calls if p.startswith("rule:"))
    check("the judge is not shown the action catalogue",
          "catalogue" in rule_payload or "switches" in rule_payload, False)
    outcome_payload = next(u for p, u in ctx.compiler.calls if p.startswith("outcome:"))
    check("the resolver IS shown the catalogue", "catalogue" in outcome_payload, True)
    check("…and is told the verdict rather than asked for one",
          outcome_payload["verdict"]["value"], True)

    # an invalid action from the model is dropped and reported, not applied silently
    out = Outcomes(ctx)
    actions, dropped = out.parse_actions([
        {"kind": "set_group", "group": "kids", "state": "blocked"},
        {"kind": "set_group", "group": "nonexistent", "state": "blocked"},
        {"kind": "set_service", "group": "tv", "service": "not_a_service",
         "state": "blocked"}])
    check("an invalid action is dropped", len(actions), 1)
    check("…and reported rather than silently ignored", len(dropped), 2)

    # A state that is missing or misspelled must never be read as "allowed". This is
    # the fail-open that turned "keep everything blocked" into group=allowed.
    actions, dropped = out.parse_actions([
        {"kind": "set_group", "group": "kids"},
        {"kind": "set_group", "group": "tv", "state": "block"},
        {"kind": "set_service", "group": "kids", "service": "youtube", "state": "Blocked"}])
    check("a missing or misspelled state is refused, never read as allowed",
          (len(actions), len(dropped)), (0, 3))

    ctx.compiler.queue("outcome:", {"actions": [{"kind": "set_group", "group": "kids"}],
                                    "reason": "block the kids"})
    snap = await FactSnapshot.build(ctx)
    res = await out.resolve_text(auto, "Keep everything blocked for the kids.", "when_false",
                                 Verdict(value=False, explanation="", at=snap.at, by="t"),
                                 snap)
    check("an outcome whose every action was refused is unresolved, not a no-op",
          (bool(res.error), res.actions), (True, []))


async def main() -> int:
    print("Rules engine — offline tests")
    print("=" * 62)
    for fn in (test_expressions, test_verdict_cache, test_watch_lists,
               test_guard_vs_rule, test_selectors, test_apply, test_refusals,
               test_payload_spellings, test_judge_model_fallback,
               test_act_on_change, test_asked, test_asked_settled, test_parsed, test_planner, test_dry,
               test_text_end_to_end):
        try:
            await fn()
        except Exception as e:
            import traceback
            FAIL.append(fn.__name__)
            print(f"  FAIL  {fn.__name__} raised {type(e).__name__}: {e}")
            traceback.print_exc()
    print("\n" + "=" * 62)
    print(f"{len(PASS)} passed, {len(FAIL)} failed")
    if FAIL:
        print("failed: " + ", ".join(FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
