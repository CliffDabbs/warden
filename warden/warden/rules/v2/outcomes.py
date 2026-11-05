"""The outcome decision: given the answer, what should happen right now?

Resolved when it FIRES, never when it is saved. Two forms:

  * picked  — "Do X to Y", where Y is a selector that expands against the house as it
              is at this moment (every group that has the service, every service in a
              category, a person's own devices). Expansion is code; no model.
  * text    — the person's own sentence, handed to the model together with the branch,
              the verdict, the current switches and holds, and the action catalogue.

Either way the result is a typed Action list, run through the dispatcher
(rules/dispatch.py) with its hold handling. Nothing is frozen at save time: a category selector cannot miss a service added to config next
month, and a written outcome is re-read at every firing.

Two things move out of the prompt and into code here:
  * idempotence — v1 asked the model not to return a no-op. Now the apply step reads
    the switch's current state and skips a write that would change nothing.
  * hold policy — an explicit field, not an inference from how the rule fired.
"""
from __future__ import annotations

import json
import logging
from typing import Any, Optional

from ...models import ServiceState
from ..schema import (
    Action, AddRuleAction, RemoveRuleAction, SetClientAction, SetClientServiceAction,
    SetGroupAction, SetHostServiceAction, SetProtectionAction, SetServiceAction,
)
from .facts import FactSnapshot
from .spec import ActionResult, Automation, OutcomeSpec, Resolution, SetSelector, Verdict

log = logging.getLogger("warden.rules.outcomes")

_SYSTEM = (
    "You are Warden's OUTCOME RESOLVER for a home parental-control system.\n"
    "A rule has ALREADY been judged and the answer is given to you. Your only job is to "
    "turn ONE outcome, written in plain English, into the exact switches to set right "
    "now.\n"
    "\n"
    "You are NOT deciding whether to act — that is settled. You are NOT deciding when "
    "to look again. Do not second-guess the verdict: if you think it is wrong, resolve "
    "the outcome anyway and say so in the reason.\n"
    "\n"
    "Rules:\n"
    "- Use ONLY actions from the catalogue. Never invent a group, service or device.\n"
    "- Every set_service / set_group / set_client / set_client_service action MUST carry "
    "\"state\": \"blocked\" or \"state\": \"allowed\" — exactly one of those two words. "
    "(\"current\" in the catalogue is how a switch is NOW, not a field to send.) An "
    "action without a valid state is refused.\n"
    "- Cover everything the outcome says, and nothing it does not. If it says \"the same "
    "set the 8pm rule turns off\", that is the group as a whole, not only the streaming "
    "services.\n"
    "- Prefer the widest action that says exactly what is meant: one set_group beats "
    "five set_service. Use set_client_service only when the outcome names a person's "
    "own device.\n"
    "- Actions whose target is already in the wanted state are harmless — Warden skips "
    "them — so do not leave one out for fear of repeating it.\n"
    "- parent_holds lists switches a parent set BY HAND. Warden enforces them itself; "
    "mention one in your reason only if it changes what you chose.\n"
    "\n"
    'Reply with ONLY this JSON object: {"actions": [ {"kind": "...", ...}, ... ], '
    '"reason": "<one short sentence>"}. An empty actions list means nothing to do.'
)


class Outcomes:
    def __init__(self, ctx) -> None:
        self.ctx = ctx

    # ── the menu ─────────────────────────────────────────────────────────────
    def catalog(self, facts: FactSnapshot) -> list[dict[str, Any]]:
        """Every switch that exists, with its current state. Built from the snapshot —
        no extra AdGuard calls, and identical to what the guard and rule just saw."""
        cat: list[dict[str, Any]] = [
            {"kind": "set_service", "group": sw["group"], "service": sw["service"],
             "current": sw["state"]}
            for sw in facts.switches
        ]
        for g in sorted({sw["group"] for sw in facts.switches}):
            cat.append({"kind": "set_group", "group": g, "state": "blocked | allowed",
                        "services": [s.id for s in self.ctx.config.services_for_group(g)],
                        "note": "blocked = every one of this group's services off; "
                                "allowed = all on"})
        # Per-device switches. Without these the only move for "YouTube off on Luke's
        # laptop" is the whole group, which takes a sibling's YouTube with it. Devices
        # come from AdGuard rather than config because a device can join a group by TAG
        # with no config entry of its own — which is exactly Luke's laptop.
        for d in facts.devices:
            if not d.get("group"):
                continue
            for s in self.ctx.config.services_for_group(d["group"]):
                cat.append({"kind": "set_client_service", "client": d["name"],
                            "service": s.id,
                            "current": ("blocked" if s.id in d["blocked_services"]
                                        else "allowed"),
                            "note": "ONE service on ONE device"})
        for m in self.ctx.config.managed_services:
            cat.append({"kind": "set_host_service", "service": m.id, "name": m.name,
                        "note": "GLOBAL — starts/stops the real service for EVERYONE in "
                                "the house and ends anything mid-stream. Only if the "
                                "outcome plainly asks for it."})
        return cat

    # ── resolving ────────────────────────────────────────────────────────────
    async def resolve(self, auto: Automation, spec: OutcomeSpec, branch: str,
                      verdict: Verdict, facts: FactSnapshot) -> Resolution:
        if spec.mode == "picked":
            try:
                return Resolution(actions=self.expand(spec.picked, facts),
                                  reason="picked outcome", at=facts.at, by="picked")
            except Exception as e:
                return Resolution(error=f"could not expand this outcome: {e}",
                                  at=facts.at, by="picked")
        return await self.resolve_text(auto, spec.text, branch, verdict, facts)

    async def resolve_text(self, auto: Automation, text: str, branch: str,
                           verdict: Verdict, facts: FactSnapshot) -> Resolution:
        if not (self.ctx.compiler and self.ctx.compiler.has_llm()):
            return Resolution(error="no LLM backend, so a written outcome cannot be "
                                    "resolved", at=facts.at)
        catalog = self.catalog(facts)
        payload = {
            "outcome": text,
            "branch": branch,
            "verdict": {"value": verdict.value, "explanation": verdict.explanation},
            "world": facts.for_resolver(),
            "catalogue": catalog,
        }
        try:
            data = await self.ctx.compiler.complete_json(
                _SYSTEM, json.dumps(payload, indent=2, default=str),
                model=(self.ctx.settings.resolve_model or None),
                purpose=f"outcome:{auto.id}")
        except Exception as e:
            log.warning("resolving the outcome of %s failed: %s", auto.id, e)
            return Resolution(error=f"{type(e).__name__}: {e}", at=facts.at)
        actions, dropped = self.parse_actions(data.get("actions") or [])
        reason = str(data.get("reason") or "").strip()
        if dropped:
            reason = (reason + " ").strip() + f"[dropped {len(dropped)} invalid action(s): " \
                                              f"{'; '.join(dropped[:3])}]"
            if not actions:
                # Everything the model offered was refused: that is a failure to resolve,
                # not "nothing to do", so the next firing retries.
                return Resolution(error=reason, at=facts.at)
        return Resolution(actions=actions, reason=reason, at=facts.at)

    # ── selector expansion ───────────────────────────────────────────────────
    def expand(self, items: list, facts: FactSnapshot) -> list[Action]:
        """Turn picked items into concrete actions against the house as it is now."""
        out: list[Action] = []
        for item in items:
            if isinstance(item, SetSelector):
                out.extend(self._expand_set(item, facts))
            else:
                out.append(item)                    # a literal action, as written
        return out

    def _expand_set(self, sel: SetSelector, facts: FactSnapshot) -> list[Action]:
        services = self._services_for(sel)
        targets = self._devices_for(sel, facts)
        out: list[Action] = []
        if targets is not None:                     # per-device
            for name in targets:
                if services is None:
                    out.append(SetClientAction(client=name, state=sel.state))
                else:
                    for sid in services:
                        out.append(SetClientServiceAction(client=name, service=sid,
                                                          state=sel.state))
            return out
        groups = sel.groups or self._groups_for(services)
        for g in groups:
            in_group = {s.id for s in self.ctx.config.services_for_group(g)}
            if services is None:
                out.append(SetGroupAction(group=g, state=sel.state))
                continue
            for sid in services:
                if sid in in_group:
                    out.append(SetServiceAction(group=g, service=sid, state=sel.state))
        return out

    def _services_for(self, sel: SetSelector) -> Optional[list[str]]:
        """The service ids a selector names, or None for "all of them"."""
        if sel.service:
            if self.ctx.config.service(sel.service) is None:
                raise ValueError(f"unknown service: {sel.service}")
            return [sel.service]
        if sel.category:
            ids = [s.id for s in self.ctx.config.services
                   if (getattr(s, "category", None) or "") == sel.category]
            if not ids:
                raise ValueError(f"no services in category {sel.category!r}")
            return ids
        return None

    def _groups_for(self, services: Optional[list[str]]) -> list[str]:
        if services is None:
            return [g.name for g in self.ctx.config.groups]
        out: list[str] = []
        for g in self.ctx.config.groups:
            have = {s.id for s in self.ctx.config.services_for_group(g.name)}
            if have & set(services):
                out.append(g.name)
        return out

    def _devices_for(self, sel: SetSelector, facts: FactSnapshot) -> Optional[list[str]]:
        """Device names when the selector is per-device, else None (= act on groups)."""
        if sel.client:
            return [sel.client]
        if not sel.device_of:
            return None
        # The resolved snapshot, not config: a device can join a group by AdGuard tag,
        # and the subject comes along with it.
        names = [c.name for g in facts.snapshot.groups for c in g.clients
                 if c.subject == sel.device_of]
        if not names:
            raise ValueError(f"no devices belong to subject {sel.device_of!r}")
        return names

    # ── validation of whatever the model returned ────────────────────────────
    def parse_actions(self, raw: list) -> tuple[list[Action], list[str]]:
        """Validate model-returned actions against the real config vocabulary.

        Anything unrecognised is DROPPED and reported rather than silently ignored —
        v1 dropped invalid actions without a word, so an outcome that half-applied
        looked identical to one the model chose to keep narrow.
        """
        groups = {g.name for g in self.ctx.config.groups}
        out: list[Action] = []
        dropped: list[str] = []
        for a in raw:
            if not isinstance(a, dict):
                dropped.append(f"not an object: {a!r}"[:80])
                continue
            kind = a.get("kind")
            # Exactly "blocked" or "allowed", or the action is refused. Reading anything
            # else as "allowed" meant a model that left the state out, or wrote "block",
            # UNBLOCKED the house — a "keep it all off" outcome resolved to group=allowed.
            raw_state = a.get("state")
            state = {"blocked": ServiceState.blocked,
                     "allowed": ServiceState.allowed}.get(raw_state)
            try:
                if state is None and kind in ("set_service", "set_group", "set_client",
                                              "set_client_service"):
                    raise ValueError(f"state must be 'blocked' or 'allowed', got {raw_state!r}")
                if kind == "set_service":
                    g, svc = a.get("group"), a.get("service")
                    if g not in groups:
                        raise ValueError(f"unknown group {g!r}")
                    if svc not in {s.id for s in self.ctx.config.services_for_group(g)}:
                        raise ValueError(f"{svc!r} is not a service of group {g!r}")
                    out.append(SetServiceAction(group=g, service=svc, state=state))
                elif kind == "set_group":
                    if a.get("group") not in groups:
                        raise ValueError(f"unknown group {a.get('group')!r}")
                    out.append(SetGroupAction(group=a["group"], state=state))
                elif kind == "set_client":
                    if not a.get("client"):
                        raise ValueError("no client named")
                    out.append(SetClientAction(client=a["client"], state=state))
                elif kind == "set_client_service":
                    svc = a.get("service")
                    if not a.get("client"):
                        raise ValueError("no client named")
                    if self.ctx.config.service(svc) is None:
                        raise ValueError(f"unknown service {svc!r}")
                    out.append(SetClientServiceAction(client=a["client"], service=svc,
                                                      state=state))
                elif kind == "set_host_service":
                    sid = a.get("service")
                    if self.ctx.config.managed_service(sid) is None:
                        raise ValueError(f"unknown host service {sid!r}")
                    out.append(SetHostServiceAction(service=sid,
                                                    running=bool(a.get("running", False))))
                elif kind == "set_protection":
                    out.append(SetProtectionAction(enabled=bool(a.get("enabled", True))))
                elif kind == "add_rule":
                    out.append(AddRuleAction(rule=str(a.get("rule") or "")))
                elif kind == "remove_rule":
                    out.append(RemoveRuleAction(rule=str(a.get("rule") or "")))
                else:
                    raise ValueError(f"unknown kind {kind!r}")
            except Exception as e:
                dropped.append(str(e)[:120])
        return out, dropped

    # ── idempotence ──────────────────────────────────────────────────────────
    def needs_change(self, action: Action, facts: FactSnapshot) -> bool:
        """Would this action actually move anything? Unknown counts as yes."""
        k = action.kind
        if k == "set_service":
            sw = facts.switch_state(action.group, action.service)
            if sw is None:
                return True
            return bool(sw["mixed"]) or sw["state"] != action.state.value
        if k == "set_group":
            svcs = [s.id for s in self.ctx.config.services_for_group(action.group)]
            if not svcs:
                return False
            for sid in svcs:
                sw = facts.switch_state(action.group, sid)
                if sw is None or sw["mixed"] or sw["state"] != action.state.value:
                    return True
            return False
        if k == "set_client_service":
            dev = facts.device(action.client)
            if dev is None:
                return True
            blocked = action.service in dev["blocked_services"]
            return blocked != (action.state is ServiceState.blocked)
        if k == "set_client":
            dev = facts.device(action.client)
            if dev is None or not dev.get("group"):
                return True
            svcs = {s.id for s in self.ctx.config.services_for_group(dev["group"])}
            if not svcs:
                return False
            blocked = svcs & set(dev["blocked_services"])
            return (blocked != svcs) if action.state is ServiceState.blocked else bool(blocked)
        if k == "set_protection":
            return facts.protection is None or facts.protection != action.enabled
        # A host service's real state needs an SSH round trip, and filter rules are a
        # list read; both are cheap to re-assert and not worth a probe here.
        return True

    # ── applying ─────────────────────────────────────────────────────────────
    async def apply(self, auto: Automation, actions: list[Action], facts: FactSnapshot,
                    who: str) -> list[ActionResult]:
        """Execute the resolved actions through the dispatcher (rules/dispatch.py).

        The hold policy maps straight onto its `fired_by`: `reset` clears a pin and
        writes (the 8pm switch-off IS the reset a manual unblock waits for), `respect`
        spares held switches.
        """
        fired_by = "reset" if auto.hold_policy() == "reset" else "signal"
        dispatch = getattr(self.ctx, "dispatch", None)
        results: list[ActionResult] = []
        for a in actions:
            payload = a.model_dump(mode="json")
            if not self.needs_change(a, facts):
                results.append(ActionResult(action=payload, status="already",
                                            detail=describe(a) + " — already there"))
                continue
            if dispatch is None:
                results.append(ActionResult(action=payload, status="error",
                                            detail="no action dispatcher available"))
                continue
            try:
                note = await dispatch.execute(a, fired_by, who)
                status = "spared" if (note or "").startswith("spared") else "applied"
                results.append(ActionResult(action=payload, status=status,
                                            detail=describe(a) + (f" [{note}]" if note else "")))
            except Exception as e:
                results.append(ActionResult(action=payload, status="error",
                                            detail=f"{describe(a)}: {e}"))
        return results

    def dry(self, actions: list[Action], facts: FactSnapshot) -> list[ActionResult]:
        """What apply() would do, without doing any of it."""
        return [
            ActionResult(action=a.model_dump(mode="json"),
                         status=("would" if self.needs_change(a, facts) else "already"),
                         detail=describe(a))
            for a in actions
        ]


def describe(a: Action) -> str:
    k = a.kind
    if k == "set_service":
        return f"{a.group}/{a.service}={a.state.value}"
    if k == "set_group":
        return f"group {a.group}={a.state.value}"
    if k == "set_client":
        return f"device {a.client}={a.state.value}"
    if k == "set_client_service":
        return f"{a.client}/{a.service}={a.state.value}"
    if k == "set_protection":
        return f"protection={'on' if a.enabled else 'off'}"
    if k == "add_rule":
        return f"+filter {a.rule}"
    if k == "remove_rule":
        return f"-filter {a.rule}"
    if k == "set_host_service":
        return f"{a.service}={'running' if a.running else 'stopped'} (whole house)"
    return str(k)
