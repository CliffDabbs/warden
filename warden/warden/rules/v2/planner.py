"""The trigger decision: when should this automation look next, and what should wake it?

One question, one call, one schema:

    {"next_at_local": "2026-09-22 16:00",
     "watch": ["atom.luke.completed_week_to_date"],
     "why": "school day; first look at 16:00, then hourly to 19:00"}

`watch` is the part that replaces a whole subsystem. v1 had to GUESS which data a rule
cared about — that is what `wakeable_early`, `EARLY_WAKE_WINDOW` and the
`on_data_change` plumbing are: heuristics standing in for a list the rule never gave.
Here the trigger says outright which facts matter, the engine subscribes to exactly
those, and nothing else wakes it.

A picked trigger needs no call at all: a cron time is arithmetic.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Optional
from zoneinfo import ZoneInfo

from croniter import croniter

from ...models import utcnow
from .facts import FactSnapshot
from .spec import (
    AtTrigger, Automation, CronTrigger, EveryTrigger, ManualTrigger, OnFactTrigger,
    Plan,
)

log = logging.getLogger("warden.rules.planner")

# Guard rails on whatever comes back. Too soon spins the engine and the bill; too far
# strands the automation. Same bounds v1 used, and the prompt states them too, so the
# clamp is a backstop rather than the normal path.
MIN_AHEAD = timedelta(minutes=5)
MAX_AHEAD = timedelta(days=7)

_SYSTEM = (
    "You are Warden's TRIGGER PLANNER for a home parental-control system.\n"
    "You are given ONE trigger written in plain English, the current local time, the "
    "school calendar, and the list of facts that exist to watch.\n"
    "\n"
    "Decide exactly two things:\n"
    "  1. next_at_local — the soonest future moment this automation should look.\n"
    "  2. watch — which facts, if they change before then, should make it look sooner.\n"
    "\n"
    "You are NOT deciding whether anything is true, and NOT deciding what to do. Other "
    "parts of the system do those, and they will be given the same moment you choose.\n"
    "\n"
    "Rules:\n"
    "- next_at_local is LOCAL wall clock, \"YYYY-MM-DD HH:MM\", no timezone offset and "
    "no conversion. Write it as a person in this household would say it.\n"
    "- Work forward from the current time, ONE step. Inside a recurring window "
    "(\"hourly until 7pm\") at 09:25, the answer is TODAY 10:00 — not the end of the "
    "window, and not tomorrow. Before a window starts, it is the window's start. Take "
    "whichever candidate moment is EARLIEST.\n"
    "- Never sooner than 5 minutes from now, never more than 7 days out.\n"
    "- NEVER infer whether a date is a school day. Look it up in school_calendar "
    "(upcoming_days has is_school_day per date). A weekday in term time can still be an "
    "INSET day, and term periods run past the last school day.\n"
    "- watch may contain ONLY keys from available_facts. Choose the facts the trigger's "
    "own wording is waiting on. If the trigger names no data condition, return [].\n"
    "- If the trigger is purely a fact condition with no time in it at all, you may "
    "return null for next_at_local and rely on watch.\n"
    "- latest_verdict is what the rule last answered (true / false / null = undecided) "
    "and when, local time. Use it ONLY if the trigger's own wording depends on it — "
    "e.g. \"stop early once he is on track\" with a true verdict from today means the "
    "next look is the next day's start, not the next hour. Otherwise ignore it.\n"
    "\n"
    'Reply with ONLY this JSON object: {"next_at_local": "<YYYY-MM-DD HH:MM or null>", '
    '"watch": ["<fact key>", ...], "why": "<one short sentence naming the time you '
    'worked from>"}'
)


class Planner:
    def __init__(self, ctx) -> None:
        self.ctx = ctx

    def _tz(self) -> ZoneInfo:
        try:
            return ZoneInfo(self.ctx.settings.tz)
        except Exception:
            return ZoneInfo("UTC")

    async def plan(self, auto: Automation, facts: FactSnapshot) -> Plan:
        if auto.trigger.mode == "picked":
            return self.plan_picked(auto)
        return await self.plan_text(auto, facts)

    # ── picked: arithmetic, no model ─────────────────────────────────────────
    def plan_picked(self, auto: Automation) -> Plan:
        tz = self._tz()
        now = datetime.now(tz)
        times: list[datetime] = []
        watch: list[str] = []
        describes: list[str] = []
        for t in auto.trigger.picked:
            if isinstance(t, AtTrigger):
                nxt = self._next_cron(self._at_cron(t), now, tz)
                if nxt:
                    times.append(nxt)
                describes.append(f"at {t.at}" + (f" on {_days(t.days)}" if t.days else ""))
            elif isinstance(t, CronTrigger):
                nxt = self._next_cron(t.cron, now, tz)
                if nxt:
                    times.append(nxt)
                describes.append(f"cron {t.cron}")
            elif isinstance(t, EveryTrigger):
                nxt = self._next_every(t, now)
                if nxt:
                    times.append(nxt)
                describes.append(f"every {t.minutes}m"
                                 + (f" {t.after}-{t.before}" if t.after or t.before else ""))
            elif isinstance(t, OnFactTrigger):
                watch.append(t.fact)
                describes.append(f"when {t.fact} changes")
            elif isinstance(t, ManualTrigger):
                describes.append("manually")
        nxt = min(times).astimezone(timezone.utc) if times else None
        return Plan(next_at=nxt, watch=list(dict.fromkeys(watch)),
                    why="; ".join(describes) or "no trigger", by="picked")

    @staticmethod
    def _at_cron(t: AtTrigger) -> str:
        hh, mm = (t.at.split(":") + ["0"])[:2]
        # config days are 0=Mon..6=Sun; cron's are 0=Sun..6=Sat
        dow = ",".join(str((d + 1) % 7) for d in sorted(t.days)) if t.days else "*"
        return f"{int(mm)} {int(hh)} * * {dow}"

    def _next_cron(self, expr: str, now: datetime, tz) -> Optional[datetime]:
        try:
            return croniter(expr, now).get_next(datetime)
        except Exception:
            log.warning("bad cron in a picked trigger: %r", expr)
            return None

    @staticmethod
    def _next_every(t: EveryTrigger, now: datetime) -> Optional[datetime]:
        """Step through the window from its start; first instant after `now` wins.

        Deliberately a scan rather than modular arithmetic: windows that restrict days,
        and windows that wrap, make the closed form easy to get subtly wrong, and eight
        days of minute-steps is nothing.
        """
        step = max(1, int(t.minutes))
        start_h, start_m = _parse_hhmm(t.after) or (0, 0)
        end_h, end_m = _parse_hhmm(t.before) or (23, 59)
        for day in range(0, 8):
            d = (now + timedelta(days=day)).replace(hour=start_h, minute=start_m,
                                                    second=0, microsecond=0)
            if t.days is not None and d.weekday() not in t.days:
                continue
            end = d.replace(hour=end_h, minute=end_m)
            cur = d
            while cur <= end:
                if cur > now:
                    return cur
                cur += timedelta(minutes=step)
        return None

    # ── text: one small call ─────────────────────────────────────────────────
    async def plan_text(self, auto: Automation, facts: FactSnapshot) -> Plan:
        if not (self.ctx.compiler and self.ctx.compiler.has_llm()):
            return Plan(next_at=None, watch=[], by="planner",
                        why="", note="no LLM backend — this written trigger cannot be "
                                     "planned; it will be re-planned when one is available")
        payload = {"trigger": auto.trigger.text, **facts.for_planner()}
        # What the rule last answered, so wording like "stop early once he is on
        # track" can be honoured. The engine writes the verdict before it re-plans.
        v = auto.verdict
        payload["latest_verdict"] = None if v is None else {
            "value": v.value,
            "at_local": v.at.astimezone(self._tz()).strftime("%Y-%m-%d %H:%M"),
        }
        user = json.dumps(payload, indent=2, default=str)
        try:
            data = await self.ctx.compiler.complete_json(
                _SYSTEM, user, model=(self.ctx.settings.plan_model or None),
                purpose=f"trigger:{auto.id}")
        except Exception as e:
            # A planner failure must not strand the automation: look again in an hour.
            log.warning("trigger planning failed for %s: %s", auto.id, e)
            return Plan(next_at=utcnow() + timedelta(hours=1),
                        watch=list((auto.plan.watch if auto.plan else []) or []),
                        why=(auto.plan.why if auto.plan else ""), by="planner",
                        note=f"planner failed ({type(e).__name__}: {e}); "
                             f"keeping the last watch list and looking again in an hour")
        return self._validate(data, facts)

    def _validate(self, data: dict, facts: FactSnapshot) -> Plan:
        known = {s["key"] for s in facts.signals} | {d.key for d in self.ctx.config.signals}
        watch = [w for w in (data.get("watch") or []) if isinstance(w, str) and w in known]
        dropped = [w for w in (data.get("watch") or [])
                   if isinstance(w, str) and w not in known]
        why = str(data.get("why") or "").strip()
        notes: list[str] = []
        if dropped:
            notes.append("ignored unknown fact(s) to watch: " + ", ".join(dropped[:5]))

        raw = data.get("next_at_local") or data.get("next_at")
        nxt, clamp = self._parse_when(raw)
        if clamp:
            notes.append(clamp)
        if nxt is None and not watch:
            # Nothing would ever wake it. An hour is the safe default.
            nxt = utcnow() + timedelta(hours=1)
            notes.append("no time and nothing to watch; defaulted to an hour")
        return Plan(next_at=nxt, watch=watch, why=why, note=" · ".join(notes),
                    by="planner")

    def _parse_when(self, raw) -> tuple[Optional[datetime], str]:
        """Parse a bare local wall-clock time and clamp it.

        Bare and local by design. v1 asked for an offset, and the model wrote the right
        hour with the wrong offset — during BST every wake-up landed an hour late, and
        inconsistently, because it converted correctly on some runs. Taking the wall
        clock and attaching the household zone here makes it deterministic.
        """
        if raw in (None, "", "null"):
            return None, ""
        now = utcnow()
        tz = self._tz()
        txt = str(raw).strip().replace("Z", "+00:00")
        parsed: Optional[datetime] = None
        try:
            parsed = datetime.fromisoformat(txt)
        except ValueError:
            for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M"):
                try:
                    parsed = datetime.strptime(txt, fmt)
                    break
                except ValueError:
                    continue
        if parsed is None:
            return now + timedelta(hours=1), f"could not read next_at {raw!r}; used an hour"
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=tz)
        parsed = parsed.astimezone(timezone.utc)
        if parsed < now + MIN_AHEAD:
            return now + MIN_AHEAD, "clamped: asked to wake sooner than 5 minutes"
        if parsed > now + MAX_AHEAD:
            return now + MAX_AHEAD, "clamped: asked to wake more than 7 days out"
        return parsed, ""


def _parse_hhmm(s: Optional[str]) -> Optional[tuple[int, int]]:
    if not s:
        return None
    try:
        hh, mm = str(s).split(":")
        return int(hh), int(mm)
    except ValueError:
        return None


_DAY_NAMES = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def _days(days: Optional[list[int]]) -> str:
    return ",".join(_DAY_NAMES[d] for d in sorted(days) if 0 <= d <= 6) if days else "every day"
