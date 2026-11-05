"""The rule decision: is it true, right now?

One question, one call, one schema:

    {"value": false,
     "explanation": "By end of Sunday the full 18 are due; completed_week_to_date is 15.",
     "facts_used": ["atom.luke.week_to_date", "atom.luke.assignments"],
     "missing": []}

The judge is never asked what to do about it or when to look again. That restraint is
what makes the answer CACHEABLE: a verdict stays good while the facts it named are
unchanged, so an hourly trigger over an unmoved Atom poll costs nothing. In v1 the same
call also produced the schedule and the actions, so its answer could never be reused,
and the only way to control cost was to write "stop checking once he's on track" into
the household's own policy.

`value: null` means UNDECIDED and never fires an outcome. A fact that is missing is not
a "no".
"""
from __future__ import annotations

import json
import logging
import re
from typing import Optional

from . import expr as expr_mod
from .facts import FactSnapshot
from .spec import Automation, Verdict

log = logging.getLogger("warden.rules.judge")

_SYSTEM = (
    "You are Warden's RULE JUDGE for a home parental-control system.\n"
    "You are given ONE rule written in plain English and the current facts. Decide "
    "whether the rule is TRUE right now.\n"
    "\n"
    "You are NOT deciding what to do about it, and NOT deciding when to look again. "
    "Other parts of the system do those. Judge the rule and nothing else.\n"
    "\n"
    "Rules:\n"
    "- Answer from the facts given. Do not assume a value that is not there.\n"
    "- If a fact you need is absent, set value to null and name what was missing. Never "
    "guess, and never treat a missing fact as false — a false verdict takes something "
    "away from a child, so it has to be earned.\n"
    "- Do the rule's own arithmetic. If the rule defines a pace, a fraction or a "
    "threshold, work it out from the numbers in the facts rather than looking for a "
    "precomputed flag. Where the facts offer a convenience field that matches the "
    "rule's definition you may use it, but the rule's wording wins.\n"
    "- NEVER infer whether a date is a school day: look it up in school_calendar.\n"
    "- facts_used must list the keys you actually relied on, as they appear in the "
    "payload (a signal key, or a dotted path such as atom.luke.week_to_date). This list "
    "decides when your answer is re-used and when it is thrown away, so be complete and "
    "do not pad it.\n"
    "- explanation is ONE sentence, naming the numbers you compared.\n"
    "\n"
    'Reply with ONLY this JSON object: {"value": <true|false|null>, "explanation": '
    '"<one sentence>", "facts_used": ["<key>", ...], "missing": ["<key>", ...]}'
)

# Words that mean the rule reads the clock, not just the calendar date. Such a verdict
# cannot be cached across the hour even when every fact is unchanged.
_CLOCK_WORDS = re.compile(
    r"\b(\d{1,2}\s*(?:am|pm)|\d{1,2}:\d{2}|o'clock|hourly|this hour|right now|"
    r"before\s+\d|after\s+\d|until\s+\d|between\s+\d)\b", re.I)


class Judge:
    def __init__(self, ctx) -> None:
        self.ctx = ctx

    def available(self) -> bool:
        return bool(self.ctx.compiler and self.ctx.compiler.has_llm())

    # ── the cache ────────────────────────────────────────────────────────────
    @staticmethod
    def cached(auto: Automation, facts: FactSnapshot) -> Optional[Verdict]:
        """The stored verdict, if the world it depended on has not moved.

        Only a decided verdict is ever re-used: an UNDECIDED one means something was
        missing, and that is worth asking again rather than remembering.
        """
        prev = auto.verdict
        if prev is None or prev.value is None or not prev.fingerprint:
            return None
        time_sensitive = "__hour" in prev.fingerprint
        now_fp = facts.fingerprint(prev.facts_used, time_sensitive=time_sensitive)
        if now_fp != prev.fingerprint:
            return None
        return prev.model_copy(update={"by": "cache", "at": facts.at})

    # ── judging ──────────────────────────────────────────────────────────────
    async def verdict(self, auto: Automation, facts: FactSnapshot,
                      *, allow_cache: bool = True) -> Verdict:
        mode = auto.rule.mode
        if mode == "always":
            return Verdict(value=True, explanation="no condition — this automation "
                                                   "always acts when it fires",
                           at=facts.at, by="always")
        if mode == "picked":
            if auto.rule.expr is None:
                return Verdict(value=None, explanation="no expression set",
                               missing=["<rule.expr>"], at=facts.at, by="expr")
            return expr_mod.evaluate(auto.rule.expr, facts)

        if allow_cache:
            hit = self.cached(auto, facts)
            if hit is not None:
                log.debug("automation %s reused its verdict (facts unchanged)", auto.id)
                return hit
        return await self.judge_text(auto.rule.text, facts, purpose=f"rule:{auto.id}")

    async def judge_text(self, text: str, facts: FactSnapshot,
                         purpose: str = "rule") -> Verdict:
        if not self.available():
            return Verdict(value=None, at=facts.at, by="judge",
                           explanation="no LLM backend (set ANTHROPIC_API_KEY or install "
                                       "the claude CLI), so a written rule cannot be judged",
                           missing=["<llm backend>"])
        payload = {"rule": text, **facts.for_judge()}
        user = json.dumps(payload, indent=2, default=str)
        try:
            data = await self.ctx.compiler.complete_json(
                _SYSTEM, user, model=(self.ctx.settings.judge_model or None),
                purpose=purpose)
        except Exception as e:
            # An unanswerable rule is UNDECIDED, never false. Nothing is taken away
            # because a model call timed out.
            log.warning("judging %s failed: %s", purpose, e)
            return Verdict(value=None, at=facts.at, by="judge",
                           explanation=f"could not judge this rule ({type(e).__name__}: {e})",
                           missing=["<judge failed>"])
        return self._validate(data, text, facts)

    def _validate(self, data: dict, text: str, facts: FactSnapshot) -> Verdict:
        raw = data.get("value")
        value: Optional[bool] = raw if isinstance(raw, bool) else None
        used = [f for f in (data.get("facts_used") or []) if isinstance(f, str)]
        missing = [m for m in (data.get("missing") or []) if isinstance(m, str)]
        explanation = str(data.get("explanation") or "").strip()
        if value is None and not missing:
            missing = ["<undecided, nothing named>"]

        # A judge that named nothing gives us no way to know when its answer goes
        # stale, so the verdict must never be re-used. An empty fingerprint is exactly
        # that signal (see `cached`), and it is worth saying out loud on the card.
        unnamed = value is not None and not used
        time_sensitive = bool(_CLOCK_WORDS.search(text))
        fingerprint = ({} if unnamed
                       else facts.fingerprint(used, time_sensitive=time_sensitive))
        if unnamed:
            explanation = (explanation + " ").strip() + \
                " [named no facts, so this verdict is re-judged every time]"
        return Verdict(value=value, explanation=explanation, facts_used=used,
                       missing=missing, fingerprint=fingerprint, at=facts.at, by="judge")

    # ── the guard ────────────────────────────────────────────────────────────
    async def guard(self, auto: Automation, facts: FactSnapshot) -> Optional[Verdict]:
        """Evaluate the trigger's guard, or None when there isn't one.

        A guard is a different question from the Rule and must stay one: a guard that
        fails means DON'T LOOK, while a Rule that fails means "look, and the answer is
        no" — which runs the when_false outcome. Put "on a school day" in the Rule
        instead of the guard and every non-school day blocks the child.
        """
        spec = auto.trigger
        if spec.guard is not None:
            return expr_mod.evaluate(spec.guard, facts)
        if spec.guard_text.strip():
            return await self.judge_text(spec.guard_text, facts, purpose=f"guard:{auto.id}")
        return None
