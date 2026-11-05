"""Expression evaluation — the `picked` Rule and the `picked` guard, in code.

Three-valued: TRUE, FALSE, or UNDECIDED (a fact the snapshot doesn't have). Undecided
propagates and never fires an outcome. Two-valued logic here would mean a scraper being
down reads as "not on track", which blocks a child for a reason that has nothing to do
with him — the exact failure mode this rework is meant to remove.

    all : any FALSE -> FALSE. else any UNDECIDED -> UNDECIDED. else TRUE.
    any : any TRUE  -> TRUE.  else any UNDECIDED -> UNDECIDED. else FALSE.
    not : inverts TRUE/FALSE; UNDECIDED stays UNDECIDED.

Pure: takes an Expr and a FactSnapshot, touches nothing, returns a Verdict. That is
what makes "Test rule" safe to press and the whole thing testable without a model.
"""
from __future__ import annotations

from datetime import time
from typing import Any, Optional

from .facts import FactSnapshot
from .spec import (
    AllOf, AnyOf, Expr, FactTest, NotOf, TimeTest, Verdict, WeekdayTest,
)


def _hhmm(s: str) -> Optional[time]:
    try:
        hh, mm = str(s).split(":")
        return time(int(hh), int(mm))
    except (ValueError, AttributeError):
        return None


def _compare(value: Any, op: str, target: Any) -> Optional[bool]:
    """Apply one comparator. None = can't be judged (wrong types), never an exception."""
    try:
        if op == "is":
            return bool(value)
        if op == "is_not":
            return not bool(value)
        if op == "==":
            return value == target
        if op == "!=":
            return value != target
        if op == "in":
            return value in target if isinstance(target, (list, tuple, set, str)) else None
        if op in (">", ">=", "<", "<="):
            a, b = float(value), float(target)
            return {">" : a > b, ">=": a >= b, "<" : a < b, "<=": a <= b}[op]
    except (TypeError, ValueError):
        return None
    return None


class _Eval:
    """Accumulates the explanation and the facts touched while walking the tree."""

    def __init__(self, facts: FactSnapshot) -> None:
        self.facts = facts
        self.used: list[str] = []
        self.missing: list[str] = []

    def run(self, expr: Expr, depth: int = 0) -> tuple[Optional[bool], str]:
        pad = "  " * depth
        if isinstance(expr, FactTest):
            return self._fact(expr, pad)
        if isinstance(expr, TimeTest):
            return self._time(expr, pad)
        if isinstance(expr, WeekdayTest):
            return self._weekday(expr, pad)
        if isinstance(expr, (AllOf, AnyOf)):
            return self._group(expr, pad, depth)
        if isinstance(expr, NotOf):
            inner, line = self.run(expr.of, depth + 1)
            value = None if inner is None else (not inner)
            return value, f"{pad}not -> {_label(value)}\n{line}"
        return None, f"{pad}(unknown test) -> undecided"

    def _fact(self, t: FactTest, pad: str) -> tuple[Optional[bool], str]:
        found, value = self.facts.fact_value(t.fact)
        self.used.append(t.fact)
        if t.op == "present":
            return found, f"{pad}{t.fact} present -> {_label(found)}"
        if t.op == "missing":
            return (not found), f"{pad}{t.fact} missing -> {_label(not found)}"
        if not found:
            self.missing.append(t.fact)
            return None, f"{pad}{t.fact} -> UNDECIDED (no such fact)"
        result = _compare(value, t.op, t.value)
        if result is None:
            self.missing.append(t.fact)
            shown = f"{t.fact} {t.op} {t.value!r}"
            return None, f"{pad}{shown} -> UNDECIDED (saw {value!r})"
        target = "" if t.op in ("is", "is_not") else f" {t.value!r}"
        return result, f"{pad}{t.fact} {t.op}{target} -> {_label(result)} (is {value!r})"

    def _time(self, t: TimeTest, pad: str) -> tuple[Optional[bool], str]:
        now = _hhmm(self.facts.clock["time"])
        if now is None:
            return None, f"{pad}time -> UNDECIDED"
        ok = True
        after, before = _hhmm(t.after) if t.after else None, _hhmm(t.before) if t.before else None
        if after is not None and before is not None and after > before:
            # a window that wraps midnight ("after 22:00, before 06:00")
            ok = now >= after or now <= before
        else:
            if after is not None and now < after:
                ok = False
            if before is not None and now > before:
                ok = False
        span = " ".join(x for x in (f"after {t.after}" if t.after else "",
                                    f"before {t.before}" if t.before else "") if x)
        return ok, f"{pad}time {span} -> {_label(ok)} (now {self.facts.clock['time']})"

    def _weekday(self, t: WeekdayTest, pad: str) -> tuple[Optional[bool], str]:
        idx = self.facts.clock["weekday_index_mon0"]
        ok = idx in (t.days or [])
        return ok, (f"{pad}weekday in {t.days} -> {_label(ok)} "
                    f"({self.facts.clock['weekday']})")

    def _group(self, g, pad: str, depth: int) -> tuple[Optional[bool], str]:
        want_all = isinstance(g, AllOf)
        lines, results = [], []
        for child in g.of:
            value, line = self.run(child, depth + 1)
            results.append(value)
            lines.append(line)
        if not results:
            # An empty `all` is vacuously true; an empty `any` has nothing to satisfy it.
            value = True if want_all else False
        elif want_all:
            value = False if False in results else (None if None in results else True)
        else:
            value = True if True in results else (None if None in results else False)
        head = f"{pad}{'all' if want_all else 'any'} -> {_label(value)}"
        return value, "\n".join([head, *lines])


def _label(v: Optional[bool]) -> str:
    return "UNDECIDED" if v is None else ("TRUE" if v else "FALSE")


def evaluate(expr: Expr, facts: FactSnapshot) -> Verdict:
    """Evaluate a picked expression into a Verdict, with the tree as its explanation."""
    ev = _Eval(facts)
    value, explanation = ev.run(expr)
    used = list(dict.fromkeys(ev.used))
    return Verdict(
        value=value,
        explanation=explanation,
        facts_used=used,
        missing=list(dict.fromkeys(ev.missing)),
        fingerprint=facts.fingerprint(used, time_sensitive=_reads_clock(expr)),
        at=facts.at,
        by="expr",
    )


def _reads_clock(expr: Expr) -> bool:
    """Does this expression depend on the time of day (not just the date)?

    A verdict over unchanged facts cannot change during a day — unless the rule reads
    the clock, in which case its cache must expire hourly. See FactSnapshot.fingerprint.
    """
    if isinstance(expr, TimeTest):
        return True
    if isinstance(expr, FactTest):
        return expr.fact.startswith("clock.")
    if isinstance(expr, NotOf):
        return _reads_clock(expr.of)
    if isinstance(expr, (AllOf, AnyOf)):
        return any(_reads_clock(c) for c in expr.of)
    return False


def facts_referenced(expr: Optional[Expr]) -> list[str]:
    """Every fact key an expression mentions — the watch list for a picked rule."""
    if expr is None:
        return []
    if isinstance(expr, FactTest):
        return [expr.fact]
    if isinstance(expr, NotOf):
        return facts_referenced(expr.of)
    if isinstance(expr, (AllOf, AnyOf)):
        out: list[str] = []
        for c in expr.of:
            out.extend(facts_referenced(c))
        return list(dict.fromkeys(out))
    return []
