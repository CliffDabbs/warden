"""Warden's rules — Trigger → Rule → Outcome, each decided separately at runtime.

This is the only rules engine (the older one-prompt engine is gone; see
`docs/rules-rework-PLAN.md` for why). Each question is its own call with its own
schema:

    trigger  -> planner.py   Plan     {next_at, watch, why}
    rule     -> judge.py     Verdict  {value, explanation, facts_used, missing}
    outcome  -> outcomes.py  Resolution {actions, reason}

Any part can instead be *picked* from a menu (a cron time, an expression, a selector),
and a picked part runs in code with no model at all.

(The folder is still called `v2` for historical reasons only — there is no v1 any more.)
"""
