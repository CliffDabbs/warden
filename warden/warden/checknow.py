"""Luke's "check now" — look at his work now, not at the rule's next look.

The button on his Numbers tab. He finishes his last Atom island at 09:52, and without
it nothing happens until 10:00: the hourly Atom poll is what brings the island in, and
the rule's next look is what acts on it. Pressing it does, in order:

  1. re-collect the sources named in `practice.check_refresh` (Atom) — joining a
     collection already in flight rather than starting a second one;
  2. look in the scanner folder, so a page scanned a moment ago is read;
  3. wake each rule waiting on his work (`RuleEngine.waiting_on`) as `asked:<subject>`.

With no rule waiting on him, none of it happens: he is told when Warden looks next.
It changes nothing itself. The rules decide exactly as they would at their next look,
and only the rules already watching his facts are woken — so it can bring a look
forward but never add one outside a rule's own hours (seed-3 stops watching at 7pm,
so after the 8pm switch-off there is nothing for it to wake). An `asked:` firing acts
only when the answer moves, like a watched fact, so a press can't re-apply something
a parent has since undone.

He has no account, so the route is a public write (auth `_PUBLIC_WRITE`). One press
per `check_cooldown_seconds`; a press inside that, or while a check is running, gets
the same answer back rather than another scrape. And a press with nothing new to show
— the facts the rule's last verdict rested on unmoved, and that verdict already acted
on — is answered from that verdict without firing at all (`RuleEngine.settled`): no
model call. Only a press after he has actually done something pays for a judgement.
"""
from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timezone
from typing import Any, Optional

from .rules.v2.facts import FactSnapshot

log = logging.getLogger("warden.checknow")


class CheckNow:
    def __init__(self, ctx) -> None:
        self.ctx = ctx
        self._running: Optional[asyncio.Task] = None
        self._last: Optional[dict[str, Any]] = None
        self._last_at = 0.0                  # monotonic

    @property
    def cooldown(self) -> int:
        return max(0, int(self.ctx.config.practice.check_cooldown_seconds))

    def _engine(self):
        return getattr(self.ctx, "engine", None)

    def waiting(self, subject: str) -> list:
        engine = self._engine()
        return engine.waiting_on(subject) if engine is not None else []

    def status(self, subject: str) -> dict[str, Any]:
        """For his strip: can he press it, and if not, when Warden looks next."""
        rules = self.waiting(subject)
        left = max(0, int(self.cooldown - (time.monotonic() - self._last_at))) \
            if self._last is not None else 0
        return {
            "available": bool(rules),
            "rules": [a.name or a.id for a in rules],
            "running": self._running is not None and not self._running.done(),
            "cooldown_left": left,
            "next_look": None if rules else self._next_look(),
            "last": self._last,
        }

    def _next_look(self) -> Optional[str]:
        """The earliest planned look of any rule with a condition to judge, today or
        later — "Warden looks again at 4pm" when nothing is waiting on him yet."""
        now = datetime.now(timezone.utc)
        times = []
        for auto in self.ctx.db.list_automations():
            if not auto.enabled or auto.rule.mode == "always" or not auto.plan:
                continue
            nxt = auto.plan.next_at
            if nxt is None:
                continue
            if nxt.tzinfo is None:
                nxt = nxt.replace(tzinfo=timezone.utc)
            if nxt > now:
                times.append(nxt)
        return min(times).isoformat() if times else None

    async def run(self, subject: str) -> dict[str, Any]:
        """Press the button. → what each rule decided, or why nothing was asked."""
        if self._running is not None and not self._running.done():
            return {**await asyncio.shield(self._running), "joined": True}
        if self._last is not None and time.monotonic() - self._last_at < self.cooldown:
            left = int(self.cooldown - (time.monotonic() - self._last_at))
            return {**self._last, "cooldown_left": max(1, left), "repeat": True}
        self._running = asyncio.ensure_future(self._check(subject))
        try:
            return await asyncio.shield(self._running)
        finally:
            if self._running.done():
                self._running = None

    async def _check(self, subject: str) -> dict[str, Any]:
        # Which rules first: with none waiting on him, nothing would read a fresh
        # scrape, so there is no scrape — and no cooldown either, since it cost nothing.
        # (The list is kept even if the refresh below wakes one of them on its own: its
        # verdict is then cached, and the answer he gets is still the rule's.)
        rules = self.waiting(subject)
        out: dict[str, Any] = {"at": datetime.now(timezone.utc).isoformat(),
                               "refreshed": [], "rules": []}
        if not rules:
            out["next_look"] = self._next_look()
            return out
        out["refreshed"] = await self._refresh()
        engine = self._engine()
        try:
            facts = await FactSnapshot.build(self.ctx)
        except Exception:
            log.exception("check-now could not read the world; asking the rules anyway")
            facts = None
        for auto in rules:
            # re-read: the refresh may have woken it on its own and moved its verdict
            auto = self.ctx.db.get_automation(auto.id) or auto
            hit = engine.settled(auto, facts) if facts is not None else None
            if hit is not None:
                # nothing he has done since its last look moves the answer — say so
                # from that look, rather than paying to be told the same thing again
                out["rules"].append({
                    "id": auto.id, "name": auto.name or auto.id, "status": "unchanged",
                    "answer": hit.value, "applied": False, "settled": True,
                    "explanation": (hit.explanation or "")[:600],
                    "next_look": (auto.plan.next_at.isoformat()
                                  if auto.plan and auto.plan.next_at else None)})
                continue
            try:
                ev = await engine.fire(auto.id, f"asked:{subject}")
            except Exception as e:
                log.exception("check-now firing of %s failed", auto.id)
                out["rules"].append({"id": auto.id, "name": auto.name or auto.id,
                                     "status": "error", "answer": None, "applied": False,
                                     "explanation": f"{type(e).__name__}: {e}"})
                continue
            if ev is None:
                continue
            v = ev.verdict
            out["rules"].append({
                "id": auto.id, "name": auto.name or auto.id, "status": ev.status,
                "answer": v.value if v is not None else None,
                "applied": ev.applied,
                "explanation": (v.explanation if v is not None and v.explanation
                                else ev.detail)[:600],
                "next_look": (ev.plan.next_at.isoformat()
                              if ev.plan and ev.plan.next_at else None),
            })
        self._last, self._last_at = out, time.monotonic()
        await self.ctx.audit(f"practice:{subject}", "check_now",
                             ", ".join(r["name"] for r in out["rules"]) or "no rule waiting",
                             _summary(out))
        return out

    async def _refresh(self) -> list[str]:
        """Bring his sources up to date first. Failures are logged, never raised: a
        scrape that fails leaves the rule judging the data it already had, which is
        what its next look would have done too."""
        done: list[str] = []
        registry = getattr(self.ctx, "registry", None)
        wait = float(self.ctx.settings.collect_wait_sec)
        for key in self.ctx.config.practice.check_refresh:
            src = self.ctx.config.source(key)
            if registry is None or src is None or not src.enabled:
                continue
            try:
                await asyncio.wait_for(registry.collect_now(key), timeout=wait)
                done.append(key)
            except Exception:
                log.exception("check-now could not refresh %s", key)
        hw = getattr(self.ctx, "handwriting", None)
        if hw is not None:
            try:
                await hw.poll()
                done.append("handwriting")
            except Exception:
                log.exception("check-now could not look in the scanner folder")
        return done


def _summary(out: dict[str, Any]) -> str:
    if not out["rules"]:
        return "nothing was waiting on his work" + (f" (refreshed {', '.join(out['refreshed'])})"
                                                   if out["refreshed"] else "")
    bits = []
    for r in out["rules"]:
        ans = {True: "yes", False: "not yet", None: "undecided"}[r["answer"]]
        bits.append(f"{r['name']}: {ans} ({r['status']}{', applied' if r['applied'] else ''})")
    return "; ".join(bits)
