"""The Automation spec and the three decision records.

An Automation is three separately-owned parts plus bookkeeping:

    trigger : when to look        -> produces a Plan
    rule    : is it true now      -> produces a Verdict
    outcome : what that causes    -> produces a Resolution

Each part is either `text` (plain English, judged by the model at runtime) or `picked`
(structured, evaluated in code). The two are interchangeable per part, so an automation
can have a picked cron trigger and a written outcome, or any other mix.

These types are persisted as JSON in the `automations` table, so keep them
round-trippable. The Action union is imported unchanged from v1's schema — what an
automation can actually *do* is not changing in this rework.
"""
from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal, Optional, Union

from pydantic import BaseModel, Field

from ...models import ServiceState, utcnow
from ..schema import (
    Action, AddRuleAction, RemoveRuleAction, SetClientAction, SetClientServiceAction,
    SetGroupAction, SetHostServiceAction, SetProtectionAction, SetServiceAction,
)

# ─────────────────────────────────────────────────────────────────────────────
# Expressions — the `picked` form of a Rule, and of a trigger's guard.
#
# Three-valued on purpose: a leaf whose fact is missing is UNDECIDED, not false.
# Collapsing "I don't know" into "no" is how a child gets blocked because a scraper
# was down, which is the failure this whole rework exists to make impossible.
# ─────────────────────────────────────────────────────────────────────────────
Comparator = Literal["is", "is_not", "==", "!=", "<", "<=", ">", ">=", "in",
                     "present", "missing"]


class FactTest(BaseModel):
    kind: Literal["fact"] = "fact"
    fact: str                                  # signal key, or a dotted path into a source
    op: Comparator = "is"
    value: Any = None


class TimeTest(BaseModel):
    kind: Literal["time"] = "time"
    after: Optional[str] = None                # "HH:MM" local
    before: Optional[str] = None


class WeekdayTest(BaseModel):
    kind: Literal["weekday"] = "weekday"
    days: list[int] = Field(default_factory=list)   # 0=Mon .. 6=Sun


class AllOf(BaseModel):
    kind: Literal["all"] = "all"
    of: list["Expr"] = Field(default_factory=list)


class AnyOf(BaseModel):
    kind: Literal["any"] = "any"
    of: list["Expr"] = Field(default_factory=list)


class NotOf(BaseModel):
    kind: Literal["not"] = "not"
    of: "Expr"


Expr = Annotated[
    Union[FactTest, TimeTest, WeekdayTest, AllOf, AnyOf, NotOf],
    Field(discriminator="kind"),
]

AllOf.model_rebuild()
AnyOf.model_rebuild()
NotOf.model_rebuild()


# ─────────────────────────────────────────────────────────────────────────────
# Triggers — the `picked` forms. A text trigger is planned by the model instead.
# ─────────────────────────────────────────────────────────────────────────────
class AtTrigger(BaseModel):
    """A clock time, optionally only on some days. The common case."""
    kind: Literal["at"] = "at"
    at: str                                    # "HH:MM"
    days: Optional[list[int]] = None           # 0=Mon..6=Sun; None = every day


class CronTrigger(BaseModel):
    """Raw 5-field cron — the escape hatch for a shape `at` can't express."""
    kind: Literal["cron"] = "cron"
    cron: str


class EveryTrigger(BaseModel):
    kind: Literal["every"] = "every"
    minutes: int = 60
    after: Optional[str] = None                # window start "HH:MM"
    before: Optional[str] = None               # window end
    days: Optional[list[int]] = None


class OnFactTrigger(BaseModel):
    """Fire when a signal moves. `becomes` None = any change at all."""
    kind: Literal["on_fact"] = "on_fact"
    fact: str
    op: Comparator = "present"                 # "present" = any change
    becomes: Any = None


class ManualTrigger(BaseModel):
    kind: Literal["manual"] = "manual"


PickedTrigger = Annotated[
    Union[AtTrigger, CronTrigger, EveryTrigger, OnFactTrigger, ManualTrigger],
    Field(discriminator="kind"),
]

# Which picked kinds are "the parent's own arrangement" (a scheduled reset) rather than
# "automation reacting to an event". Decides the default hold policy — see Automation.
_TIME_KINDS = {"at", "cron", "every", "manual"}


class TriggerSpec(BaseModel):
    mode: Literal["text", "picked"] = "text"
    text: str = ""                             # mode=text: the English
    picked: list[PickedTrigger] = Field(default_factory=list)
    # The guard: "don't look", as distinct from the Rule's "look, and the answer is no".
    # Same two forms as everything else.
    guard_text: str = ""
    guard: Optional[Expr] = None
    # Whether to act every firing or only when the verdict moves. None = default by kind
    # (time triggers always act — the writes are idempotent; fact triggers act on change,
    # so a 21:00 data wobble can't re-open what the 20:00 automation just closed).
    act: Optional[Literal["always", "on_change"]] = None

    def act_mode(self) -> str:
        if self.act:
            return self.act
        if self.mode == "picked":
            kinds = {t.kind for t in self.picked}
            return "always" if kinds and kinds <= _TIME_KINDS else "on_change"
        return "on_change"          # a written trigger usually includes a data clause

    def has_guard(self) -> bool:
        return bool(self.guard is not None or self.guard_text.strip())

    def watch_picked(self) -> list[str]:
        return [t.fact for t in self.picked if isinstance(t, OnFactTrigger)]


# ─────────────────────────────────────────────────────────────────────────────
# Rules
# ─────────────────────────────────────────────────────────────────────────────
class RuleSpec(BaseModel):
    """`always` is a real and common case: seed-1 ("at 8pm, block everything") has a
    trigger and an outcome and nothing to decide."""
    mode: Literal["always", "text", "picked"] = "always"
    text: str = ""
    expr: Optional[Expr] = None


# ─────────────────────────────────────────────────────────────────────────────
# Outcomes
# ─────────────────────────────────────────────────────────────────────────────
class SetSelector(BaseModel):
    """"Do X to Y", where Y resolves at FIRE time, not at save time.

    `set_group` already resolves a group's service list when it runs; this generalises
    that to categories and to a person's own devices. It is the difference between
    fb63ac4f (eight frozen `set_service` actions that will silently miss the next
    service added to config) and `{set: allowed, category: streaming}`, which cannot.
    """
    kind: Literal["set"] = "set"
    state: ServiceState
    groups: list[str] = Field(default_factory=list)   # empty = every group that has it
    service: Optional[str] = None                     # one service id
    category: Optional[str] = None                    # ServiceConfig.category
    client: Optional[str] = None                      # one AdGuard client by name
    device_of: Optional[str] = None                   # subject id -> their devices


# A picked outcome is a list of selectors and/or literal actions, freely mixed. The
# literal actions are what a migrated v1 rule brings with it: faithful, and the person
# can swap one for a selector in the builder later.
PickedOutcomeItem = Annotated[
    Union[
        SetSelector,
        SetServiceAction, SetGroupAction, SetClientAction, SetClientServiceAction,
        SetProtectionAction, AddRuleAction, RemoveRuleAction, SetHostServiceAction,
    ],
    Field(discriminator="kind"),
]


class OutcomeSpec(BaseModel):
    mode: Literal["text", "picked"] = "text"
    text: str = ""
    picked: list[PickedOutcomeItem] = Field(default_factory=list)

    def is_empty(self) -> bool:
        return not (self.text.strip() if self.mode == "text" else self.picked)


# ─────────────────────────────────────────────────────────────────────────────
# Decision records — one per part, each from its own call
# ─────────────────────────────────────────────────────────────────────────────
class Plan(BaseModel):
    """What the trigger decided: when to look next, and what should wake it."""
    next_at: Optional[datetime] = None         # UTC
    watch: list[str] = Field(default_factory=list)   # signal keys
    why: str = ""
    note: str = ""                             # clamps, fallbacks — shown on the card
    at: datetime = Field(default_factory=utcnow)
    by: str = "planner"                        # planner | picked | none


class Verdict(BaseModel):
    """What the rule decided. `value` None means UNDECIDED, which never fires an
    outcome — a missing fact must not read as "no"."""
    value: Optional[bool] = None
    explanation: str = ""
    facts_used: list[str] = Field(default_factory=list)
    missing: list[str] = Field(default_factory=list)
    # Value of each fact at judge time. The verdict stays usable while this still
    # matches the world — that is the whole cost saving, and it is why the judge is
    # never asked anything else in the same call.
    fingerprint: dict[str, str] = Field(default_factory=dict)
    at: datetime = Field(default_factory=utcnow)
    by: str = "judge"                          # judge | expr | always | cache


class Resolution(BaseModel):
    """What the outcome resolved to, for this firing only."""
    actions: list[Action] = Field(default_factory=list)
    reason: str = ""
    error: str = ""
    at: datetime = Field(default_factory=utcnow)
    by: str = "resolver"                       # resolver | picked


class ActionResult(BaseModel):
    action: dict[str, Any] = Field(default_factory=dict)
    status: str = ""                           # applied | already | spared | error
    detail: str = ""


# Every way an evaluation can end. Each one is recorded, so "why didn't it fire?"
# always names which of the three parts stopped it.
Status = Literal[
    "acted", "noop", "would_act",              # got to the end
    "guarded", "guard_undecided",              # the trigger said don't look
    "refused", "undecided",                    # the rule couldn't or shouldn't answer
    "unchanged", "no_branch",                  # nothing to do with the answer
    "unresolved", "error", "disabled",
]


class Evaluation(BaseModel):
    """One firing, start to finish. Persisted; this is what the card reads."""
    automation_id: str
    at: datetime = Field(default_factory=utcnow)
    fired_by: str = ""                 # time | fact:<key> | manual | startup | asked:<subject>
    status: str = ""
    detail: str = ""
    mode: str = "on"                           # on | dry (a Test, applied nothing)
    applied: bool = False                      # False in shadow, and on every early exit
    guard: Optional[Verdict] = None
    verdict: Optional[Verdict] = None
    branch: str = ""                           # when_true | when_false | ""
    outcome_text: str = ""
    resolution: Optional[Resolution] = None
    results: list[ActionResult] = Field(default_factory=list)
    plan: Optional[Plan] = None
    waited_for: list[str] = Field(default_factory=list)

    def ok(self) -> bool:
        return self.status not in ("error", "unresolved", "refused")


# ─────────────────────────────────────────────────────────────────────────────
# The automation
# ─────────────────────────────────────────────────────────────────────────────
class Automation(BaseModel):
    id: str
    name: str = ""
    enabled: bool = True
    trigger: TriggerSpec = Field(default_factory=TriggerSpec)
    rule: RuleSpec = Field(default_factory=RuleSpec)
    when_true: Optional[OutcomeSpec] = None
    when_false: Optional[OutcomeSpec] = None
    # None = derive from the trigger kind: a scheduled write IS the reset a manual hold
    # waits for; automation reacting to an event must not undo a parent's hand.
    holds: Optional[Literal["reset", "respect"]] = None
    source: str = "user"                       # user | seed | migrated:<rule id>
    origin_text: str = ""                      # the sentence it was written from
    notes: list[str] = Field(default_factory=list)
    created_at: Optional[str] = None
    updated_at: Optional[str] = None

    # ── latest decisions (persisted alongside, updated independently) ─────────
    plan: Optional[Plan] = None
    verdict: Optional[Verdict] = None
    last_acted_value: Optional[bool] = None    # the verdict we last acted on
    last_acted_at: Optional[datetime] = None
    last_status: str = ""
    last_detail: str = ""
    last_evaluated_at: Optional[datetime] = None

    def hold_policy(self) -> str:
        if self.holds:
            return self.holds
        return "reset" if self.trigger.act_mode() == "always" else "respect"

    def outcome_for(self, value: bool) -> Optional[OutcomeSpec]:
        spec = self.when_true if value else self.when_false
        return spec if (spec is not None and not spec.is_empty()) else None

    def uses_model(self) -> bool:
        """Does any part of this automation need an LLM backend to run at all?"""
        return bool(
            self.trigger.mode == "text"
            or self.trigger.guard_text.strip()
            or self.rule.mode == "text"
            or (self.when_true and self.when_true.mode == "text")
            or (self.when_false and self.when_false.mode == "text")
        )
