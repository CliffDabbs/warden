"""Device unblocks — one service, on one device, by hand, until the next reset.

"Disney+ on the Living Room TV", not "everything on the Living Room TV forever". Until
2026-11-04 a device unblock exempted the whole device from every group write, with
2h/4h/24h/forever options; the Shield had sat on "forever" for three weeks without
anyone noticing, and it made the TV switches read "mixed" the whole time.

Now (one `device_unblocks` row per device and service):

  * While it stands, group writes leave exactly that service on exactly that device
    alone (AdGuardService._apply); the device's other services follow the group.
  * It ends at the **next scheduled reset of its group that SHUTS the switch** — the
    8pm switch-off writing it, same as a hand-set switch (rules/dispatch.py calls
    `end_for_reset` before that write; a scheduled rule merely opening the switch
    leaves the unblock be) — or after 2 hours if that was picked. A 04:00 safety net
    covers a group no schedule ever resets.
  * A parent may make one **despite a timeout** (timeouts.py) — by name, never as part
    of "all" — and the hold spares that one device until the unblock ends.
  * When it ends on its own clock, the device goes back **in line with its group**,
    not blocked outright: a 2-hour unblock that runs out during the evening's
    streaming window must not block the one device while the rest are allowed.
    "In line" is, in order: a hand-set switch on the group; what the group's other
    devices have; the rules' last word (reset.py); blocked.

The old whole-device rows (`overrides`) are converted once, at start-up.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import Optional
from zoneinfo import ZoneInfo

from .models import DeviceUnblock, ServiceState, utcnow

log = logging.getLogger("warden.overrides")

SWEEP_SECONDS = 60
UNTIL = {"reset": None, "2h": 2}          # what the Devices page offers


class DeviceUnblocks:
    def __init__(self, ctx) -> None:
        self.ctx = ctx
        self._task: Optional[asyncio.Task] = None

    # ── lifecycle ────────────────────────────────────────────────────────────
    async def start(self) -> None:
        await self.migrate_legacy()
        if self._task is None:
            self._task = asyncio.create_task(self._loop())
            log.info("device unblock keeper started (sweep every %ds)", SWEEP_SECONDS)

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
                await self.sweep()
            except asyncio.CancelledError:
                raise
            except Exception as e:            # a bad sweep must not kill the loop
                log.warning("unblock sweep failed: %s", e)
            await asyncio.sleep(SWEEP_SECONDS)

    # ── clocks ───────────────────────────────────────────────────────────────
    def _safety_net(self) -> str:
        """The next 04:00 local — only for a group no schedule ever resets."""
        try:
            tz = ZoneInfo(self.ctx.settings.tz)
        except Exception:
            tz = timezone.utc
        now = datetime.now(tz)
        four = now.replace(hour=4, minute=0, second=0, microsecond=0)
        if four <= now:
            four += timedelta(days=1)
        return four.astimezone(timezone.utc).isoformat()

    def expiry(self, until: str) -> str:
        hours = UNTIL.get(until)
        if hours is None:
            return self._safety_net()
        return (utcnow() + timedelta(hours=hours)).isoformat()

    # ── which device, which services ─────────────────────────────────────────
    async def _device(self, client: str):
        cc = next((c for c in await self.ctx.adguard.resolve_clients() if c.name == client),
                  None)
        if cc is None:
            raise ValueError(f"{client!r} isn't a device Warden manages")
        return cc

    def _services(self, group: str, services: list[str]) -> list[str]:
        managed = [s.id for s in self.ctx.config.services_for_group(group)]
        if not services:
            return managed
        bad = [s for s in services if s not in managed]
        if bad:
            raise ValueError(f"the {group} group has no switch for {', '.join(bad)}")
        return list(dict.fromkeys(services))

    # ── a parent's hand ──────────────────────────────────────────────────────
    async def unblock(self, client: str, services: list[str], until: str,
                      who: str, despite: bool = False) -> list[DeviceUnblock]:
        """Unblock `services` (all of the group's, if empty) on one device.

        `despite`: a parent opening a switch a TIMEOUT holds, on this one device, for
        this while — "YouTube on the Living Room TV while Luke's out". Only for services
        asked for by name: "all of them" always leaves a timeout's switch out, so the
        whole-device button can't open it by accident. The row carries the timeout's id
        and the write layer spares the device (AdGuardService.spared); the hold is back
        the moment the unblock ends, the same way every unblock ends.
        """
        if until not in UNTIL:
            raise ValueError(f"unknown duration: {until!r} (one of {', '.join(UNTIL)})")
        cc = await self._device(client)
        svcs = self._services(cc.group, services)
        # a timeout's switch isn't a parent's to open by the device door either — unless
        # said so, by name: asked for by name it is refused outright; among "all of
        # them" it is left out and said
        tmo = getattr(self.ctx, "timeouts", None)
        held = {s: tmo.holding(cc.group, s) for s in svcs} if tmo is not None else {}
        held = {s: t for s, t in held.items() if t is not None}
        opened = dict(held) if (despite and services) else {}
        shut = [s for s in svcs if s in held and s not in opened]
        svcs = [s for s in svcs if s not in shut]
        if shut and not svcs:
            raise ValueError(tmo.refusal(cc.group, shut[0]))
        now, expires = utcnow().isoformat(), self.expiry(until)
        rows = [DeviceUnblock(client=client, service=s, created_at=now, expires_at=expires,
                              actor=who, until=until,
                              despite=opened[s].id if s in opened else None) for s in svcs]
        # Recorded BEFORE the write, so a rule firing in between can't re-block it.
        for r in rows:
            self.ctx.db.add_unblock(r)
        try:
            await self.ctx.adguard.set_device_states(
                client, {s: ServiceState.allowed for s in svcs})
        except Exception:
            self.ctx.db.delete_unblocks(client, svcs)      # no phantom exemption
            raise
        label = "until the 8pm reset" if until == "reset" else "for 2 hours"
        spite = "; ".join(f"{s} opened despite {tmo._name(t.subject)}'s timeout — for anyone "
                          f"using this device" for s, t in opened.items())
        await self.ctx.audit(who, "device.unblock", client,
                             f"{', '.join(svcs)} unblocked {label}"
                             + (f" · {spite}" if spite else "")
                             + (f" · {tmo.kept_note({cc.group: set(shut)})}" if shut else ""))
        await self.ctx.after_change("device.unblock")
        return rows

    async def reblock(self, client: str, services: list[str], who: str) -> list[str]:
        """End some (or all) of a device's unblocks now, and put it back in line."""
        cc = await self._device(client)
        svcs = self._services(cc.group, services) if services else None
        gone = self.ctx.db.delete_unblocks(client, svcs)
        ended = [u.service for u in gone] or (svcs or [])
        changed = await self.realign(client, cc.group, ended)
        await self.ctx.audit(who, "device.reblock", client,
                             f"{', '.join(ended) or 'nothing'} back in line with "
                             f"{cc.group}" + (f" ({', '.join(changed)} changed)" if changed else ""))
        await self.ctx.after_change("device.reblock")
        return changed

    # ── back in line ─────────────────────────────────────────────────────────
    async def in_line(self, client: str, group: str, services: list[str]) -> dict[str, ServiceState]:
        """What each service on this device should be, if nobody had touched it."""
        from .reset import last_words, word_for

        pins = self.ctx.db.active_pins(utcnow().isoformat())
        exempt = self.ctx.db.live_unblocks(utcnow().isoformat())
        others = [c for c in await self.ctx.adguard.list_clients()
                  if c.group == group and c.name != client and c.exists_in_adguard]
        words: Optional[tuple] = None
        out: dict[str, ServiceState] = {}
        for svc in services:
            pin = pins.get((group, svc))
            if pin:
                out[svc] = ServiceState(pin["state"])
                continue
            peers = [ServiceState.blocked if svc in c.blocked_services else ServiceState.allowed
                     for c in others if svc not in (exempt.get(c.name) or ())]
            if peers and len(set(peers)) == 1:
                out[svc] = peers[0]
                continue
            if words is None:
                words = await last_words(self.ctx)
            w = word_for(client, group, svc, *words)
            out[svc] = w.state if w else ServiceState.blocked
        return out

    async def realign(self, client: str, group: str, services: list[str]) -> list[str]:
        if not services:
            return []
        return await self.ctx.adguard.set_device_states(
            client, await self.in_line(client, group, services))

    # ── endings ──────────────────────────────────────────────────────────────
    async def sweep(self) -> int:
        """End every unblock whose clock has run out. → how many."""
        due = self.ctx.db.expired_unblocks(utcnow().isoformat())
        if not due:
            return 0
        by_client: dict[str, list[str]] = {}
        for u in due:
            by_client.setdefault(u.client, []).append(u.service)
        for client, svcs in by_client.items():
            self.ctx.db.delete_unblocks(client, svcs)
            try:
                cc = await self._device(client)
                changed = await self.realign(client, cc.group, svcs)
                await self.ctx.audit("system", "device.unblock_ended", client,
                                     f"{', '.join(svcs)}: time up — back in line with "
                                     f"{cc.group}" + (f" ({', '.join(changed)} changed)"
                                                      if changed else ""))
            except Exception as e:
                await self.ctx.audit("system", "device.unblock_ended", client,
                                     f"{', '.join(svcs)}: time up, but putting it back "
                                     f"failed: {e}", ok=False)
        await self.ctx.after_change("device.unblock_ended")
        return len(due)

    async def end_for_reset(self, group: str, services: list[str]) -> list[DeviceUnblock]:
        """A scheduled rule is about to reset these switches: the unblocks on them end
        now, so the write reaches those devices too. Called by the dispatcher."""
        members = {c.name for c in await self.ctx.adguard.resolve_clients()
                   if c.group == group}
        ended: list[DeviceUnblock] = []
        for client in members:
            ended += self.ctx.db.delete_unblocks(client, list(services))
        if ended:
            await self.ctx.audit("system", "device.unblock_ended", group,
                                 "ended by the scheduled reset: " + ", ".join(
                                     f"{u.service} on {u.client}" for u in ended))
        return ended

    # ── the old model ────────────────────────────────────────────────────────
    async def migrate_legacy(self) -> int:
        """Whole-device overrides → per-service unblocks until the next reset. A device
        Warden doesn't manage (now including the Shield) just loses its row."""
        legacy = self.ctx.db.list_overrides()
        for o in legacy:
            self.ctx.db.delete_override(o.client)
            try:
                cc = await self._device(o.client)
            except Exception:
                await self.ctx.audit("system", "device.unblock_migrated", o.client,
                                     "old whole-device unblock dropped — not a device "
                                     "Warden manages")
                continue
            svcs = self._services(cc.group, [])
            expires = self._safety_net()
            for s in svcs:
                self.ctx.db.add_unblock(DeviceUnblock(
                    client=o.client, service=s, created_at=o.created_at or utcnow().isoformat(),
                    expires_at=expires, actor=o.actor, until="reset"))
            await self.ctx.audit("system", "device.unblock_migrated", o.client,
                                 f"old whole-device unblock → {', '.join(svcs)} until the "
                                 f"next reset")
        return len(legacy)
