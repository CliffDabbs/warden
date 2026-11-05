"""The rules engine: fire an automation, walk the three decisions, record what happened.

Firing paths, all of them explicit:
  * a picked `at`/`cron` trigger       -> an APScheduler cron job
  * a planned `next_at`                -> a one-shot job, re-armed after every firing
  * a watched fact changing on the bus -> the subscription the trigger's Plan asked for
  * a person                           -> the API
  * a child asking "check now"         -> `asked:<subject>`, only for a rule that is
                                          watching his facts at that moment (see
                                          `waiting_on`), and acting as a watched fact
                                          would: only when the answer moves

That third one is the point. The trigger names its facts, the engine subscribes to
exactly those, and a change to anything else does not wake it — no window, no
heuristic guessing which data a rule might care about.

Every firing applies. The only thing that doesn't is a `dry` evaluation, which is what
the builder's Test button presses.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import Optional

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger as ApsCron
from apscheduler.triggers.date import DateTrigger

from ...models import Signal, utcnow
from . import catalog as catalog_mod
from . import expr as expr_mod
from .describe import Describer
from .expr import _compare
from .facts import FactSnapshot, canonical_fact
from .judge import Judge
from .outcomes import Outcomes
from .planner import Planner
from .spec import (
    ActionResult, AtTrigger, Automation, CronTrigger, Evaluation, OnFactTrigger, Plan,
    Verdict,
)

log = logging.getLogger("warden.rules")

_PLAN_JOB = "v2:plan:"
_CRON_JOB = "v2:cron:"
_REPLAN_JOB = "v2:replan:daily"

# Firings that are clock-driven rather than data-driven. Only these wait for a
# collection — a fact-triggered look is reacting to data that has just landed.
_TIME_FIRINGS = ("time", "manual", "startup", "replan")


class RuleEngine:
    def __init__(self, ctx) -> None:
        self.ctx = ctx
        self.planner = Planner(ctx)
        self.judge = Judge(ctx)
        self.outcomes = Outcomes(ctx)
        self.describer = Describer(ctx)
        self._scheduler: Optional[AsyncIOScheduler] = None
        self._locks: dict[str, asyncio.Lock] = {}
        self._watch: dict[str, set[str]] = {}       # fact key -> automation ids
        self._subscribed = False
        self._started = False

    # ── lifecycle ────────────────────────────────────────────────────────────
    async def start(self) -> None:
        if self._scheduler is None:
            self._scheduler = AsyncIOScheduler(
                timezone=self.ctx.settings.tz,
                job_defaults={"misfire_grace_time": 300, "coalesce": True},
            )
        if not self._scheduler.running:
            self._scheduler.start()
        if not self._subscribed:
            self.ctx.bus.subscribe(self._on_signal)
            self._subscribed = True
        # A daily re-plan, so a calendar change (an INSET day added last night) is
        # picked up and an automation whose one-shot was lost to a crash comes back.
        self._scheduler.add_job(
            self.replan_all, ApsCron(hour=0, minute=5, timezone=self.ctx.settings.tz),
            id=_REPLAN_JOB, replace_existing=True)
        self._started = True
        await self.reload()
        # An enabled rule with no plan (new, edited outside the API, or a plan lost to
        # a crash) would otherwise sit idle until the 00:05 re-plan.
        for auto in self.ctx.db.list_automations():
            if auto.enabled and auto.plan is None:
                try:
                    await self._replan(auto.id)
                except Exception:
                    log.exception("planning %s at startup failed", auto.id)
        log.info("rules engine started (%d rule(s), %d watched fact(s))",
                 len(self.ctx.db.list_automations()), len(self._watch))

    async def stop(self) -> None:
        self._started = False
        if self._scheduler is not None and self._scheduler.running:
            self._scheduler.shutdown(wait=False)
        self._scheduler = None

    async def reload(self) -> None:
        """Rebuild every job and subscription from the stored automations."""
        if self._scheduler is None:
            return
        for job in list(self._scheduler.get_jobs()):
            if job.id.startswith((_PLAN_JOB, _CRON_JOB)):
                self._scheduler.remove_job(job.id)
        self._watch.clear()
        now = utcnow()
        for auto in self.ctx.db.list_automations():
            if not auto.enabled:
                continue
            self._arm_cron(auto)
            for key in self.watch_keys(auto):
                self._watch.setdefault(key, set()).add(auto.id)
            nxt = auto.plan.next_at if auto.plan else None
            if nxt is not None:
                if nxt.tzinfo is None:
                    nxt = nxt.replace(tzinfo=timezone.utc)
                # Anything already overdue is nudged a few seconds out rather than
                # dropped: a restart must not silently lose a pending look.
                self._arm_plan(auto.id, max(nxt, now + timedelta(seconds=15)))

    # ── arming ───────────────────────────────────────────────────────────────
    def _arm_cron(self, auto: Automation) -> None:
        """Picked clock triggers get real cron jobs, so they survive an evaluation
        that failed to re-plan."""
        if self._scheduler is None or auto.trigger.mode != "picked":
            return
        for i, t in enumerate(auto.trigger.picked):
            expr = None
            if isinstance(t, AtTrigger):
                expr = Planner._at_cron(t)
            elif isinstance(t, CronTrigger):
                expr = t.cron
            if not expr:
                continue
            try:
                trig = ApsCron.from_crontab(expr, timezone=self.ctx.settings.tz)
            except Exception as e:
                log.warning("automation %s has a bad cron %r: %s", auto.id, expr, e)
                continue
            self._scheduler.add_job(self._job_fire, trig, args=[auto.id, "time"],
                                    id=f"{_CRON_JOB}{auto.id}:{i}", replace_existing=True)

    def _arm_plan(self, automation_id: str, when: datetime) -> None:
        if self._scheduler is None:
            return
        self._scheduler.add_job(
            self._job_fire, DateTrigger(run_date=when), args=[automation_id, "time"],
            id=f"{_PLAN_JOB}{automation_id}", replace_existing=True,
            misfire_grace_time=3600, coalesce=True)

    def _disarm_plan(self, automation_id: str) -> None:
        if self._scheduler is None:
            return
        try:
            self._scheduler.remove_job(f"{_PLAN_JOB}{automation_id}")
        except Exception:
            pass

    def watch_keys(self, auto: Automation) -> list[str]:
        """Which facts wake this automation early.

        `*` on an on_fact trigger means "whatever the rule reads" — resolved from the
        picked expression, or from what the judge said it used last time.
        """
        keys: list[str] = []
        for t in auto.trigger.picked:
            if not isinstance(t, OnFactTrigger):
                continue
            if t.fact == "*":
                keys.extend(expr_mod.facts_referenced(auto.rule.expr))
                if auto.verdict:
                    keys.extend(auto.verdict.facts_used)
            else:
                keys.append(t.fact)
        if auto.plan:
            keys.extend(auto.plan.watch)
        return list(dict.fromkeys(k for k in keys if k))

    def waiting_on(self, subject: str) -> list[Automation]:
        """The rules waiting on this child's work right now — what "check now" wakes.

        Enabled, with a condition to judge (an `always` rule is a timed action: firing
        it early would just do the 8pm thing at 4pm), and watching at least one of his
        facts at this moment. That last part is the planner's call, re-made at every
        look: seed-3 watches his numbers and page between its first look and 7pm, and
        stops once he is done for the day. So asking can only bring forward a look the
        schedule was going to make anyway — never wake a rule outside its own hours.
        """
        tag = f".{subject}."
        return [auto for auto in self.ctx.db.list_automations()
                if auto.enabled and auto.rule.mode != "always"
                and any(tag in f".{k}." for k in self.watch_keys(auto))]

    def settled(self, auto: Automation, facts: FactSnapshot) -> Optional[Verdict]:
        """The last verdict, when looking again now could not change anything.

        True of an on-change rule whose verdict still holds (the judge's own cache test:
        the facts it rested on are unmoved) and has already been acted on — an
        `asked:` firing would end "unchanged". "Check now" answers from this instead of
        firing, so a child pressing it with nothing new to show costs no model call; a
        written rule's guard and judge are ~30k tokens, and he can press it all day.
        """
        if auto.trigger.act_mode() != "on_change":
            return None
        hit = self.judge.cached(auto, facts)
        if hit is None or auto.last_acted_value != hit.value:
            return None
        return hit

    # ── trigger callbacks ────────────────────────────────────────────────────
    async def _job_fire(self, automation_id: str, fired_by: str) -> None:
        if not self._started:
            return
        try:
            await self.fire(automation_id, fired_by)
        except Exception:
            log.exception("automation %s crashed on a %s firing", automation_id, fired_by)

    def _on_signal(self, signal: Signal, changed: bool, prev: Optional[Signal]):
        return self._handle_signal(signal, changed, prev)

    async def _handle_signal(self, signal: Signal, changed: bool,
                             prev: Optional[Signal]) -> None:
        """A watched fact moved. Only the automations watching THIS key are woken."""
        if not (self._started and changed):
            return
        for automation_id in sorted(self._watch.get(signal.key, set())):
            auto = self.ctx.db.get_automation(automation_id)
            if auto is None or not auto.enabled:
                continue
            if not self._fact_trigger_satisfied(auto, signal):
                continue
            try:
                await self.fire(automation_id, f"fact:{signal.key}")
            except Exception:
                log.exception("automation %s crashed on fact %s", automation_id, signal.key)

    @staticmethod
    def _fact_trigger_satisfied(auto: Automation, signal: Signal) -> bool:
        """A picked on_fact trigger may demand a value, not merely a change."""
        for t in auto.trigger.picked:
            if isinstance(t, OnFactTrigger) and t.fact == signal.key:
                if t.op == "present":
                    return True
                return bool(_compare(signal.value, t.op, t.becomes))
        return True          # woken by the plan's watch list, which carries no condition

    # ── the evaluation, step by step (docs/rules-rework-PLAN.md §4) ──────────
    def _lock(self, automation_id: str) -> asyncio.Lock:
        return self._locks.setdefault(automation_id, asyncio.Lock())

    async def fire(self, automation_id: str, fired_by: str,
                   *, dry: bool = False) -> Optional[Evaluation]:
        """Evaluate one automation. `dry` decides and records nothing and applies
        nothing — that is what the builder's Test button presses."""
        async with self._lock(automation_id):
            auto = self.ctx.db.get_automation(automation_id)
            if auto is None:
                return None
            if not auto.enabled and not dry:
                ev = Evaluation(automation_id=auto.id, fired_by=fired_by, mode="on",
                                status="disabled",
                                detail="this automation is switched off")
                return ev
            return await self._evaluate(auto, fired_by, dry=dry)

    async def _evaluate(self, auto: Automation, fired_by: str, *, dry: bool) -> Evaluation:
        ev = Evaluation(automation_id=auto.id, fired_by=fired_by,
                        mode=("dry" if dry else "on"))

        # 3 — data first, decisions second. A time-based look races the poll it depends
        # on (both anchored to the hour), and facts are read from STORED state, so
        # without this an automation judges the previous cycle and acts a cadence late.
        # A child's "check now" is a look on request too, not a reaction to data that
        # has just landed (checknow.py collects his own sources before asking).
        if ((fired_by in _TIME_FIRINGS or fired_by.startswith("asked:"))
                and self._reads_sources(auto)):
            ev.waited_for = await self._await_collection()

        # 4 — one snapshot; every decision below sees the same instant.
        try:
            facts = await FactSnapshot.build(self.ctx)
        except Exception as e:
            log.exception("could not build the fact snapshot for %s", auto.id)
            ev.status, ev.detail = "error", f"could not read the world: {e}"
            return await self._finish(auto, ev, replan=False, dry=dry)

        # 5 — the guard: "don't look", which is not "the answer is no".
        guard = await self.judge.guard(auto, facts)
        ev.guard = guard
        if guard is not None and guard.value is not True:
            ev.status = "guarded" if guard.value is False else "guard_undecided"
            ev.detail = guard.explanation or "the trigger's guard said not to look"
            return await self._finish(auto, ev, facts=facts, dry=dry)

        # 6a — refuse before paying for a judgement we already know we can't trust.
        stale = facts.stale_among(auto.verdict.facts_used if auto.verdict else [])
        if stale:
            _refused(ev, stale)
            return await self._finish(auto, ev, facts=facts, dry=dry)

        # 6b — the rule.
        verdict = await self.judge.verdict(auto, facts, allow_cache=True)
        ev.verdict = verdict
        if verdict.value is None:
            ev.status = "undecided"
            ev.detail = verdict.explanation or ("undecided: "
                                                + ", ".join(verdict.missing[:4]))
            return await self._finish(auto, ev, facts=facts, dry=dry)

        # 6c — and refuse again on what it actually turned out to use.
        stale = facts.stale_among(verdict.facts_used)
        if stale:
            _refused(ev, stale)
            return await self._finish(auto, ev, facts=facts, dry=dry)

        # 7 — a fact-driven automation acts only when the answer moves, so a data
        # wobble at 21:00 cannot re-open what the 20:00 automation just closed. A
        # child's "check now" is held to the same: it can bring a change forward, but
        # an answer that hasn't moved re-applies nothing a parent has since undone.
        if (auto.trigger.act_mode() == "on_change"
                and fired_by.startswith(("fact:", "asked:"))
                and auto.last_acted_value is not None
                and auto.last_acted_value == verdict.value):
            ev.status = "unchanged"
            ev.detail = f"still {_yn(verdict.value)} — nothing to change"
            return await self._finish(auto, ev, facts=facts, dry=dry)

        # 8 — the outcome, resolved against the house as it is right now.
        spec = auto.outcome_for(verdict.value)
        ev.branch = "when_true" if verdict.value else "when_false"
        if spec is None:
            ev.status = "no_branch"
            ev.detail = f"{_yn(verdict.value)}, and no {ev.branch} outcome is set"
            return await self._finish(auto, ev, facts=facts, dry=dry)
        ev.outcome_text = spec.text if spec.mode == "text" else ""
        resolution = await self.outcomes.resolve(auto, spec, ev.branch, verdict, facts)
        ev.resolution = resolution
        if resolution.error:
            ev.status = "unresolved"
            ev.detail = f"outcome unresolved: {resolution.error}"
            # Deliberately NOT marking the verdict as acted on: the next firing must
            # retry rather than wait for the answer to change.
            return await self._finish(auto, ev, facts=facts, dry=dry)

        # 9 — apply, or (dry) only say what would happen.
        if dry:
            ev.results = self.outcomes.dry(resolution.actions, facts)
            ev.status = ("would_act" if any(r.status == "would" for r in ev.results)
                         else "noop")
            ev.detail = _summarise(ev.results, resolution.reason)
            return await self._finish(auto, ev, facts=facts, dry=dry)

        ev.results = await self.outcomes.apply(auto, resolution.actions, facts,
                                               who=f"automation:{auto.id}")
        moved = [r for r in ev.results if r.status == "applied"]
        errors = [r for r in ev.results if r.status == "error"]
        ev.applied = bool(moved)
        ev.status = "error" if (errors and not moved) else ("acted" if moved else "noop")
        ev.detail = _summarise(ev.results, resolution.reason)
        auto.last_acted_value = verdict.value
        auto.last_acted_at = facts.at
        return await self._finish(auto, ev, facts=facts, dry=dry)

    # ── bookkeeping ──────────────────────────────────────────────────────────
    async def _finish(self, auto: Automation, ev: Evaluation, *,
                      facts: Optional[FactSnapshot] = None, replan: bool = True,
                      dry: bool = False) -> Evaluation:
        """Persist, re-plan, audit. Order matters: the row is written before the
        re-plan reads it back, so a plan can never be built on a stale verdict."""
        if ev.verdict is not None:
            auto.verdict = ev.verdict
        auto.last_status = ev.status
        auto.last_detail = ev.detail[:400]
        auto.last_evaluated_at = ev.at
        if dry:
            ev.plan = auto.plan
            return ev
        try:
            self.ctx.db.upsert_automation(auto)
        except Exception:
            log.exception("could not persist automation %s", auto.id)
        if replan:
            try:
                ev.plan = await self._replan(auto.id, facts)
            except Exception:
                log.exception("re-planning %s failed", auto.id)
        try:
            self.ctx.db.add_automation_evaluation(ev)
        except Exception:
            log.exception("could not record the evaluation of %s", auto.id)
        await self._announce(auto, ev)
        return ev

    async def _replan(self, automation_id: str,
                      facts: Optional[FactSnapshot] = None) -> Optional[Plan]:
        """Ask the trigger when to look next, arm it, and refresh what wakes it."""
        auto = self.ctx.db.get_automation(automation_id)
        if auto is None or not auto.enabled:
            return None
        if facts is None:
            facts = await FactSnapshot.build(self.ctx)
        plan = await self.planner.plan(auto, facts)
        auto.plan = plan
        try:
            self.ctx.db.upsert_automation(auto)
        except Exception:
            log.exception("could not store the plan for %s", automation_id)
        if plan.next_at is not None:
            self._arm_plan(auto.id, max(plan.next_at, utcnow() + timedelta(seconds=15)))
        else:
            self._disarm_plan(auto.id)
        for ids in self._watch.values():
            ids.discard(auto.id)
        for key in self.watch_keys(auto):
            self._watch.setdefault(key, set()).add(auto.id)
        return plan

    async def replan_all(self) -> None:
        for auto in self.ctx.db.list_automations():
            if auto.enabled:
                try:
                    await self._replan(auto.id)
                except Exception:
                    log.exception("daily re-plan of %s failed", auto.id)

    async def _announce(self, auto: Automation, ev: Evaluation) -> None:
        action = "automation"
        detail = f"{ev.status}: {ev.detail}"
        if ev.verdict is not None and ev.verdict.explanation:
            detail += f" | rule: {ev.verdict.explanation}"
        try:
            await self.ctx.audit(f"automation:{auto.id}", action, auto.name or auto.id,
                                 detail[:900], ok=ev.ok())
            if ev.applied:
                await self.ctx.after_change(f"automation:{auto.id}")
        except Exception:
            log.exception("could not announce the evaluation of %s", auto.id)

    # ── helpers ──────────────────────────────────────────────────────────────
    def _reads_sources(self, auto: Automation) -> bool:
        """Might this automation's rule depend on scraped data?

        A picked rule says exactly what it reads. A written rule is assumed to, always:
        the last verdict's facts_used is only what the model happened to cite last time
        (a "numbers aren't done, so no" answer cites no Atom fact at all), and trusting
        it skipped the wait at 19:00 on 2026-10-22 — Atom's islands landed five seconds
        after Luke was judged on the previous hour's. Waiting costs seconds, judging
        stale data costs a child their evening.
        """
        if auto.rule.mode == "always":
            return False
        if auto.rule.mode == "picked":
            return any(self.ctx.config.source(canonical_fact(f).split(".")[0]) is not None
                       for f in expr_mod.facts_referenced(auto.rule.expr))
        return True

    async def _await_collection(self) -> list[str]:
        registry = getattr(self.ctx, "registry", None)
        if registry is None:
            return []
        try:
            return await registry.ensure_fresh() or []
        except Exception:
            log.exception("waiting for fresh source data failed")
            return []

    # ── testing a spec, saved or not ─────────────────────────────────────────
    async def catalog(self) -> dict:
        """The builder's vocabulary, with each fact's live value."""
        try:
            facts = await FactSnapshot.build(self.ctx)
        except Exception:
            log.exception("could not read the world for the catalogue")
            facts = None
        return catalog_mod.build(self.ctx, facts)

    async def test_spec(self, auto: Automation, part: str = "all",
                        branch: str = "") -> dict:
        """Decide one part of an automation, or all of them, and APPLY NOTHING.

        Works on an automation that has never been saved, which is what lets the
        builder show "right now this would…" beside a box someone is still editing.
        Each part is answerable on its own.
        """
        if part == "all":
            ev = await self._evaluate(auto, "manual", dry=True)
            return {"part": "all", "evaluation": ev.model_dump(mode="json")}

        facts = await FactSnapshot.build(self.ctx)
        if part == "trigger":
            plan = await self.planner.plan(auto, facts)
            guard = await self.judge.guard(auto, facts)
            return {"part": "trigger",
                    "plan": plan.model_dump(mode="json"),
                    "guard": guard.model_dump(mode="json") if guard else None,
                    "watch_resolved": self.watch_keys(
                        auto.model_copy(update={"plan": plan}))}
        if part == "guard":
            guard = await self.judge.guard(auto, facts)
            return {"part": "guard",
                    "guard": guard.model_dump(mode="json") if guard else None}
        if part == "rule":
            verdict = await self.judge.verdict(auto, facts, allow_cache=False)
            return {"part": "rule", "verdict": verdict.model_dump(mode="json"),
                    "stale": facts.stale_among(verdict.facts_used)}
        if part == "outcome":
            want = branch or "when_true"
            spec = auto.when_true if want == "when_true" else auto.when_false
            if spec is None or spec.is_empty():
                return {"part": "outcome", "branch": want, "empty": True,
                        "actions": [], "detail": f"no {want} outcome is set"}
            # A stand-in verdict so the resolver is told the branch it is on, exactly
            # as it would be in a real firing.
            verdict = Verdict(value=(want == "when_true"),
                              explanation="(test) assuming the rule answered "
                                          f"{want == 'when_true'}", at=facts.at, by="test")
            resolution = await self.outcomes.resolve(auto, spec, want, verdict, facts)
            results = self.outcomes.dry(resolution.actions, facts)
            return {"part": "outcome", "branch": want,
                    "resolution": resolution.model_dump(mode="json"),
                    "results": [r.model_dump(mode="json") for r in results]}
        raise ValueError(f"unknown part: {part!r}")


# ── small shared helpers ─────────────────────────────────────────────────────
def _yn(value: Optional[bool]) -> str:
    return "true" if value else "false"


def _refused(ev: Evaluation, stale: list[dict]) -> Evaluation:
    ev.status = "refused"
    ev.detail = ("refusing to judge on data that is not live — "
                 + "; ".join(f"{s['source']}: {s['why']}" for s in stale))
    return ev


def _summarise(results: list[ActionResult], reason: str) -> str:
    if not results:
        return reason or "nothing to do"
    counts: dict[str, int] = {}
    for r in results:
        counts[r.status] = counts.get(r.status, 0) + 1
    bits = ", ".join(f"{n} {status}" for status, n in sorted(counts.items()))
    moved = [r.detail for r in results if r.status in ("applied", "would")]
    line = bits + (" — " + "; ".join(moved[:6]) if moved else "")
    return (reason + " | " + line) if reason else line
