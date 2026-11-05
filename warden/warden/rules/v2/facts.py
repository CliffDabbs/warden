"""FactSnapshot — the state of the house at one instant, built once per evaluation.

All three decisions (guard, rule, outcome) read the SAME snapshot, so they cannot
disagree about what time it is or whether a switch is on. That alone fixes a class of
bug the single-call design could not even express.

Each part is then handed only the slice it needs:

    planner  -> clock, calendar, the signals it may watch          (small)
    judge    -> signals + each source's state of play              (the big one)
    resolver -> switches, devices, holds + the action catalogue    (small)

Today's `build_world` sends all of it to answer all of it, every time. Slicing is most
of the token saving in this rework, before any caching.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime
from typing import Any, Optional
from zoneinfo import ZoneInfo

from ...models import utcnow

log = logging.getLogger("warden.rules.facts")


def _walk(obj: Any, parts: list[str]) -> tuple[bool, Any]:
    """Follow a dotted path into nested dicts/lists. Returns (found, value)."""
    cur = obj
    for p in parts:
        if isinstance(cur, dict):
            if p not in cur:
                return False, None
            cur = cur[p]
        elif isinstance(cur, list) and p.isdigit() and int(p) < len(cur):
            cur = cur[int(p)]
        else:
            return False, None
    return True, cur


def canonical_fact(path: str) -> str:
    """One spelling per fact. The judge's payload (`for_judge`) files the clock under
    `now` and each source under `sources`, so a model naming what it relied on writes
    `now.time` or `sources.atom.week_to_date`; everything here speaks `clock.time` and
    `atom.week_to_date`. Unrecognised, `sources.atom.…` looked like no source at all —
    no wait for the on-the-hour Atom poll, no stale check, and a verdict judged on the
    previous hour's islands (2026-10-22, 19:00)."""
    path = (path or "").strip()
    head, _, rest = path.partition(".")
    if head == "now" and rest:
        return f"clock.{rest}"
    if head == "sources" and rest:
        return rest
    return path


class FactSnapshot:
    def __init__(self, ctx, at: datetime, signals: list[dict], sources: dict[str, Any],
                 switches: list[dict], devices: list[dict], holds: list[dict],
                 clock: dict, calendar: dict, protection: Optional[bool],
                 raw_snapshot: Any) -> None:
        self.ctx = ctx
        self.at = at
        self.signals = signals
        self.sources = sources
        self.switches = switches
        self.devices = devices
        self.holds = holds
        self.clock = clock
        self.calendar = calendar
        self.protection = protection
        self.snapshot = raw_snapshot                    # the StateSnapshot itself
        self._by_key = {s["key"]: s for s in signals}

    # ── building ─────────────────────────────────────────────────────────────
    @classmethod
    async def build(cls, ctx) -> "FactSnapshot":
        try:
            tz = ZoneInfo(ctx.settings.tz)
        except Exception:
            tz = ZoneInfo("UTC")
        now_local = datetime.now(tz)

        describes = {d.key: d.describe for d in ctx.config.signals}
        signals = [
            {"key": s.key, "value": s.value,
             "type": s.type.value if hasattr(s.type, "value") else s.type,
             "source": s.source, "subject": s.subject, "at": str(s.at),
             "describe": describes.get(s.key, ""), "meta": s.meta}
            for s in ctx.bus.all()
        ]

        sources: dict[str, Any] = {}
        for s in ctx.config.sources:
            raw = ctx.db.get_kv(f"state:{s.key}")
            if not raw:
                continue
            try:
                sources[s.key] = json.loads(raw)
            except Exception:
                log.warning("source %s has unreadable stored state", s.key)

        # The school calendar is a lookup, never an inference — a weekday in term time
        # can still be an INSET day. Whichever source publishes a `school` block owns it.
        calendar: dict = {}
        for key, state in sources.items():
            block = (state or {}).get("school")
            if isinstance(block, dict):
                calendar = {"from_source": key, **block}
                break

        snap = await ctx.adguard.snapshot()
        switches = [
            {"group": g.name, "service": t.id, "state": t.state.value,
             "mixed": t.mixed, "blocked_on": list(t.blocked_on)}
            for g in snap.groups for t in g.services
        ]
        try:
            devices = [
                {"name": d.name, "group": d.group, "tags": list(d.tags),
                 "blocked_services": list(d.blocked_services),
                 "managed_blocked": list(d.managed_blocked),
                 "managed_total": d.managed_total}
                for d in await ctx.adguard.list_devices({})
            ]
        except Exception:               # a device read must never break an evaluation
            log.exception("could not list devices for the fact snapshot")
            devices = []

        holds = [
            ({"host_service": svc} if g == "_host" else {"group": g, "service": svc})
            | {"state": row["state"], "set_by": row.get("actor", "user"),
               "since": row.get("created_at", "")}
            for (g, svc), row in ctx.db.active_pins(utcnow().isoformat()).items()
        ]

        clock = {
            "now": now_local.strftime("%Y-%m-%d %H:%M"),
            "date": now_local.strftime("%Y-%m-%d"),
            "time": now_local.strftime("%H:%M"),
            "weekday": now_local.strftime("%A"),
            "weekday_index_mon0": now_local.weekday(),
            "timezone": str(tz),
        }
        return cls(ctx, utcnow(), signals, sources, switches, devices, holds,
                   clock, calendar, snap.adguard.protection_enabled, snap)

    # ── lookups ──────────────────────────────────────────────────────────────
    def fact_value(self, path: str) -> tuple[bool, Any]:
        """Resolve a fact reference. Signal keys first, then paths into source state.

        A judge naming `atom.luke.week_to_date` means a path into the Atom source's
        state of play; naming `atom.luke.daily_complete` means the signal. Both are
        legitimate, so both resolve, and the subject segment is optional because a
        source's state is not always nested under one.
        """
        path = canonical_fact(path)
        if not path:
            return False, None
        if path in self._by_key:
            return True, self._by_key[path]["value"]
        parts = path.split(".")
        head, rest = parts[0], parts[1:]
        if head == "clock":
            return _walk(self.clock, rest)
        if head == "switches" and len(rest) == 2:
            for sw in self.switches:
                if sw["group"] == rest[0] and sw["service"] == rest[1]:
                    return True, sw["state"]
            return False, None
        if head in self.sources:
            state = self.sources[head]
            found, value = _walk(state, rest)
            if found:
                return True, value
            # tolerate the subject segment: atom.luke.week_to_date -> week_to_date
            if rest and self.ctx.config.subject(rest[0]) is not None:
                return _walk(state, rest[1:])
        return False, None

    def source_of(self, path: str) -> Optional[str]:
        """Which configured source a fact comes from, if any.

        A signal's own `source` counts only when it IS a configured source. Luke's
        numbers and page are published as `source="practice"` / `"handwriting"`, which
        are services, not scrapes: they have no state hash, so treating them as sources
        stamped every verdict that read them with a unique "none@<time>" — never
        reusable, so seed-3 was re-judged at every look (~26k tokens) with nothing
        moved. They are fingerprinted by their value instead, like any other fact.
        """
        path = canonical_fact(path)
        sig = self._by_key.get(path)
        if sig and sig.get("source") and self.ctx.config.source(sig["source"]) is not None:
            return sig["source"]
        head = path.split(".")[0]
        return head if self.ctx.config.source(head) is not None else None

    # ── freshness ────────────────────────────────────────────────────────────
    def stale_among(self, facts_used: list[str]) -> list[dict]:
        """Sources behind these facts whose stored data is not live.

        Per-automation, unlike v1's global gate: a Weduc outage should not stop a rule
        that only reads Atom. An automation that reads nothing external is never
        refused. The precedent for refusing at all is real — an expired Atom session
        served fixtures against a 403, the run logged as a success, and the kids stayed
        blocked after Luke had finished his work.
        """
        bad: list[dict] = []
        seen: set[str] = set()
        for fact in facts_used:
            key = self.source_of(fact)
            if not key or key in seen:
                continue
            seen.add(key)
            cfg = self.ctx.config.source(key)
            if cfg is None or not cfg.enabled:
                continue
            state = self.sources.get(key)
            if state is None:
                bad.append({"source": key, "fact": fact, "why": "no data collected yet"})
                continue
            dq = (state or {}).get("data_quality") or {}
            if dq.get("live") is not True:
                bad.append({"source": key, "fact": fact,
                            "why": dq.get("note") or "not live data",
                            "collected_at": dq.get("collected_at", "")})
        return bad

    # ── the verdict cache key ────────────────────────────────────────────────
    def fingerprint(self, facts_used: list[str], time_sensitive: bool = False) -> dict[str, str]:
        """A stamp of everything a verdict depended on.

        A source contributes the hash that already drives change detection
        (`state_history`, clock fields stripped) — so an identical poll leaves the
        fingerprint alone and the verdict stands, which is exactly the "don't pay to be
        told the same thing again" case. The local DATE is always included, so a verdict
        about "by the end of today" cannot survive midnight. The hour is included only
        when the rule actually reads the time.

        A fact we cannot track gets a value that is unique to this snapshot, so it can
        never compare equal and the verdict is always re-judged. Unknown means re-ask.
        """
        fp: dict[str, str] = {"__date": self.clock["date"]}
        if time_sensitive:
            fp["__hour"] = self.clock["time"][:2]
        for fact in sorted(set(facts_used)):
            key = self.source_of(fact)
            if key:
                h = self.ctx.db.latest_state_hash(key)
                fp[f"src:{key}"] = h or f"none@{self.at.isoformat()}"
                continue
            found, value = self.fact_value(fact)
            fp[f"fact:{fact}"] = (json.dumps(value, sort_keys=True, default=str)
                                  if found else f"unknown@{self.at.isoformat()}")
        return fp

    # ── slices ───────────────────────────────────────────────────────────────
    def for_planner(self) -> dict:
        """Clock, calendar and the signal MENU — never the source payloads.

        A planner deciding "4pm on a school day, then hourly" needs to know what day it
        is and which facts exist to watch. It does not need Luke's island list, and
        sending it was most of what made the old single call expensive.
        """
        return {
            "now": self.clock,
            "school_calendar": self.calendar or "no school calendar available",
            "available_facts": [
                {"key": s["key"], "describe": s["describe"], "type": s["type"],
                 "last_changed": s["at"]}
                for s in sorted(self.signals, key=lambda s: s["key"])
            ],
        }

    def for_judge(self) -> dict:
        """Signals and the sources' state of play — the facts, and nothing about
        switches, actions or scheduling."""
        return {
            "now": self.clock,
            "school_calendar": self.calendar or None,
            "signals": [
                {k: v for k, v in s.items() if k != "meta"}
                for s in sorted(self.signals, key=lambda s: s["key"])
            ],
            "sources": self.sources,
        }

    def for_resolver(self) -> dict:
        """Switches, devices and holds — what the house looks like right now."""
        return {
            "now": self.clock,
            "switches": self.switches,
            "devices": [d for d in self.devices if d.get("group")],
            "protection_enabled": self.protection,
            "parent_holds": self.holds or [],
        }

    # ── helpers the outcome layer uses for idempotence ───────────────────────
    def switch_state(self, group: str, service: str) -> Optional[dict]:
        for sw in self.switches:
            if sw["group"] == group and sw["service"] == service:
                return sw
        return None

    def device(self, name: str) -> Optional[dict]:
        return next((d for d in self.devices if d["name"] == name), None)
