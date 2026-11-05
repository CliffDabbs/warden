""""Describe it" — one sentence in, a DRAFT automation out, for a person to check.

This is the only place the model writes an automation rather than running one. It
never saves: it fills the three boxes in the builder and the person saves what they
see. A wrong split is therefore visible and editable, not something that quietly
happens at 4pm.

The split is the interesting part, and it is mostly one question: of everything in the
sentence, what belongs in the TRIGGER (when to look), what in the RULE (what must be
true) and what in the OUTCOME (what that causes)?

With no LLM backend this still works for the plain cases: the built-in parser
(compiler.compile_fallback) handles "at 8pm block YouTube for the kids", and
`from_parsed` turns its output into the same shape. First-boot seeding uses the same
path, so a fresh install needs no model to get its starter rules.
"""
from __future__ import annotations

import json
import logging
from typing import Optional
from uuid import uuid4

from ...models import utcnow
from ..schema import CompiledRule, ScheduleTrigger, SignalTrigger
from . import catalog as catalog_mod
from .spec import (
    AtTrigger, Automation, CronTrigger, ManualTrigger, OnFactTrigger, OutcomeSpec,
    RuleSpec, TriggerSpec,
)

log = logging.getLogger("warden.rules.describe")

_SYSTEM = (
    "You split ONE household instruction into the three parts of a Warden automation. "
    "You are drafting for a person to check and edit — you are not running anything.\n"
    "\n"
    "THE THREE PARTS\n"
    "  trigger — WHEN to look. A time, a repeat, or a fact changing.\n"
    "  rule    — WHAT MUST BE TRUE at that moment. Judged separately, answers "
    "true/false/undecided.\n"
    "  outcome — WHAT THAT CAUSES. when_true, and when_false if the instruction "
    "implies an opposite.\n"
    "\n"
    "THE JUDGEMENT THAT MATTERS: guard or rule?\n"
    "A condition that means \"don't even look\" is a GUARD on the trigger "
    "(trigger.guard_text). A condition whose being false should cause the OPPOSITE "
    "action belongs in the rule.\n"
    "  \"on school days, check at 4pm whether he is on track; if so unblock, if not "
    "block\" -> guard_text \"it is a school day\", rule \"he is on track\".\n"
    "Getting this wrong is the classic mistake: put \"it is a school day\" in the rule "
    "and every weekend answers false and blocks the child all holiday.\n"
    "\n"
    "PICKED OR WRITTEN — choose per part\n"
    "- trigger: if the timing is plain clock work, use mode \"picked\" with entries "
    'like {"kind":"at","at":"20:00","days":[0,1,2,3,4]} (days 0=Mon..6=Sun, omit for '
    'every day), {"kind":"every","minutes":60,"after":"16:00","before":"19:00"}, '
    '{"kind":"on_fact","fact":"<fact key>"}. If the timing needs judgement each day '
    '(school days, "until he is finished"), use mode "text" and write it out.\n'
    "- rule: mode \"always\" when the instruction has NO condition at all (a plain "
    "\"at 8pm, block everything\"). Otherwise mode \"text\" with the condition in the "
    "person's own words, including any arithmetic it defines.\n"
    "- outcome: if it names concrete switches, use mode \"picked\". Prefer a selector "
    'that resolves live: {"kind":"set","state":"blocked","groups":["kids","tv"]} for a '
    'whole group, {"kind":"set","state":"allowed","category":"streaming","groups":'
    '["kids"]} for a category, {"kind":"set","state":"blocked","service":"youtube",'
    '"device_of":"luke"} for one person\'s devices. A whole-house service is '
    '{"kind":"set_host_service","service":"<id>","running":false}. If the outcome '
    'needs wording to be faithful, use mode "text" and keep the person\'s sentence.\n'
    "\n"
    "RULES\n"
    "- Name ONLY facts, groups, services, categories, devices and people from the "
    "vocabulary below.\n"
    "- Do not invent a condition the instruction does not state, and do not drop one "
    "it does.\n"
    "- Split the sentence; do not rewrite what it means. Keep the person's own wording "
    "in any text part.\n"
    "- If the instruction only ever opens a gate and never closes it, say so in notes "
    "— that is the mistake people make most often.\n"
    "- Put anything you were unsure about in notes, one short sentence each.\n"
    "\n"
    "Reply with ONLY this JSON object:\n"
    '{"name": "<3-5 words>",\n'
    ' "trigger": {"mode":"picked|text", "text":"", "picked":[], "guard_text":""},\n'
    ' "rule": {"mode":"always|text", "text":""},\n'
    ' "when_true": {"mode":"picked|text", "text":"", "picked":[]} or null,\n'
    ' "when_false": {"mode":"picked|text", "text":"", "picked":[]} or null,\n'
    ' "notes": ["..."]}'
)


class Describer:
    def __init__(self, ctx) -> None:
        self.ctx = ctx

    def available(self) -> bool:
        return bool(self.ctx.compiler and self.ctx.compiler.has_llm())

    async def describe(self, text: str, facts=None,
                       automation_id: Optional[str] = None) -> Automation:
        """Draft an automation from one sentence. Never raises; always returns
        something the builder can show, even if only the sentence itself."""
        aid = automation_id or uuid4().hex[:8]
        text = (text or "").strip()
        if not text:
            return self._blank(aid, text, ["nothing to split — write an instruction first"])
        if self.available():
            try:
                return await self._split_llm(aid, text, facts)
            except Exception as e:
                log.warning("splitting %r failed: %s", text[:60], e)
                return self._fallback(aid, text,
                                      f"the model could not split this ({type(e).__name__}: {e})")
        return self._fallback(aid, text, "no LLM backend, so this was split by the "
                                         "built-in parser")

    # ── the model path ───────────────────────────────────────────────────────
    async def _split_llm(self, aid: str, text: str, facts) -> Automation:
        cat = catalog_mod.build(self.ctx, facts)
        user = (f"INSTRUCTION:\n{text}\n\nVOCABULARY:\n"
                f"{catalog_mod.prompt_reference(cat)}")
        data = await self.ctx.compiler.complete_json(
            _SYSTEM, user, model=(self.ctx.settings.llm_model or None),
            purpose="describe")
        return self._validate(aid, text, data)

    def _validate(self, aid: str, text: str, data: dict) -> Automation:
        notes = [str(n) for n in (data.get("notes") or []) if str(n).strip()][:6]
        payload = {
            "id": aid,
            "name": str(data.get("name") or "").strip()[:60] or _name_of(text),
            "enabled": False,          # a draft is never live until someone saves it
            "trigger": data.get("trigger") or {"mode": "text", "text": ""},
            "rule": data.get("rule") or {"mode": "always"},
            "when_true": data.get("when_true") or None,
            "when_false": data.get("when_false") or None,
            "origin_text": text,
            "source": "draft",
            "notes": notes,
            "created_at": utcnow().isoformat(),
        }
        try:
            auto = Automation.model_validate(payload)
        except Exception as e:
            # The shape came back wrong. Keep the person's sentence rather than losing
            # it, and say plainly that the split failed.
            log.warning("the split did not validate: %s", e)
            return self._fallback(aid, text, f"the split came back in the wrong shape ({e})")
        return self._sanity(auto)

    @staticmethod
    def _sanity(auto: Automation) -> Automation:
        """Notes for the shapes that are legal but usually not what was meant."""
        notes = list(auto.notes)
        trig, rule = auto.trigger, auto.rule
        if trig.mode == "picked" and not trig.picked:
            notes.append("no trigger was picked, so nothing would ever fire this — "
                         "add a time or a fact to watch.")
        if trig.mode == "text" and not trig.text.strip():
            notes.append("the trigger is empty, so nothing would ever fire this.")
        if rule.mode == "text" and not rule.text.strip():
            notes.append("the rule is empty — set it to 'always' if there is no "
                         "condition.")
        if auto.when_true is None and auto.when_false is None:
            notes.append("no outcome was drafted, so this would decide something and "
                         "then do nothing.")
        elif auto.when_false is None and rule.mode != "always":
            notes.append("there is no 'otherwise' outcome. This only ever acts when the "
                         "rule is true, so whatever it opens stays open when the answer "
                         "turns false — add one if you meant it to close again.")
        auto.notes = list(dict.fromkeys(notes))[:8]
        return auto

    # ── the no-model path ────────────────────────────────────────────────────
    def _fallback(self, aid: str, text: str, why: str) -> Automation:
        """The built-in parser, reshaped. Handles the plain clock cases."""
        try:
            compiled = self.ctx.compiler.compile_fallback(text)
        except Exception as e:
            return self._blank(aid, text, [why, f"the built-in parser could not read it "
                                                f"either ({e}) — fill the three boxes by hand"])
        if compiled.dynamic or not compiled.actions:
            return self._blank(aid, text,
                               [why,
                                "this needs judgement the built-in parser cannot do, so "
                                "the whole sentence is in the rule box — move the timing "
                                "into the trigger and the action into the outcome"])
        auto = from_parsed(aid, text, compiled)
        auto.notes = [why, *auto.notes, *(compiled.warnings or [])][:8]
        return self._sanity(auto)

    @staticmethod
    def _blank(aid: str, text: str, notes: list[str]) -> Automation:
        """Everything in the rule box, nothing invented. The honest failure."""
        return Automation(
            id=aid, name=_name_of(text), enabled=False, source="draft",
            origin_text=text,
            trigger=TriggerSpec(mode="text", text=""),
            rule=RuleSpec(mode="text", text=text) if text else RuleSpec(mode="always"),
            when_true=OutcomeSpec(mode="text", text=""),
            notes=notes,
            created_at=utcnow().isoformat(),
        )


def _name_of(text: str, limit: int = 48) -> str:
    one = " ".join((text or "").split())
    if not one:
        return "New automation"
    return one[:limit].rstrip(" ,.;") + ("…" if len(one) > limit else "")


def _trigger_from_cron(cron: str) -> list:
    """`M H * * DOW` becomes an `at`; anything else keeps the raw cron."""
    parts = (cron or "").split()
    if len(parts) == 5:
        minute, hour, dom, month, dow = parts
        if dom == "*" and month == "*" and minute.isdigit() and hour.isdigit():
            days: Optional[list[int]] = None
            if dow != "*":
                nums: list[int] = []
                for chunk in dow.split(","):
                    if chunk.isdigit():
                        nums.append((int(chunk) - 1) % 7)      # cron 0=Sun -> 0=Mon
                    elif "-" in chunk and all(p.isdigit() for p in chunk.split("-", 1)):
                        a, b = (int(p) for p in chunk.split("-", 1))
                        nums.extend((d - 1) % 7 for d in range(a, b + 1))
                    else:
                        return [CronTrigger(cron=cron)]
                days = sorted(set(nums))
            return [AtTrigger(at=f"{int(hour):02d}:{int(minute):02d}", days=days)]
    return [CronTrigger(cron=cron)]


def from_parsed(aid: str, text: str, compiled: CompiledRule) -> Automation:
    """A parsed sentence (one trigger, concrete actions, no condition) as a draft."""
    trig = compiled.trigger
    notes: list[str] = []
    if isinstance(trig, ScheduleTrigger):
        picked = _trigger_from_cron(trig.cron)
    elif isinstance(trig, SignalTrigger):
        picked = [OnFactTrigger(fact=trig.signal,
                                op=("==" if trig.value is not None else
                                    ("is" if trig.edge == "becomes_true" else "is_not")),
                                becomes=trig.value)]
    else:
        picked = [ManualTrigger()]
        notes.append("no time or fact was recognised, so this only runs by hand — "
                     "give it a trigger.")
    return Automation(
        id=aid, name=_name_of(text), enabled=False, source="draft", origin_text=text,
        trigger=TriggerSpec(mode="picked", picked=picked),
        rule=RuleSpec(mode="always"),
        when_true=OutcomeSpec(mode="picked", picked=list(compiled.actions)),
        notes=notes,
        created_at=utcnow().isoformat(),
    )
