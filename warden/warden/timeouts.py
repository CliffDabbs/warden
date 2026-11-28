"""Timeouts — one service taken away from one child for a run of days, the work still expected.

Asked for on 2026-11-16: Luke, warned, was given five days without YouTube. The house
rule that screens follow his daily work carries on underneath — and a timeout that
simply sat there would have taken the point of the work away along with the YouTube.
So a timeout has one more clause: every evening it asks whether the day's work was
done, and a day it wasn't costs a day more.

What a timeout IS:

  * The service's switch, in every group that has it, held shut — through anything
    that would open it: a rule's outcome (seed-3 switching everything back on, the
    9:15pm streaming rule), a hand-set switch, a quick action, a device unblock,
    Reset. That hold lives in the write layer (`AdGuardService.banned`), so there is
    exactly one place it can fail; the callers say in their notes what was kept shut.
    The one door left: a parent may open it on ONE device for a while — a device
    unblock made `despite` the timeout (overrides.py), "YouTube on the TV while Luke's
    out" — and the write layer spares just that device (`AdGuardService.spared`)
    until the unblock ends as every unblock ends (its 2 hours, the 8pm reset, Reset,
    a re-block); the hold is back the moment it does. The child's view never shows it.
  * `until`, a local date: the day the service is his again. It lifts at midnight,
    when everything is off anyway, so nothing needs switching on — the next rule that
    opens the switch simply isn't refused any more. A parent ending it early puts the
    switch back to the rules' last word (reset.py), the same as Reset would.
  * The evening check (`timeouts.extend_at`, 20:00 — the switch-off): was the day's
    work done? That is the WORK RULE's own verdict today — seed-3, the very judgement
    that switches his screens on — not a second definition kept here. Any true verdict
    today means done; none by the check moves `until` out by `extend_days`. Once per
    local day, and a timeout started after the check that day waits for tomorrow's.
  * Days off, earned (`credit`, 2026-11-16 — "days off for extra credits"): something
    extra he does well takes a day off `until`, with its own line in the history. What
    earns one is decided elsewhere — handwriting.py's extra page, an A4 side copied out
    at 95% — and this only moves the date. Down to today or before and it ends now.

Nothing here decides what the work is. If the household changes the four pieces, the
rule changes and this follows.
"""
from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Optional
from zoneinfo import ZoneInfo

from .models import ServiceState, Timeout, utcnow

log = logging.getLogger("warden.timeouts")

TICK_SECONDS = 60
MAX_DAYS = 365


class Timeouts:
    def __init__(self, ctx) -> None:
        self.ctx = ctx
        self._task: Optional[asyncio.Task] = None
        self._lock = asyncio.Lock()

    # ── lifecycle ────────────────────────────────────────────────────────────
    async def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._loop())
            log.info("timeouts keeper started (tick every %ds)", TICK_SECONDS)

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    async def _loop(self) -> None:
        while True:
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception as e:                # a bad tick must not kill the loop
                log.warning("timeouts tick failed: %s", e)
            await asyncio.sleep(TICK_SECONDS)

    # ── clocks ───────────────────────────────────────────────────────────────
    def _tz(self):
        try:
            return ZoneInfo(self.ctx.settings.tz)
        except Exception:
            return timezone.utc

    def now(self) -> datetime:
        """Local, aware. Tests replace this."""
        return datetime.now(self._tz())

    def today(self) -> date:
        return self.now().date()

    def _extend_at(self) -> time:
        try:
            hh, mm = str(self.ctx.config.timeouts.extend_at).split(":")
            return time(int(hh), int(mm))
        except Exception:
            return time(20, 0)

    # ── reads ────────────────────────────────────────────────────────────────
    def standing(self, today: Optional[date] = None) -> list[Timeout]:
        """Every timeout in force today: not ended, and `until` not yet reached."""
        today = today or self.today()
        return [t for t in self.ctx.db.live_timeouts()
                if _day(t.until) is not None and _day(t.until) > today]

    def banned(self) -> dict[str, set[str]]:
        """{group: {service}} that no write may open — what AdGuardService consults."""
        out: dict[str, set[str]] = {}
        for t in self.standing():
            for g in t.groups:
                out.setdefault(g, set()).add(t.service)
        return out

    def holding(self, group: str, service: str) -> Optional[Timeout]:
        return next((t for t in self.standing()
                     if group in t.groups and t.service == service), None)

    def kept_note(self, kept: dict[str, set[str]]) -> str:
        """For an audit line or a rule's result: what a write left shut, and whose
        timeout did it — "youtube kept blocked — Luke's timeout until Sat 21 Nov"."""
        bits = []
        seen: set[tuple[str, str]] = set()
        for group, svcs in kept.items():
            for svc in sorted(svcs):
                t = self.holding(group, svc)
                if t is None or (t.subject, svc) in seen:
                    continue
                seen.add((t.subject, svc))
                bits.append(f"{svc} kept blocked — {self._name(t.subject)}'s timeout "
                            f"until {_short(t.until)}")
        return "; ".join(bits)

    def refusal(self, group: str, service: str) -> str:
        """Why a hand can't open this switch — for a 409 or a 400."""
        t = self.holding(group, service)
        if t is None:
            return ""
        return (f"{self._service_name(service)} is in a timeout for {self._name(t.subject)} "
                f"until {_long(t.until)} — end the timeout first")

    def work_done(self, day: Optional[date] = None) -> Optional[bool]:
        """Did the work rule judge the day's work done? True on any true verdict that
        local day; False on none; None when there is no such rule to ask."""
        day = day or self.today()
        rule = self.ctx.config.timeouts.work_rule
        if not rule or self.ctx.db.get_automation(rule) is None:
            return None
        tz = self._tz()
        start = datetime.combine(day, time(0, 0), tz)
        end = start + timedelta(days=1)
        for ev in self.ctx.db.automation_results_since(start.astimezone(timezone.utc).isoformat()):
            if ev.automation_id != rule or ev.verdict is None:
                continue
            at = ev.at if ev.at.tzinfo else ev.at.replace(tzinfo=timezone.utc)
            if at >= end:
                continue
            if ev.verdict.value is True:
                return True
        return False

    def view(self, subject: Optional[str] = None, parent: bool = False) -> list[dict[str, Any]]:
        """The timeouts in force, for a screen. The child's view (`parent` off) leaves
        out the reason and the history — his strip says what and until when; why is
        a conversation, not a banner."""
        today = self.today()
        done = self.work_done(today)
        out = []
        for t in self.standing(today):
            if subject and t.subject != subject:
                continue
            until = _day(t.until) or today
            # days the evenings added, and (net) days taken off for things earned
            extended = sum(int(h.get("change") or 0) for h in t.history
                           if h.get("by") == "warden" and int(h.get("change") or 0) > 0
                           and not h.get("credit"))
            credited = sum(-int(h.get("change") or 0) for h in t.history if h.get("credit"))
            v: dict[str, Any] = {
                "id": t.id, "subject": t.subject, "subject_name": self._name(t.subject),
                "service": t.service, "service_name": self._service_name(t.service),
                "groups": list(t.groups), "started_at": t.started_at, "days": t.days,
                "until": t.until, "days_left": (until - today).days,
                "extended": extended, "credited": credited, "today_done": done,
                "checked_today": t.checked_day == today.isoformat(),
                "extend_at": self.ctx.config.timeouts.extend_at,
                "extend_days": self.ctx.config.timeouts.extend_days,
            }
            if parent:
                v.update(reason=t.reason, actor=t.actor, history=list(t.history),
                         open_on=self.open_on(t))
            out.append(v)
        return out

    def open_on(self, t: Timeout) -> list[dict[str, Any]]:
        """Where a parent has opened this timeout's switch by hand, for now: the
        standing device unblocks made despite it. A parent's view only."""
        now = utcnow().isoformat()
        return [{"client": u.client, "until": u.until, "expires_at": u.expires_at,
                 "actor": u.actor, "since": u.created_at}
                for u in self.ctx.db.list_unblocks()
                if u.despite == t.id and u.expires_at > now]

    def recent(self, days: int = 14) -> list[dict[str, Any]]:
        """For a parent: ended ones too, as a record."""
        since = (utcnow() - timedelta(days=days)).isoformat()
        return [{**t.model_dump(), "subject_name": self._name(t.subject),
                 "service_name": self._service_name(t.service)}
                for t in self.ctx.db.recent_timeouts(since) if t.ended_at]

    # ── a parent's hand ──────────────────────────────────────────────────────
    async def start_timeout(self, subject: str, service: str, days: int, reason: str,
                            who: str) -> Timeout:
        """Take `service` away from `subject` for `days` days, from today."""
        if self.ctx.config.subject(subject) is None:
            raise ValueError(f"unknown person: {subject!r}")
        svc = self.ctx.config.service(service)
        if svc is None:
            raise ValueError(f"unknown service: {service!r}")
        days = int(days)
        if not 1 <= days <= MAX_DAYS:
            raise ValueError(f"days must be between 1 and {MAX_DAYS}")
        groups = [g for g in svc.groups if self.ctx.config.group(g) is not None]
        if not groups:
            raise ValueError(f"{svc.name} has no group switch to hold")
        async with self._lock:
            if any(t.subject == subject and t.service == service for t in self.standing()):
                raise ValueError(f"{self._name(subject)} already has a timeout from "
                                 f"{svc.name} — change that one instead")
            now = self.now()
            today = now.date()
            until = today + timedelta(days=days)
            t = Timeout(
                id=uuid.uuid4().hex[:8], subject=subject, service=service, groups=groups,
                started_at=utcnow().isoformat(), until=until.isoformat(), days=days,
                reason=(reason or "").strip()[:300], actor=who,
                history=[{"at": utcnow().isoformat(), "by": who, "change": days,
                          "until": until.isoformat(),
                          "why": f"started: {days} day{'s' if days != 1 else ''}"
                                 + (f" — {reason.strip()[:300]}" if reason.strip() else "")}],
                # started after this evening's check: today is not judged, tomorrow is
                checked_day=today.isoformat() if now.time() >= self._extend_at() else None,
            )
            self.ctx.db.save_timeout(t)
            # Recorded BEFORE the writes, so a rule firing in between is already refused.
            await self._enforce(t)
        await self.ctx.audit(
            who, "timeout.start", f"{subject}/{service}",
            f"{svc.name} off for {self._name(subject)} for {days} day{'s' if days != 1 else ''}"
            f" — back {_long(t.until)}. A day without the work adds "
            f"{self.ctx.config.timeouts.extend_days} day"
            f"{'s' if self.ctx.config.timeouts.extend_days != 1 else ''}."
            + (f" Reason: {t.reason}" if t.reason else ""))
        await self.ctx.after_change("timeout")
        return t

    async def change(self, tid: str, days: int, who: str, why: str = "") -> Timeout:
        """Move `until` by `days` (either way). Back to today or before = it ends now."""
        t = self.ctx.db.get_timeout(tid)
        if t is None or t.ended_at:
            raise KeyError(tid)
        days = int(days)
        if days == 0 or abs(days) > MAX_DAYS:
            raise ValueError("days must be a whole number of days, up or down")
        until = (_day(t.until) or self.today()) + timedelta(days=days)
        if until <= self.today():
            return await self.end_timeout(tid, who, why or "taken down to today")
        async with self._lock:
            t.until = until.isoformat()
            t.history.append({"at": utcnow().isoformat(), "by": who, "change": days,
                              "until": t.until, "why": (why or "").strip()[:300]
                              or ("extended by hand" if days > 0 else "shortened by hand")})
            self.ctx.db.save_timeout(t)
        await self.ctx.audit(
            who, "timeout.change", f"{t.subject}/{t.service}",
            f"{'+' if days > 0 else ''}{days} day{'s' if abs(days) != 1 else ''}"
            f" — {self._service_name(t.service)} back {_long(t.until)}"
            + (f" · {why.strip()}" if why.strip() else ""))
        await self.ctx.after_change("timeout")
        return t

    async def credit(self, tid: str, days: int, why: str, what: str = "") -> Timeout:
        """A day (or `days`) off, EARNED — the extra page, say. Warden's own change,
        in the history like the evening's; `why` is the one line that says what earned
        it. Negative `days` gives one back (a parent threw the page out after all).
        Down to today or before and the timeout ends now, the switch back to the
        rules' last word."""
        t = self.ctx.db.get_timeout(tid)
        if t is None or t.ended_at:
            raise KeyError(tid)
        days = int(days)
        if days == 0 or abs(days) > MAX_DAYS:
            raise ValueError("days must be a whole number of days")
        until = (_day(t.until) or self.today()) + timedelta(days=-days)
        why = (why or "").strip()[:300] or ("a day off, earned" if days > 0 else "a day given back")
        if until <= self.today():
            return await self.end_timeout(tid, "warden", why)
        async with self._lock:
            t.until = until.isoformat()
            t.history.append({"at": utcnow().isoformat(), "by": "warden", "change": -days,
                              "until": t.until, "why": why, "credit": True})
            self.ctx.db.save_timeout(t)
        name, svc = self._name(t.subject), self._service_name(t.service)
        n = abs(days)
        await self.ctx.audit(
            "system", "timeout.credit" if days > 0 else "timeout.change",
            f"{t.subject}/{t.service}",
            (f"{n} day{'s' if n != 1 else ''} off — {why}" if days > 0 else
             f"+{n} day{'s' if n != 1 else ''} — {why}")
            + f"; {svc} back {_long(t.until)} for {name}",
            ref=what or "")
        await self.ctx.after_change("timeout")
        return t

    async def end_timeout(self, tid: str, who: str, why: str = "") -> Timeout:
        """End it now; the switches go back to the rules' last word."""
        t = self.ctx.db.get_timeout(tid)
        if t is None or t.ended_at:
            raise KeyError(tid)
        async with self._lock:
            t.ended_at = utcnow().isoformat()
            t.ended_by = who
            t.history.append({"at": t.ended_at, "by": who, "change": 0, "until": t.until,
                              "why": (why or "").strip()[:300] or "ended early"})
            self.ctx.db.save_timeout(t)
            changed = await self._release(t)
        await self.ctx.audit(
            who, "timeout.end", f"{t.subject}/{t.service}",
            f"{self._service_name(t.service)} is {self._name(t.subject)}'s again"
            + (f" — {why.strip()}" if why.strip() else " (ended early)")
            + (f" · back to the rules: {', '.join(changed)}" if changed else ""))
        await self.ctx.after_change("timeout")
        return t

    # ── the clock ────────────────────────────────────────────────────────────
    async def tick(self) -> dict[str, int]:
        """Lift what has run its course; after `extend_at`, judge the day. → counts."""
        now = self.now()
        today = now.date()
        lifted = judged = 0
        for t in self.ctx.db.live_timeouts():
            until = _day(t.until)
            if until is None or until <= today:
                await self._lift(t)
                lifted += 1
        if now.time() >= self._extend_at():
            for t in self.standing(today):
                if t.checked_day != today.isoformat():
                    await self._evening(t, today)
                    judged += 1
        return {"lifted": lifted, "judged": judged}

    async def _lift(self, t: Timeout) -> None:
        async with self._lock:
            t.ended_at = utcnow().isoformat()
            t.ended_by = "time"
            t.history.append({"at": t.ended_at, "by": "warden", "change": 0,
                              "until": t.until, "why": "ran its course"})
            self.ctx.db.save_timeout(t)
            changed = await self._release(t)
        await self.ctx.audit(
            "system", "timeout.end", f"{t.subject}/{t.service}",
            f"{self._service_name(t.service)} is {self._name(t.subject)}'s again — the "
            f"timeout ran its course"
            + (f" · back to the rules: {', '.join(changed)}" if changed else ""))
        await self.ctx.after_change("timeout")

    async def _evening(self, t: Timeout, today: date) -> None:
        done = self.work_done(today)
        step = max(1, int(self.ctx.config.timeouts.extend_days))
        rule = self.ctx.config.timeouts.work_rule
        async with self._lock:
            t.checked_day = today.isoformat()
            if done:
                t.history.append({"at": utcnow().isoformat(), "by": "warden", "change": 0,
                                  "until": t.until, "why": "the day's work was done"})
            else:
                t.until = ((_day(t.until) or today) + timedelta(days=step)).isoformat()
                t.history.append({"at": utcnow().isoformat(), "by": "warden", "change": step,
                                  "until": t.until,
                                  "why": "the day's work was not done"
                                         + (f" (no rule {rule!r} to ask)" if done is None else "")})
            self.ctx.db.save_timeout(t)
        name, svc = self._name(t.subject), self._service_name(t.service)
        if done:
            await self.ctx.audit(
                "system", "timeout.kept", f"{t.subject}/{t.service}",
                f"{name} did today's work — no day added; {svc} back {_long(t.until)}")
        else:
            await self.ctx.audit(
                "system", "timeout.extend", f"{t.subject}/{t.service}",
                f"+{step} day{'s' if step != 1 else ''} — {name} did not do today's work"
                + (f" (no rule {rule!r} to ask, so counted as not done)" if done is None else
                   f" ({rule} never judged it done today)")
                + f"; {svc} now back {_long(t.until)}", ok=False)
        await self.ctx.after_change("timeout")

    # ── the switches ─────────────────────────────────────────────────────────
    async def _enforce(self, t: Timeout) -> None:
        """Shut the switches now: holds and device unblocks on them end, and the
        write reaches every device in the groups."""
        members = await self.ctx.adguard.resolve_clients()
        for g in t.groups:
            self.ctx.db.clear_pins([(g, t.service)])
            for c in members:
                if c.group == g:
                    self.ctx.db.delete_unblocks(c.name, [t.service])
            await self.ctx.adguard.set_service(g, t.service, ServiceState.blocked)

    async def _release(self, t: Timeout) -> list[str]:
        """The switches back to the rules' last word, device by device — what Reset
        would do. A switch no rule has decided stays as it is (blocked). → changes."""
        from .reset import last_words, word_for

        if self.standing() and any(g in x.groups and x.service == t.service
                                   for x in self.standing()):
            return []                          # another timeout still holds it
        switches, devices = await last_words(self.ctx)
        changed: list[str] = []
        for c in await self.ctx.adguard.resolve_clients():
            if c.group not in t.groups:
                continue
            w = word_for(c.name, c.group, t.service, switches, devices)
            if w is None or w.state is not ServiceState.allowed:
                continue
            try:
                if await self.ctx.adguard.set_device_states(
                        c.name, {t.service: ServiceState.allowed}):
                    changed.append(f"{t.service} on {c.name} → allowed ({w.name})")
            except Exception as e:
                log.warning("could not put %s back on %s: %s", t.service, c.name, e)
        return changed

    # ── names ────────────────────────────────────────────────────────────────
    def _name(self, subject: str) -> str:
        s = self.ctx.config.subject(subject)
        return (s.name.split()[0] if s and s.name else subject)

    def _service_name(self, sid: str) -> str:
        s = self.ctx.config.service(sid)
        return s.name if s else sid


def _day(iso: Optional[str]) -> Optional[date]:
    try:
        return date.fromisoformat(iso or "")
    except ValueError:
        return None


def _long(iso: str) -> str:
    d = _day(iso)
    return f"{d:%A} {d.day} {d:%B}" if d else iso


def _short(iso: str) -> str:
    d = _day(iso)
    return f"{d:%a} {d.day} {d:%b}" if d else iso
