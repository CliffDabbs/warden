"""Turning a v1 Rule into a v2 Automation.

Deterministic rules migrate mechanically and losslessly: a cron trigger becomes a
picked trigger, the compiled actions become a picked outcome, and there is no rule to
decide, so `rule.mode` is `always`.

A DYNAMIC rule cannot be migrated automatically and is not guessed at. Its text is one
blob in which the trigger, the rule and the outcome are interleaved — splitting that is
a judgement about what someone meant, so the whole text lands in the rule box, the
automation is imported DISABLED, and a note says what has to be decided by a person.
Guessing here would silently change what a rule does to a household's controls.
"""
from __future__ import annotations

from typing import Optional

from ...models import utcnow
from ..schema import (
    CompiledRule, ManualTrigger as V1Manual, Rule, ScheduleTrigger, SignalTrigger,
)
from .spec import (
    AtTrigger, Automation, CronTrigger, ManualTrigger, OnFactTrigger, OutcomeSpec,
    RuleSpec, TriggerSpec,
)


def _name_from(text: str, limit: int = 60) -> str:
    one = " ".join((text or "").split())
    return one[:limit].rstrip(" ,.;") + ("…" if len(one) > limit else "")


def _trigger_from_cron(cron: str) -> tuple[list, str]:
    """`M H * * DOW` becomes an `at`; anything else keeps the raw cron."""
    parts = (cron or "").split()
    if len(parts) == 5:
        minute, hour, dom, month, dow = parts
        if (dom == "*" and month == "*" and minute.isdigit() and hour.isdigit()):
            days: Optional[list[int]] = None
            if dow != "*":
                nums: list[int] = []
                for chunk in dow.split(","):
                    if chunk.isdigit():
                        nums.append((int(chunk) - 1) % 7)      # cron 0=Sun -> 0=Mon
                    elif "-" in chunk:
                        a, b = chunk.split("-", 1)
                        if a.isdigit() and b.isdigit():
                            nums.extend((d - 1) % 7 for d in range(int(a), int(b) + 1))
                        else:
                            return [CronTrigger(cron=cron)], f"cron {cron}"
                    else:
                        return [CronTrigger(cron=cron)], f"cron {cron}"
                days = sorted(set(nums))
            at = f"{int(hour):02d}:{int(minute):02d}"
            return [AtTrigger(at=at, days=days)], f"at {at}"
    return [CronTrigger(cron=cron)], f"cron {cron}"


def automation_from_rule(rule: Rule) -> Automation:
    """Migrate one stored v1 rule. Never raises — an un-migratable rule comes back
    disabled with a note, because dropping it silently would be worse."""
    now = utcnow().isoformat()
    base = dict(
        id=rule.id,
        name=_name_from(rule.text),
        source=f"migrated:{rule.source or 'user'}",
        origin_text=rule.text,
        created_at=rule.created_at or now,
        updated_at=now,
    )
    compiled: Optional[CompiledRule] = rule.compiled

    if compiled is None:
        return Automation(
            **base, enabled=False,
            trigger=TriggerSpec(mode="text", text=""),
            rule=RuleSpec(mode="text", text=rule.text),
            notes=[f"did not compile under v1 ({rule.compile_error or 'no compiled body'}) — "
                   "split this into a trigger, a rule and an outcome before enabling it"],
        )

    if compiled.dynamic:
        return Automation(
            **base, enabled=False,
            trigger=TriggerSpec(mode="text", text=""),
            rule=RuleSpec(mode="text", text=rule.text),
            notes=["this was a v1 dynamic rule: one blob holding the trigger, the rule "
                   "and the outcome together. Its whole text is in the rule box. Move "
                   "the 'when to look' wording into the trigger and the 'what to do' "
                   "wording into the outcome, then enable it.",
                   *(compiled.warnings or [])],
        )

    # ── deterministic: a clean, lossless mapping ─────────────────────────────
    trig = compiled.trigger
    notes: list[str] = []
    if isinstance(trig, ScheduleTrigger):
        picked, describe = _trigger_from_cron(trig.cron)
    elif isinstance(trig, SignalTrigger):
        picked = [OnFactTrigger(fact=trig.signal,
                                op=("==" if trig.value is not None else
                                    ("is" if trig.edge == "becomes_true" else "is_not")),
                                becomes=trig.value)]
        describe = f"when {trig.signal} changes"
    elif isinstance(trig, V1Manual):
        picked, describe = [ManualTrigger()], "manually"
        notes.append("v1 recognised no trigger for this rule, so it only ever ran by "
                     "hand — give it a time or a fact to watch.")
    else:
        picked, describe = [ManualTrigger()], "manually"

    outcome = (OutcomeSpec(mode="picked", picked=list(compiled.actions))
               if compiled.actions else None)
    if outcome is None:
        notes.append("v1 compiled no actions for this rule — it would do nothing.")

    return Automation(
        **base,
        enabled=rule.enabled and outcome is not None,
        trigger=TriggerSpec(mode="picked", picked=picked),
        rule=RuleSpec(mode="always"),
        when_true=outcome,
        notes=notes,
    )


def migrate_all(rules: list[Rule]) -> tuple[list[Automation], list[str]]:
    """Migrate every v1 rule. Returns (automations, one summary line each)."""
    out: list[Automation] = []
    lines: list[str] = []
    for r in rules:
        a = automation_from_rule(r)
        out.append(a)
        kind = ("disabled — needs splitting by hand" if not a.enabled
                else f"{a.trigger.picked[0].kind if a.trigger.picked else 'text'} trigger, "
                     f"{len(a.when_true.picked) if a.when_true else 0} action(s)")
        lines.append(f"{r.id}: {kind}")
    return out, lines
