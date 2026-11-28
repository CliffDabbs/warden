"""Reset — take away every hand-set control and put the house back the way the rules left it.

Asked for on 2026-11-04 after mornings of switches being flipped one after another,
each on top of the last. Manual controls pile up in three places, each with its own
expiry, and nobody can see them all at once:

  * holds   (switch_pins)      a switch flipped by hand; rules leave it until 8pm
  * device unblocks            one service on one device, by hand (overrides.py)
  * quick-action timers        "Streaming on (2h)" waiting to put things back

Reset clears all three, then sets every managed device's services to **the rules' last
word** — for each switch, the most recent decision an enabled rule made about it,
replayed from the rules' own evaluation records. At 10am that is seed-3's "keep
everything blocked"; at 10pm it is the 8pm switch-off, then 9:15pm's "streaming on".
A rule that wrote a single device (set_client…) counts for that device, and the later
of a group decision and a device decision wins.

A switch no enabled rule has decided about in the last few days is left as it is, and
said so. The Plex server is left alone too, whatever its last word: it is the whole
house's, not a kids' switch — its hold is cleared, nothing more.

`plan()` works it all out and changes nothing (the confirmation the button shows);
`reset()` does it, as one line in the Activity feed.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Optional

from .models import ServiceState, utcnow

log = logging.getLogger("warden.reset")

LOOKBACK_HOURS = 96


@dataclass
class Word:
    """One rule's decision about one switch."""
    state: ServiceState
    at: str                 # ISO, when the rule decided
    by: str                 # automation id
    name: str = ""          # its name, for the people reading the result


async def last_words(ctx) -> tuple[dict[tuple[str, str], Word], dict[tuple[str, str], Word]]:
    """→ ({(group, service): Word}, {(device, service): Word}) from enabled rules.

    Replays the recorded results oldest-first, so the last decision wins. "already"
    and "spared" count as much as "applied": the rule wanted that state either way.
    """
    since = (utcnow() - timedelta(hours=LOOKBACK_HOURS)).isoformat()
    autos = {a.id: a for a in ctx.db.list_automations()}
    group_of = {c.name: c.group for c in await ctx.adguard.resolve_clients()}
    switches: dict[tuple[str, str], Word] = {}
    devices: dict[tuple[str, str], Word] = {}
    for ev in ctx.db.automation_results_since(since):
        auto = autos.get(ev.automation_id)
        if auto is None or not auto.enabled:
            continue
        at = ev.at.isoformat()
        for r in ev.results:
            if r.status not in ("applied", "already", "spared"):
                continue
            a = r.action or {}
            try:
                state = ServiceState(a.get("state"))
            except ValueError:
                continue
            word = Word(state, at, auto.id, auto.name or auto.id)
            kind = a.get("kind")
            if kind == "set_service":
                switches[(a.get("group"), a.get("service"))] = word
            elif kind == "set_group":
                for svc in ctx.config.services_for_group(a.get("group")):
                    switches[(a.get("group"), svc.id)] = word
            elif kind == "set_client":
                g = group_of.get(a.get("client"))
                for svc in (ctx.config.services_for_group(g) if g else []):
                    devices[(a.get("client"), svc.id)] = word
            elif kind == "set_client_service":
                devices[(a.get("client"), a.get("service"))] = word
    return switches, devices


def word_for(device: str, group: str, service: str, switches: dict, devices: dict) -> Optional[Word]:
    """The later of the group's decision and the device's own."""
    words = [w for w in (switches.get((group, service)), devices.get((device, service))) if w]
    return max(words, key=lambda w: w.at) if words else None


async def plan(ctx) -> dict[str, Any]:
    """What Reset would clear and change. Changes nothing."""
    now = utcnow().isoformat()
    pins = ctx.db.active_pins(now)
    unblocks = ctx.db.list_unblocks()
    dispatch = getattr(ctx, "dispatch", None)
    timers = dispatch.pending_quick_reverts() if dispatch is not None else []
    switches, devices = await last_words(ctx)
    snap_clients = {c.name: c for c in await ctx.adguard.list_clients()}
    tmo = getattr(ctx, "timeouts", None)
    banned = tmo.banned() if tmo is not None else {}

    changes: list[dict] = []
    unknown: list[dict] = []
    kept = 0
    for cc in await ctx.adguard.resolve_clients():
        cur = snap_clients.get(cc.name)
        if cur is None or not cur.exists_in_adguard:
            continue
        blocked = set(cur.blocked_services)
        for svc in ctx.config.services_for_group(cc.group):
            if svc.id in banned.get(cc.group, ()):   # a timeout's: not Reset's to open —
                # but a door a parent opened through it (a device unblock made despite
                # the timeout) is a manual control like any other, and goes: shut again
                if svc.id not in blocked:
                    t = tmo.holding(cc.group, svc.id)
                    changes.append({"device": cc.name, "group": cc.group, "service": svc.id,
                                    "from": ServiceState.allowed.value,
                                    "to": ServiceState.blocked.value,
                                    "by": f"{tmo._name(t.subject)}'s timeout" if t else "timeout",
                                    "at": t.started_at if t else now})
                continue
            w = word_for(cc.name, cc.group, svc.id, switches, devices)
            now_state = ServiceState.blocked if svc.id in blocked else ServiceState.allowed
            if w is None:
                unknown.append({"device": cc.name, "service": svc.id,
                                "state": now_state.value})
            elif w.state is not now_state:
                changes.append({"device": cc.name, "group": cc.group, "service": svc.id,
                                "from": now_state.value, "to": w.state.value,
                                "by": w.name, "at": w.at})
            else:
                kept += 1
    return {
        "holds": [{"switch": f"{g}/{s}", "state": row.get("state"), "by": row.get("actor"),
                   "since": row.get("created_at")} for (g, s), row in pins.items()],
        "unblocks": [u.model_dump() for u in unblocks],
        "timers": timers,
        "changes": changes,
        "unchanged": kept,
        "unknown": unknown,
        "rules": sorted({(c["by"]) for c in changes}),
    }


async def reset(ctx, who: str) -> dict[str, Any]:
    """Clear every manual control and apply the rules' last word. → the plan, as done."""
    p = await plan(ctx)
    ctx.db.clear_all_pins()
    ctx.db.delete_unblocks()
    for o in ctx.db.list_overrides():                 # anything the old model left
        ctx.db.delete_override(o.client)
    if getattr(ctx, "dispatch", None) is not None:
        ctx.dispatch.cancel_quick_reverts()

    by_device: dict[str, dict[str, ServiceState]] = {}
    for c in p["changes"]:
        by_device.setdefault(c["device"], {})[c["service"]] = ServiceState(c["to"])
    failed: list[str] = []
    for device, states in by_device.items():
        try:
            await ctx.adguard.set_device_states(device, states)
        except Exception as e:
            log.warning("reset could not write %s: %s", device, e)
            failed.append(f"{device}: {e}")
    p["failed"] = failed

    bits = []
    if p["holds"]:
        bits.append(f"{len(p['holds'])} hand-set switch(es)")
    if p["unblocks"]:
        bits.append(f"{len(p['unblocks'])} device unblock(s)")
    if p["timers"]:
        bits.append(f"{len(p['timers'])} quick-action timer(s)")
    detail = "cleared " + (", ".join(bits) if bits else "nothing (no manual controls)")
    if p["changes"]:
        moved = "; ".join(f"{c['device']} {c['service']}→{c['to']}" for c in p["changes"][:12])
        detail += (f" · back to the rules ({', '.join(p['rules'])}): {moved}"
                   + (" …" if len(p["changes"]) > 12 else ""))
    else:
        detail += " · every switch already matched the rules"
    if p["unknown"]:
        detail += f" · {len(p['unknown'])} switch(es) no rule has decided — left as they are"
    if failed:
        detail += f" · FAILED: {'; '.join(failed)}"
    await ctx.audit(who, "reset", "manual controls", detail[:900], ok=not failed)
    await ctx.after_change("reset")
    return p
