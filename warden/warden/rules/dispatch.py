"""Dispatcher — turn one typed Action into the matching AdGuard / host call.

The rules engine decides WHAT to do; this is the one place that does it. It carries
the hold semantics that took real household incidents to get right, so there is
exactly one copy of them:

  * "reset"  (a clock-driven rule, or a person pressing Run): the write IS the reset a
    manual hold waits for. Pins are cleared BEFORE the write — clearing after meant a
    transient AdGuard error stranded the pin, locking the rules out of the very switch
    they could have repaired. A device's per-service unblock on that switch ends the
    same way, and before the write for the same reason (overrides.py).
  * "signal" (a rule reacting to data): automation must not undo a parent's hand —
    held switches are spared, and the spared set is reported in the note.
  * a timeout (warden/timeouts.py) outranks both: the write layer keeps its switches
    shut whatever was asked, and the note says so — "youtube kept blocked — Luke's
    timeout until Sat 21 Nov" — so a rule's record never claims an unblock that
    didn't happen.

It also owns the timed revert behind quick actions, because that is a scheduled
dispatch too.
"""
from __future__ import annotations

import logging
from datetime import timedelta
from typing import TYPE_CHECKING, Any, Optional

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.date import DateTrigger

from ..models import ServiceState, utcnow
from .schema import Action

if TYPE_CHECKING:  # avoid an import cycle; ctx is wired in main.py
    from ..context import AppContext

log = logging.getLogger("warden.dispatch")


class Dispatcher:
    def __init__(self, ctx: "AppContext") -> None:
        self.ctx = ctx
        self._scheduler: Optional[AsyncIOScheduler] = None

    async def start(self) -> None:
        if self._scheduler is None:
            self._scheduler = AsyncIOScheduler(
                timezone=self.ctx.settings.tz,
                job_defaults={"misfire_grace_time": 60, "coalesce": True},
            )
        if not self._scheduler.running:
            self._scheduler.start()

    async def stop(self) -> None:
        if self._scheduler is not None and self._scheduler.running:
            self._scheduler.shutdown(wait=False)
        self._scheduler = None

    # ── one action ───────────────────────────────────────────────────────────
    async def execute(self, action: Action, fired_by: str = "reset",
                      who: str = "system") -> Optional[str]:
        """Dispatch one action. Returns a short note for the audit line, or None.

        Group/service/client names are validated against config first, so an unknown
        target raises a clear ValueError rather than a murky failure deep in the
        AdGuard layer.
        """
        ag = self.ctx.adguard
        if ag is None:
            raise RuntimeError("AdGuard service not available")
        holds = (self.ctx.db.active_pins(utcnow().isoformat())
                 if fired_by == "signal" else {})
        tmo = getattr(self.ctx, "timeouts", None)
        banned = tmo.banned() if tmo is not None else {}
        opening = getattr(action, "state", None) is ServiceState.allowed

        def kept(group: str, services: list[str]) -> str:
            shut = set(services) & banned.get(group, set()) if opening else set()
            return tmo.kept_note({group: shut}) if shut and tmo is not None else ""

        k = action.kind
        if k == "set_service":
            self._require_group(action.group)
            self._require_service(action.service)
            if (action.group, action.service) in holds:
                return "spared: manual hold"
            if fired_by == "reset":
                self.ctx.db.clear_pins([(action.group, action.service)])
                if not opening:
                    await self._end_unblocks(action.group, [action.service])
            await ag.set_service(action.group, action.service, action.state)
            return kept(action.group, [action.service]) or None
        elif k == "set_group":
            self._require_group(action.group)
            group_svcs = [svc.id for svc in self.ctx.config.services_for_group(action.group)]
            held = [svc for svc in group_svcs if (action.group, svc) in holds]
            if held:
                for svc in group_svcs:
                    if svc not in held:
                        await ag.set_service(action.group, svc, action.state)
                return (f"spared {len(held)} manually-held switch(es)"
                        + (f"; {kept(action.group, group_svcs)}"
                           if kept(action.group, group_svcs) else ""))
            if fired_by == "reset":
                self.ctx.db.clear_pins([(action.group, svc) for svc in group_svcs])
                if not opening:
                    await self._end_unblocks(action.group, group_svcs)
            await ag.set_group(action.group, action.state)
            return kept(action.group, group_svcs) or None
        elif k == "set_client":
            cc = await self._require_client(ag, action.client)
            await ag.set_client(action.client, action.state)
            return kept(cc.group, [s.id for s in self.ctx.config.services_for_group(cc.group)]) or None
        elif k == "set_client_service":
            cc = await self._require_client(ag, action.client)
            await ag.set_client_service(action.client, action.service, action.state)
            return kept(cc.group, [action.service]) or None
        elif k == "set_protection":
            await ag.set_protection(action.enabled)
        elif k == "add_rule":
            await ag.add_rule(action.rule)
        elif k == "remove_rule":
            await ag.remove_rule(action.rule)
        elif k == "set_host_service":
            svc = self.ctx.config.managed_service(action.service)
            if svc is None:
                raise ValueError(f"unknown managed service: {action.service}")
            if self.ctx.hosts is None:
                raise RuntimeError("host control not available")
            if ("_host", action.service) in holds:
                return "spared: manual hold"
            if fired_by == "reset":
                self.ctx.db.clear_pins([("_host", action.service)])
            await self.ctx.hosts.set_running(svc, action.running, who)
        else:  # discriminated union makes this unreachable, but stay defensive
            raise ValueError(f"unknown action kind: {k}")
        return None

    async def _end_unblocks(self, group: str, services: list[str]) -> None:
        """A scheduled rule is SHUTTING these switches: the device unblocks on them end
        (the 8pm switch-off is what "until the reset" means). A scheduled rule OPENING
        a switch leaves them be — there is nothing to end, and under a timeout the
        unblock is a parent's one door through the hold: the 9:15pm streaming rule
        must not slam it (2026-11-16)."""
        keeper = getattr(self.ctx, "unblocks", None)
        if keeper is not None:
            await keeper.end_for_reset(group, services)

    # ── timed revert for quick actions ───────────────────────────────────────
    def pending_quick_reverts(self) -> list[dict]:
        if self._scheduler is None:
            return []
        return [{"id": j.id.split(":", 2)[-1], "at": j.next_run_time.isoformat()
                 if j.next_run_time else None}
                for j in self._scheduler.get_jobs() if j.id.startswith("quick:revert:")]

    def cancel_quick_reverts(self) -> list[dict]:
        """Drop every pending quick-action revert (Reset). → what was pending."""
        pending = self.pending_quick_reverts()
        for p in pending:
            try:
                self._scheduler.remove_job(f"quick:revert:{p['id']}")
            except Exception:
                pass
        return pending

    def arm_quick_revert(self, aid: str, label: str,
                         prior: list[tuple[str, str, Any]], minutes: int) -> None:
        """Put the switches a quick action changed back where they were, later.

        In-memory only and deliberately so: if Warden is down at the revert time the
        safest outcome is that the operator notices, not that a stale revert fires at
        an arbitrary moment after a restart.
        """
        if self._scheduler is None:
            return
        when = utcnow() + timedelta(minutes=max(1, int(minutes)))
        self._scheduler.add_job(
            self._quick_revert_job, DateTrigger(run_date=when),
            args=[aid, label, prior, utcnow().isoformat()],
            id=f"quick:revert:{aid}", replace_existing=True,
            misfire_grace_time=600, coalesce=True,
        )
        log.info("quick action %s will revert at %s", aid, when.isoformat())

    async def _quick_revert_job(self, aid: str, label: str,
                                prior: list[tuple[str, str, Any]],
                                armed_at: str = "") -> None:
        # a pin created AFTER the quick action means someone changed their mind by
        # hand in the meantime — that newer choice outranks this revert
        pins = self.ctx.db.active_pins(utcnow().isoformat())
        restored: list[str] = []
        skipped: list[str] = []
        for group, service, state in prior:
            pin = pins.get((group, service))
            if pin and armed_at and (pin.get("created_at") or "") > armed_at:
                skipped.append(f"{group}/{service}")
                continue
            try:
                await self.ctx.adguard.set_service(group, service, state)
                # the manual window is over: putting the switch back releases its hold
                self.ctx.db.clear_pins([(group, service)])
                restored.append(f"{group}/{service}={getattr(state, 'value', state)}")
            except Exception as e:
                await self.ctx.audit("scheduler", "quick_revert", f"{aid}:{group}/{service}",
                                     f"failed: {e}", ok=False)
        note = f"reverted {label}: {', '.join(restored) or 'nothing'}"
        if skipped:
            note += f" | left alone (newer manual hold): {', '.join(skipped)}"
        await self.ctx.audit("scheduler", "quick_revert", aid, note)
        await self.ctx.after_change("quick_revert")

    # ── config validation ────────────────────────────────────────────────────
    def _require_group(self, name: str) -> None:
        if self.ctx.config.group(name) is None:
            raise ValueError(f"unknown group: {name}")

    def _require_service(self, sid: str) -> None:
        if self.ctx.config.service(sid) is None:
            raise ValueError(f"unknown service: {sid}")

    async def _require_client(self, ag, name: str):
        # Resolved, not config-only: a device can join a group by AdGuard tag.
        cc = next((c for c in await ag.resolve_clients() if c.name == name), None)
        if cc is None:
            raise ValueError(f"unknown client: {name}")
        return cc
