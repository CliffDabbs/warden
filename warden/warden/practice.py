"""Number handwriting practice — generate a number, judge the digits drawn for it.

Luke reverses 2, 3, 5 and 7. This module is the part that can tell. It holds three
things that belong together and nowhere else:

  * **the glyphs** — each digit as a skeleton stroke path in a unit box. One source
    of truth: the matcher rasterises them to judge a drawing, and the browser draws
    the very same points as the "this is how it goes" guide after a miss. A guide
    that disagreed with the judge would be worse than no guide at all.
  * **the judge** — normalise what was drawn, then ask one question: is this nearer
    the expected digit's glyph, or nearer that glyph held up to a mirror? Nearer the
    mirror means it was written back to front, which is the whole point of the page.
  * **the numbers** — a random 3-4 digit number carrying at least two of 2/3/5/7, and
    its name in British English, because the prompt is words and the answer is digits.

## Two judges, each asked only what it is good at

| | which way round is it? | which digit is it? |
|---|---|---|
| shape matcher | **6/6** — always decides this | 3/6 — recorded, decides nothing |
| Claude vision | 5/6 — recorded, decides nothing | **6/6** — decides this |

Those are the first six real drawings, and the split is drawn from them rather than
from taste. Comparing a drawing against `5` and `mirror(5)` is a *controlled*
comparison: both candidates carry the same mismatch between a skeleton template and a
seven-year-old with a mouse, so the mismatch cancels and what is left is the thing
being measured. Ranking that same drawing against all twenty templates is not
controlled, and it duly called a good 7 a 9 and a good 5 a 6.

So the matcher owns facing — offline, deterministic, ~2ms, the same answer every time
— and Claude owns identity. **Claude cannot overturn the facing.** An earlier version
let it, and it read a mirrored 7 as upright: the page told a child his backwards 7 was
fine, and nothing in the record showed why, because the record then kept only the
final answer. Both readings are now stored side by side and neither is overwritten.

With no LLM backend the page still checks which way round every digit faces; what it
loses is the check that the digit is the right one at all.
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import logging
import math
import random
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Optional, Sequence

log = logging.getLogger("warden.practice")

Point = tuple[float, float]
Stroke = list[Point]

# The digits this page exists for — the ones Luke turns round. A number is built to
# carry at least two of them, so most boxes are a rep on something that needs the work.
TARGET_DIGITS = (2, 3, 5, 7)


# ── the glyphs ───────────────────────────────────────────────────────────────
# Coordinates live in a box where y=0 is the top, y=1 the baseline, and x grows
# rightwards from 0. Height is always 1; width is whatever that digit naturally is
# (a "1" is thin, a "0" is not) — the matcher scales by HEIGHT alone, so those
# natural widths survive normalisation and help tell the digits apart.

def _arc(cx: float, cy: float, rx: float, ry: float,
         a0: float, a1: float, steps: int = 20) -> Stroke:
    """Points along an ellipse arc. Angles in degrees, 0 = top, positive = clockwise.

    Written this way because that is how the digits are taught: "start at the top and
    go round" is an angle of 0 and a positive sweep, and a 6's loop — which goes the
    other way — is simply a negative one.
    """
    out: Stroke = []
    for i in range(steps + 1):
        a = math.radians(a0 + (a1 - a0) * i / steps)
        out.append((cx + rx * math.sin(a), cy - ry * math.cos(a)))
    return out


@dataclass(frozen=True)
class Variant:
    """One accepted way of forming a digit (a 7 with or without its crossbar)."""
    name: str
    strokes: list[Stroke]


# Each digit maps to the ways it is legitimately written. The FIRST variant is the
# one taught back as the guide; the rest exist only so an equally correct hand does
# not read as a miss.
GLYPHS: dict[int, list[Variant]] = {
    0: [Variant("oval", [_arc(0.30, 0.50, 0.28, 0.48, 0, -360, 28)])],
    1: [
        Variant("flag", [[(0.03, 0.26), (0.20, 0.02), (0.20, 1.00)]]),
        Variant("stick", [[(0.12, 0.02), (0.12, 1.00)]]),
    ],
    2: [Variant("curl", [
        _arc(0.31, 0.26, 0.27, 0.24, -120, 115, 16)
        + [(0.42, 0.52), (0.28, 0.70), (0.13, 0.86), (0.05, 0.97), (0.60, 0.97)]
    ])],
    3: [Variant("bowls", [
        _arc(0.28, 0.26, 0.24, 0.24, -60, 150, 16)
        + _arc(0.28, 0.72, 0.28, 0.26, 30, 215, 16)
    ])],
    4: [Variant("open", [
        [(0.44, 0.02), (0.24, 0.34), (0.03, 0.66), (0.63, 0.66)],
        [(0.44, 0.02), (0.44, 1.00)],
    ])],
    5: [Variant("flag-last", [
        [(0.12, 0.03), (0.10, 0.26), (0.09, 0.44)]
        + _arc(0.31, 0.70, 0.27, 0.28, -48, 200, 16),
        [(0.12, 0.03), (0.35, 0.03), (0.58, 0.03)],
    ])],
    6: [Variant("loop", [
        [(0.56, 0.04), (0.40, 0.12), (0.24, 0.29), (0.13, 0.48), (0.07, 0.68)]
        + _arc(0.32, 0.70, 0.26, 0.28, -92, -350, 18)
    ])],
    7: [
        Variant("plain", [[(0.04, 0.04), (0.33, 0.04), (0.62, 0.04),
                           (0.49, 0.36), (0.36, 0.67), (0.22, 0.98)]]),
        Variant("crossed", [[(0.04, 0.04), (0.33, 0.04), (0.62, 0.04),
                             (0.49, 0.36), (0.36, 0.67), (0.22, 0.98)],
                            [(0.13, 0.52), (0.45, 0.46)]]),
    ],
    8: [Variant("two-loops", [
        _arc(0.31, 0.26, 0.23, 0.24, 0, -360, 18)
        + _arc(0.31, 0.74, 0.27, 0.26, 0, 360, 18)
    ])],
    9: [Variant("loop-tail", [
        _arc(0.34, 0.28, 0.25, 0.26, 0, -360, 18)
        + [(0.59, 0.40), (0.57, 0.62), (0.52, 0.84), (0.42, 0.99)]
    ])],
}


def glyph_guide(digit: int) -> list[Stroke]:
    """The taught form of `digit`, for the browser to animate after a miss."""
    return [list(s) for s in GLYPHS[digit][0].strokes]


# ── normalising what was drawn ───────────────────────────────────────────────
# A drawing arrives as strokes of points in whatever box the browser gave it. Two
# children's 3s, or the same child's 3 drawn big and small, have to land on the same
# cloud of points before anything can be compared.

RESAMPLE = 64          # points a drawing is reduced to — enough shape, cheap to match
FIELD = 32             # distance-field resolution (32x32 over the unit box)


def _resample(strokes: Sequence[Stroke], n: int = RESAMPLE) -> list[Point]:
    """Spread `n` points evenly along the total arc length of every stroke.

    Even spacing matters: raw pointer events bunch up where the hand slowed down, and
    a cloud that is dense at the corners and sparse along the strokes would score a
    careful drawing worse than a fast one.
    """
    segs: list[tuple[Point, Point, float]] = []
    total = 0.0
    for s in strokes:
        for a, b in zip(s, s[1:]):
            d = math.dist(a, b)
            if d > 1e-9:
                segs.append((a, b, d))
                total += d
    if not segs:                       # a dot, or a single tap
        pts = [p for s in strokes for p in s]
        return pts[:1] * n if pts else []
    step = total / (n - 1)
    out: list[Point] = [segs[0][0]]
    walked, si, along = 0.0, 0, 0.0
    for _ in range(n - 1):
        walked += step
        while si < len(segs) - 1 and along + segs[si][2] < walked:
            along += segs[si][2]
            si += 1
        (ax, ay), (bx, by), d = segs[si]
        t = min(1.0, max(0.0, (walked - along) / d))
        out.append((ax + (bx - ax) * t, ay + (by - ay) * t))
    return out


def normalise(strokes: Sequence[Stroke]) -> list[Point]:
    """Resample, then scale to a unit box by HEIGHT and centre horizontally.

    Scaling by height rather than by the bounding box is deliberate. Every digit is
    written the same height and they differ in width — a "1" is a sliver, a "0" is
    fat — so height is the shared yardstick and width is evidence. Normalising the
    bounding box to a square instead would stretch a "1" across the box and throw
    that evidence away.
    """
    pts = _resample(strokes)
    if not pts:
        return []
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    w, hgt = max(xs) - min(xs), max(ys) - min(ys)
    # A click, or a stroke that never moved. It has no extent to scale by, and scaling
    # it anyway turns one pixel into a full-height mark that the matcher then reads as
    # somebody's honest attempt at a digit. An empty cloud is judged BLANK instead.
    if max(w, hgt) <= 1e-9:
        return []
    # A digit drawn as a near-horizontal smear has no usable height; fall back to
    # width so the scale cannot explode (and let it score badly on its merits).
    scale = 1.0 / hgt if hgt > 0.15 * max(w, 1e-6) and hgt > 1e-6 else 1.0 / max(w, 1e-6)
    cx = (max(xs) + min(xs)) / 2
    return [(0.5 + (x - cx) * scale, (y - min(ys)) * scale) for x, y in pts]


def _mirror(pts: Sequence[Point]) -> list[Point]:
    """Flip left-for-right about the centre of the box — a held-up-to-a-mirror digit."""
    return [(1.0 - x, y) for x, y in pts]


class _Field:
    """Distance-to-nearest-point over a FIELD x FIELD grid of the unit box.

    Built once per cloud, then every lookup is an array index. Without it, comparing
    one drawing against 10 digits x their variants x their mirrors is ~200k distance
    computations in pure Python for every box of every number.
    """

    __slots__ = ("g",)

    def __init__(self, pts: Sequence[Point]) -> None:
        self.g = [0.0] * (FIELD * FIELD)
        for j in range(FIELD):
            py = (j + 0.5) / FIELD
            for i in range(FIELD):
                px = (i + 0.5) / FIELD
                best = 9.9
                for x, y in pts:
                    d = (px - x) ** 2 + (py - y) ** 2
                    if d < best:
                        best = d
                self.g[j * FIELD + i] = math.sqrt(best)

    def at(self, x: float, y: float) -> float:
        i = min(FIELD - 1, max(0, int(x * FIELD)))
        j = min(FIELD - 1, max(0, int(y * FIELD)))
        return self.g[j * FIELD + i]


def _chamfer(pts: Sequence[Point], pf: _Field, tpl: Sequence[Point], tf: _Field) -> float:
    """Symmetric mean nearest-neighbour distance between two clouds.

    Symmetric because one-way is easy to cheat: a single dot sits close to *some* part
    of every glyph, so drawing-to-template alone would score a dot as a decent 3. The
    other direction — how far the template is from anything drawn — is what catches it.
    """
    a = sum(tf.at(x, y) for x, y in pts) / len(pts)
    b = sum(pf.at(x, y) for x, y in tpl) / len(tpl)
    return (a + b) / 2


# Every glyph variant, normalised and fielded once at import: (digit, mirrored, name).
_TEMPLATES: list[tuple[int, bool, str, list[Point], _Field]] = []
for _d, _variants in GLYPHS.items():
    for _v in _variants:
        _base = normalise(_v.strokes)
        for _mir in (False, True):
            _pts = _mirror(_base) if _mir else _base
            _TEMPLATES.append((_d, _mir, _v.name, _pts, _Field(_pts)))


# Digits that are their own mirror image, so "back to front" is a thing that cannot
# happen to them: a reversed 0 is a 0, a reversed 8 is an 8. Derived rather than
# hard-coded, so redrawing a glyph can't leave a stale list behind telling a child his
# 8 is backwards. The measured gap is wide — 0 and 8 sit near 0.013, every other digit
# above 0.047 — so the threshold is nowhere near anything.
def _self_mirror_distance(digit: int) -> float:
    base = normalise(GLYPHS[digit][0].strokes)
    mir = _mirror(base)
    return _chamfer(base, _Field(base), mir, _Field(mir))


SYMMETRIC: frozenset[int] = frozenset(
    d for d in GLYPHS if _self_mirror_distance(d) < 0.030)

# ── what the shape judge is, and is not, asked ───────────────────────────────
# It is asked ONE question: of the digit that was requested, is this drawing nearer
# the upright glyph or the mirrored one? That is a controlled comparison — both
# candidates carry the same mismatch between a font-like skeleton and a seven-year-
# old's mouse, so the mismatch largely cancels and what is left is the thing being
# measured. On the first six real drawings it got all six right.
#
# It is NOT asked "which digit is this?". Ranking one drawing against all twenty
# templates is not a controlled comparison, and on those same six it scored 3/6 —
# calling a perfectly good 7 a 9 and a good 5 a 6. That reading is still computed and
# still recorded (`nearest`) because it is useful evidence when something looks odd,
# but nothing is decided by it. Identity is Claude's question; see ClaudeDigitJudge.
#
# The distinction is the whole lesson of the first real session: a measure can be
# reliable for the question it was built for and useless one question over.

# How much better the mirror must score before a child is told his digit is backwards.
# Inside this band the two readings are a coin-toss and the digit is left alone.
MIRROR_MARGIN = 0.012
# A drawing this far from BOTH readings of the expected digit is not an attempt at it.
# Deliberately loose: real correct digits in hand run to 0.114, so this only catches a
# scribble or a stray line, and the cost of guessing wrong here is a child being told
# he is wrong when he is not.
READABLE = 0.30

PASS, BACKWARDS, WRONG_DIGIT, UNREADABLE, BLANK = (
    "pass", "backwards", "wrong_digit", "unreadable", "blank")
UPRIGHT, MIRRORED, TIED = "upright", "mirrored", "tied"


@dataclass
class DigitVerdict:
    """One box, and the full reasoning behind it.

    Every field a judge produced is kept: the shape scores stay put even when Claude
    is allowed to change the outcome, and Claude's raw reading is kept even when it is
    not allowed to change anything. The first real session went wrong precisely
    because the record held only the final answer, so "Claude quietly overruled the
    shape judge on two digits out of three" was invisible until the strokes were
    re-scored by hand.
    """
    expect: int
    verdict: str = PASS
    read: Optional[int] = None         # the digit we believe was drawn
    mirrored: bool = False
    why: str = ""

    # ── the shape judge (deterministic; same drawing, same numbers, always) ──
    facing: str = UPRIGHT              # upright | mirrored | tied
    own_score: float = 9.9             # distance to the upright expected glyph
    mirror_score: float = 9.9          # distance to its mirror
    facing_margin: float = 0.0         # own - mirror; positive means the mirror won
    nearest: list = field(default_factory=list)   # [[score, digit, mirrored], …] — RECORD ONLY

    # ── the second opinion (recorded whether or not it was allowed to decide) ──
    claude: Optional[dict] = None      # {"digit": int|None, "mirrored": bool, "unclear": bool}
    claude_note: str = ""              # why it was not asked, or not heeded
    decided_by: str = "shape"          # shape | shape+claude

    # Set when a judge found fault but the marking policy let it through anyway (see
    # `apply_marking_policy`). The finding itself stays in `facing`/`nearest`/`claude`,
    # so "his 9s are coming out backwards too" is still answerable from the record even
    # though he was never marked down for one.
    excused: str = ""

    @property
    def ok(self) -> bool:
        return self.verdict == PASS

    def to_json(self) -> dict[str, Any]:
        return {
            "expect": self.expect, "verdict": self.verdict, "read": self.read,
            "mirrored": self.mirrored, "why": self.why,
            "shape": {
                "facing": self.facing,
                "own_score": round(self.own_score, 4),
                "mirror_score": round(self.mirror_score, 4),
                "facing_margin": round(self.facing_margin, 4),
                "nearest": [[round(s, 4), d, m] for s, d, m in self.nearest],
            },
            "claude": self.claude, "claude_note": self.claude_note,
            "decided_by": self.decided_by, "excused": self.excused,
        }


def judge_shape(strokes: Sequence[Stroke], expect: int) -> DigitVerdict:
    """Which way round is it? Deterministic, offline, and the same every time.

    Returns a verdict of BLANK, BACKWARDS or PASS — where PASS means only "this is
    not back to front", not "this is definitely a correct `expect`". Whether it is the
    right digit at all is a separate question this judge is not good at and does not
    answer; the service asks Claude that, and records the answer either way.
    """
    v = DigitVerdict(expect)
    pts = normalise(strokes)
    if len(pts) < 4:
        v.verdict, v.why = BLANK, "nothing drawn"
        return v
    pf = _Field(pts)

    scored = sorted(
        ((_chamfer(pts, pf, tpl, tf), d, mir) for d, mir, _n, tpl, tf in _TEMPLATES),
        key=lambda r: r[0])
    v.nearest = [(s, d, m) for s, d, m in scored[:5]]
    v.own_score = min((s for s, d, m in scored if d == expect and not m), default=9.9)
    v.mirror_score = min((s for s, d, m in scored if d == expect and m), default=9.9)
    v.facing_margin = v.own_score - v.mirror_score

    if min(v.own_score, v.mirror_score) > READABLE:
        v.verdict, v.why = UNREADABLE, "that didn't come out like a number"
        return v
    # A digit that is its own mirror cannot be back to front: a reversed 0 is a 0.
    if expect in SYMMETRIC or abs(v.facing_margin) < MIRROR_MARGIN:
        v.facing = UPRIGHT if expect in SYMMETRIC else TIED
        v.verdict, v.read = PASS, expect
        return v
    if v.facing_margin > 0:
        v.facing, v.verdict, v.read, v.mirrored = MIRRORED, BACKWARDS, expect, True
        return v
    v.facing, v.verdict, v.read = UPRIGHT, PASS, expect
    return v


# ── the numbers ──────────────────────────────────────────────────────────────
# The range he is working in. Three digits is still worth practising and five is the
# stretch; `to_words` covers the whole span, up to "ninety-nine thousand, nine hundred
# and ninety-nine".
MIN_NUMBER = 100
MAX_NUMBER = 99999

_ONES = ("zero one two three four five six seven eight nine ten eleven twelve "
         "thirteen fourteen fifteen sixteen seventeen eighteen nineteen").split()
_TENS = ("", "", "twenty", "thirty", "forty", "fifty",
         "sixty", "seventy", "eighty", "ninety")


def _under_100(n: int) -> str:
    if n < 20:
        return _ONES[n]
    t, o = divmod(n, 10)
    return _TENS[t] + (f"-{_ONES[o]}" if o else "")


def _under_1000(n: int) -> str:
    h, r = divmod(n, 100)
    if not h:
        return _under_100(r)
    return f"{_ONES[h]} hundred" + (f" and {_under_100(r)}" if r else "")


def to_words(n: int) -> str:
    """British English, the way it is read aloud at school.

    The "and" is not decoration — "three thousand and seven" and "three thousand,
    seven hundred" differ by a digit, and hearing which one it is IS the exercise.
    So: a remainder under a hundred joins with "and", a remainder carrying hundreds
    joins with a comma and takes its own "and" further down.
    """
    th, r = divmod(n, 1000)
    if not th:
        return _under_1000(r)
    # `_under_100`, not `_ONES`, because the thousands run to ninety-nine: "ninety-nine
    # thousand, nine hundred and ninety-nine" is the top of the range.
    head = f"{_under_100(th)} thousand"
    if not r:
        return head
    return head + (f" and {_under_100(r)}" if r < 100 else f", {_under_1000(r)}")


def random_number(rng: Optional[random.Random] = None,
                  avoid: Sequence[int] = ()) -> int:
    """A 3- to 5-digit number carrying at least two of TARGET_DIGITS.

    Two rather than all of them: a 3-digit number required to contain every target
    digit would collapse to a handful of permutations, and a drill that serves the same
    few numbers stops being about handwriting and starts being about memory.
    """
    rng = rng or random
    avoid = set(avoid)
    for _ in range(200):
        length = rng.choice((3, 3, 4, 4, 4, 5, 5))    # lean long — more digits per go
        # Scale the target count with the length so a five-digit number is not mostly
        # digits he can already write. Capped at the number of distinct targets there
        # are to place, since a number wants variety more than it wants four 2s.
        k = min(length, len(TARGET_DIGITS),
                max(2, round(length * rng.uniform(0.55, 0.85))))
        digits = [rng.randrange(10) for _ in range(length)]
        for pos, d in zip(rng.sample(range(length), k), rng.sample(TARGET_DIGITS, k)):
            digits[pos] = d
        if digits[0] == 0:
            digits[0] = rng.choice(TARGET_DIGITS)
        n = int("".join(map(str, digits)))
        if MIN_NUMBER <= n <= MAX_NUMBER and n not in avoid:
            return n
    return 357                                        # unreachable in practice


# ── spot the ones that are back to front ─────────────────────────────────────
# The other half of the same skill (2026-11-28). Writing a 5 the right way round and
# SEEING that a 5 is the wrong way round are different things, and by late November he
# was writing nearly all of them right. So every other number is now a grid of ten to
# twenty digits, one to three of them held up to a mirror, and five seconds to tap the
# ones that are back to front. The grid is drawn from the same glyphs as everything
# else on the page, and it reaches the browser as strokes that are ALREADY flipped —
# there is no "mirrored: true" on the wire for a curious child to read.

# Digits that look different in a mirror — everything but 0 and 8.
MIRRORABLE: tuple[int, ...] = tuple(d for d in sorted(GLYPHS) if d not in SYMMETRIC)
# How late a tap may land and still count: the clock is the server's, and a request
# takes a moment to get here.
MIRROR_GRACE = 0.75


def glyph_shown(digit: int, mirrored: bool = False) -> list[list[list[float]]]:
    """The taught form of `digit` as the grid shows it — flipped about its own middle
    when `mirrored`, so a reversed 1 is as wide as a 1 and sits where a 1 sits."""
    strokes = glyph_guide(digit)
    if mirrored:
        xs = [x for s in strokes for x, _ in s]
        lo, hi = min(xs), max(xs)
        strokes = [[(lo + hi - x, y) for x, y in s] for s in strokes]
    return [[[round(x, 3), round(y, 3)] for x, y in s] for s in strokes]


def mirror_grid(rng: Optional[random.Random] = None, least: int = 10, most: int = 20,
                max_reversed: int = 3) -> list[tuple[int, bool]]:
    """(digit, is it reversed?) for every cell of one grid.

    One to `max_reversed` are reversed, and three in four of those are a 2, 3, 5 or 7
    — the ones he turns round. The rest of the grid leans the same way, so a reversed
    5 usually has a right-way-round 5 somewhere near it: telling those two apart at a
    glance is the exercise. 0 and 8 can fill a cell but can never be the answer.
    """
    rng = rng or random
    least = max(2, int(least))
    n = rng.randint(least, max(least, int(most)))
    k = rng.randint(1, max(1, min(int(max_reversed), n - 1)))
    others = [d for d in MIRRORABLE if d not in TARGET_DIGITS]
    cells: list[tuple[int, bool]] = [
        (rng.choice(TARGET_DIGITS) if rng.random() < 0.75 else rng.choice(others), True)
        for _ in range(k)]
    cells += [(rng.choice(TARGET_DIGITS) if rng.random() < 0.6 else rng.randrange(10), False)
              for _ in range(n - k)]
    rng.shuffle(cells)
    return cells


# ── saying what went wrong ───────────────────────────────────────────────────
# Warden writes the coaching line, not the model. Same digit, same words, every
# time — a child who is already unsure does not need the phrasing to wander, and a
# line that is generated deterministically can be read once and trusted.
_FORMATION = {
    0: "start at the top and go all the way round",
    1: "straight down, with the little flag at the top left",
    2: "over the top, round, then straight along the bottom",
    3: "start at the top left and curl both bumps out to the right",
    4: "down and across, then the long line straight down through it",
    5: "down the back first, then the tummy bulges out to the right, hat on last",
    6: "curve down from the top, then loop round at the bottom",
    7: "straight across the top, then slide down to the left",
    8: "one loop on top of the other, like a snowman",
    9: "circle at the top, then the tail comes straight down",
}


def apply_marking_policy(v: DigitVerdict) -> None:
    """Decide whether a fault the judges found actually counts against him.

    Warden is not a handwriting grader and this is not a neatness test. It exists
    because Luke turns 2, 3, 5 and 7 round, so **a reversal only counts on those
    four**. A backwards 9 is a real observation and it is kept in the record, but he
    is not marked down for it: it is not what he is here to fix, and being pulled up
    on it would teach him that the page is out to get him.

    The bar on the other six digits is deliberately low for the same reason — if what
    he drew could plausibly be the digit, it passes. Two things still fail on any
    digit, because neither is a judgement about handwriting:

    * an **empty box** — that is not an answer, it is a missing one
    * a **different digit**, confidently read — he heard the number and wrote something
      else, which is a miss whatever shape it was in

    Anything excused is recorded as excused rather than quietly rewritten, so the
    audit still shows what was found.
    """
    if v.verdict in (PASS, BLANK, WRONG_DIGIT):
        return
    if v.expect in TARGET_DIGITS:
        return                       # reversed or unreadable, on a digit he is drilling
    was = v.verdict
    v.excused = ("reversed, but {d} is not one of the digits being practised"
                 if was == BACKWARDS else
                 "hard to read, but {d} is not one of the digits being practised "
                 "and the bar on those is low").format(d=v.expect)
    v.verdict, v.read, v.mirrored, v.why = PASS, v.expect, False, ""


def coach(v: DigitVerdict) -> str:
    """The sentence Luke reads under a box he did not get right.

    A reversal says so in as many words and leads with it. It is the one mistake this
    page is for, and "back to front" is the phrase he needs to recognise — so it is
    never softened into "not quite right" or folded in with the other kinds of miss.
    """
    d = v.expect
    if v.verdict == BACKWARDS:
        return f"Your {d} is back to front — {_FORMATION[d]}."
    if v.verdict == WRONG_DIGIT:
        return f"That should be a {d}, not a {v.read} — {_FORMATION[d]}."
    if v.verdict == BLANK:
        return f"This box is empty — a {d} goes here."
    return f"I couldn't quite read that one — for a {d}, {_FORMATION[d]}."


# ── the second judge: Claude, asked "which digit is this?" ───────────────────
# The earlier version of this prompt leaned hard on not calling a digit reversed —
# "a wobbly digit facing the right way is not mirrored", "when it is a close call say
# unclear". On the first real session it duly called a mirrored 7 upright, and because
# it then held a veto, the page told a child his backwards 7 was fine. The lean is
# gone and so is the veto: `mirrored` is still collected, but only as a note in the
# record, and the question that actually matters here is identity.
_VISION_SYSTEM = (
    "You are reading single digits handwritten by a seven-year-old with a mouse, so "
    "the strokes are shaky and the proportions are off. Judge the SHAPE, not the "
    "neatness — this is about which digit was intended, not how tidy it is.\n\n"
    "For each image, in order, report:\n"
    '  "digit"    — which digit 0-9 it is meant to be, or null if it is not a digit. '
    "A recognisable but untidy digit still IS that digit.\n"
    '  "mirrored" — whether it is written back to front, as if held up to a mirror. '
    "For 0 and 8, which look the same reversed, answer false.\n"
    '  "unclear"  — true only if you genuinely cannot tell which digit it is\n\n'
    "Report what you see, plainly. Do not soften an answer because it might be the "
    "wrong thing to tell a child; something else decides what he is told.\n\n"
    'Reply with JSON only: {"digits":[{"i":0,"digit":3,"mirrored":false,'
    '"unclear":false}, ...]}'
)


class ClaudeDigitJudge:
    """Reads drawn digits with vision. Independent of the shape matcher on purpose.

    It is never told what the shape matcher thought, nor what number was asked for —
    only "what digit is this, and is it reversed?". A judge told the answer it is
    checking tends to agree with it, and an agreeable second opinion is worth nothing.
    """

    def __init__(self, ctx) -> None:
        self.ctx = ctx

    def available(self) -> tuple[bool, str]:
        """Vision needs the Anthropic API path — the CLI backend cannot take images."""
        s = self.ctx.settings
        if (s.llm_backend or "auto").lower() == "off":
            return False, "WARDEN_LLM=off"
        if not s.anthropic_api_key:
            return False, "no ANTHROPIC_API_KEY (reading handwriting needs the API, not the CLI)"
        return True, ""

    async def read(self, pngs: list[bytes]) -> list[dict[str, Any]]:
        """One call for every digit in doubt. Returns a reading per image, in order."""
        from anthropic import AsyncAnthropic

        blocks: list[dict[str, Any]] = [{
            "type": "text",
            "text": (f"{len(pngs)} image(s) follow, one handwritten digit each, "
                     f"numbered from i=0 in the order given."),
        }]
        for png in pngs:
            blocks.append({"type": "image", "source": {
                "type": "base64", "media_type": "image/png",
                "data": base64.b64encode(png).decode("ascii")}})

        client = AsyncAnthropic(api_key=self.ctx.settings.anthropic_api_key)
        started = time.perf_counter()
        payload, usage, failure = "", None, ""
        try:
            resp = await client.messages.create(
                model=self.ctx.settings.llm_model, max_tokens=600,
                system=_VISION_SYSTEM, messages=[{"role": "user", "content": blocks}])
            payload = "".join(b.text for b in resp.content
                              if getattr(b, "type", None) == "text")
            usage = {"input_tokens": getattr(resp.usage, "input_tokens", None),
                     "output_tokens": getattr(resp.usage, "output_tokens", None)}
        except Exception as e:
            failure = f"{type(e).__name__}: {e}"
            raise
        finally:
            await self._journal(blocks, payload, started, usage, failure)

        i0 = payload.find("{")
        i1 = payload.rfind("}")
        if i0 < 0 or i1 < 0:
            raise ValueError("no JSON in the reply")
        got = json.loads(payload[i0:i1 + 1]).get("digits") or []
        out: list[dict[str, Any]] = [{} for _ in pngs]
        for row in got:
            i = row.get("i")
            if isinstance(i, int) and 0 <= i < len(pngs):
                out[i] = row
        return out

    async def _journal(self, blocks, response, started, usage, failure) -> None:
        """Record it for the Activity feed. Never fatal to the check."""
        try:
            from .models import LlmCall
            parts = []
            for b in blocks:
                if b.get("type") == "text":
                    parts.append(b.get("text", ""))
                else:
                    kb = len((b.get("source") or {}).get("data", "")) * 3 // 4096
                    parts.append(f"[digit image — png, ~{kb} KB]")
            await self.ctx.record_llm(LlmCall(
                purpose="practice:read-digits", backend="anthropic-api",
                model=self.ctx.settings.llm_model, system=_VISION_SYSTEM,
                prompt="\n\n".join(parts), response=response,
                ok=not failure, error=failure,
                ms=int((time.perf_counter() - started) * 1000),
                input_tokens=(usage or {}).get("input_tokens"),
                output_tokens=(usage or {}).get("output_tokens")))
        except Exception:
            log.exception("could not journal the digit read")


# ── the service ──────────────────────────────────────────────────────────────
# Signals the page publishes. They exist so that "unblock streaming once he has ten
# right" is a rule someone types in English rather than a change to this file — the
# rules engine already reads the bus, so the wiring is done the moment these move.
SIG_CORRECT = "practice.{subject}.numbers_right_today"
SIG_FIRST_TIME = "practice.{subject}.numbers_first_time_today"
SIG_ATTEMPTS = "practice.{subject}.numbers_tried_today"
SIG_REVERSALS = "practice.{subject}.reversals_today"

TASK_TTL = timedelta(hours=6)       # an unanswered number is stale long before this
MAX_OPEN_TASKS = 200

# ── holding the answer back ──────────────────────────────────────────────────
# Some numbers are not marked. Warden says "you've got one wrong" and leaves him to
# find it, which is a different and harder skill than being shown: it is the one he
# will need when nobody is checking. Whether a number works this way is decided when
# it is ISSUED, not when it is marked, so it cannot change under him mid-answer.
NUDGE_CHANCE = 1 / 3
# Above this, hunting stops being self-correction and becomes a guessing game — three
# wrong out of five boxes is not something to find, it is something to be taught. Those
# are marked and given their stroke guides like any other miss.
NUDGE_MAX_WRONG = 2


def should_hold_back(nudge: bool, tries: int, wrong: int) -> bool:
    """Whether to tell him only HOW MANY are wrong, rather than which.

    Pulled out of the judging so the rule can be read and tested on its own — it is a
    decision about a child's experience, not about handwriting, and all four of its
    conditions exist for a reason:

    * `nudge` — settled when the number was issued, so it cannot change under him.
    * `tries <= 1` — one go at finding it, then he is told. Stuck with no way forward
      is worse than being shown, and pressing check again unchanged is the way out.
    * `wrong` — nothing to hold back when it is all correct.
    * `wrong <= NUDGE_MAX_WRONG` — beyond that it is a guessing game, not a hunt.
    """
    return bool(nudge) and tries <= 1 and 0 < wrong <= NUDGE_MAX_WRONG


# ── the day's target ─────────────────────────────────────────────────────────
# Five correct numbers (practice.daily_target; ten until 2026-11-04) is one of the day's pieces of work, next
# to Atom and the handwriting page. The page publishes a plain bool for it, so the
# rule reads "has he done his numbers?" and the number itself lives in one place.
#
# This used to be a ledger — ten numbers bought an hour of YouTube on his laptop, then
# it locked again. It was replaced on 2026-10-17 when the numbers became a gate rather
# than a purchase: nothing comes on until Atom, the numbers and the handwriting page
# are all done. The signals it published are dropped from the bus at startup.
SIG_DONE = "practice.{subject}.numbers_done_today"
_RETIRED_SIGNALS = ("practice.{subject}.streaming_earned",
                    "practice.{subject}.numbers_to_next_release")


@dataclass
class Task:
    """A number that has been put in front of someone and not yet answered."""
    id: str
    subject: str
    number: int
    words: str
    digits: list[int]
    issued_at: datetime
    nudge: bool = False             # decided at issue: may hold the answer back once
    tries: int = 0                  # checks so far — the second one always tells him


@dataclass
class MirrorTask:
    """A grid of digits, some back to front, that he has `seconds` to find them in.

    The clock starts when the grid is SENT (`shown_at`), not when the task is issued:
    he presses Go when he is ready, and only then do the cells leave the server.
    """
    id: str
    subject: str
    cells: list[tuple[int, bool]]
    issued_at: datetime
    seconds: float
    shown_at: Optional[float] = None       # time.monotonic() when the grid was sent
    found: set = field(default_factory=set)

    @property
    def reversed_at(self) -> list[int]:
        return [i for i, (_d, m) in enumerate(self.cells) if m]


WRITE, MIRROR = "write", "mirror"


class PracticeService:
    """Issues numbers, judges what comes back, keeps the score.

    The expected digits never leave the server. The page is told the number in words
    and how many boxes to draw, and the answer is judged from the strokes here — so a
    tally that can unblock streaming cannot be moved by editing a request, only by
    actually writing the number.
    """

    def __init__(self, ctx) -> None:
        self.ctx = ctx
        self.claude = ClaudeDigitJudge(ctx)
        self._tasks: dict[str, Task] = {}
        self._mirrors: dict[str, MirrorTask] = {}
        self._recent: dict[str, list[int]] = {}
        self._midnight: Optional[asyncio.Task] = None

    # ── clock ────────────────────────────────────────────────────────────────
    def _tz(self):
        try:
            from zoneinfo import ZoneInfo
            return ZoneInfo(self.ctx.settings.tz)
        except Exception:
            from datetime import timezone as _tz
            return _tz.utc

    def today(self) -> str:
        """The local date. A day's practice ends at bedtime, not at 01:00 BST."""
        return datetime.now(self._tz()).date().isoformat()

    # ── issuing ──────────────────────────────────────────────────────────────
    def _mirror_cfg(self):
        return getattr(getattr(self.ctx.config, "practice", None), "mirror", None)

    def next_kind(self, subject: str) -> str:
        """Which exercise comes next: they take turns. Writing a number, then spotting
        the back-to-front ones, by how many he has got right today — so one he gets
        wrong comes round again as the same kind, and the day's five are write, spot,
        write, spot, write."""
        m = self._mirror_cfg()
        if m is None or not m.enabled:
            return WRITE
        return MIRROR if self.day_stats(subject)["right"] % 2 else WRITE

    def next_task(self, subject: str) -> dict[str, Any]:
        now = datetime.now(self._tz())
        for store in (self._tasks, self._mirrors):
            for tid, t in [(k, v) for k, v in store.items()
                           if now - v.issued_at > TASK_TTL]:
                store.pop(tid, None)
            if len(store) > MAX_OPEN_TASKS:                    # a page left open all day
                for tid in sorted(store, key=lambda k: store[k].issued_at)[:50]:
                    store.pop(tid, None)

        if self.next_kind(subject) == MIRROR:
            m = self._mirror_cfg()
            t = MirrorTask(id=f"m{int(time.time()*1000):x}-{random.randrange(1<<24):06x}",
                           subject=subject, issued_at=now,
                           seconds=max(1.0, float(m.seconds)),
                           cells=mirror_grid(least=m.min_cells, most=m.max_cells,
                                             max_reversed=m.max_reversed))
            self._mirrors[t.id] = t
            # How many cells and how long — and nothing else. The grid itself is sent
            # when he presses Go (mirror_start), which is when the clock starts.
            return {"task_id": t.id, "kind": MIRROR, "cells": len(t.cells),
                    "seconds": t.seconds, "subject": subject}

        recent = self._recent.setdefault(subject, [])
        n = random_number(avoid=recent)
        recent.append(n)
        del recent[:-12]                                        # no repeats for a dozen goes

        t = Task(id=f"{int(time.time()*1000):x}-{random.randrange(1<<24):06x}",
                 subject=subject, number=n, words=to_words(n),
                 digits=[int(c) for c in str(n)], issued_at=now,
                 nudge=random.random() < NUDGE_CHANCE)
        self._tasks[t.id] = t
        return {"task_id": t.id, "kind": WRITE, "words": t.words, "boxes": len(t.digits),
                "subject": subject}

    # ── spot the ones that are back to front ─────────────────────────────────
    def mirror_start(self, task_id: str) -> dict[str, Any]:
        """Send the grid and start the clock. Once only: a grid that has been seen
        can't be asked for again, or five seconds would be as long as he liked."""
        t = self._mirrors.get(task_id)
        if t is None or t.shown_at is not None:
            self._mirrors.pop(task_id, None)
            raise KeyError(task_id)
        t.shown_at = time.monotonic()
        return {"task_id": t.id, "seconds": t.seconds,
                "cells": [glyph_shown(d, m) for d, m in t.cells]}

    async def mirror_tap(self, task_id: str, cell: Optional[int]) -> dict[str, Any]:
        """One tap on the grid — or, with no cell, the page saying his time ran out.

        The round ends the moment it is decided: a tap on one that is the right way
        round, the clock running out, or the last reversed one found. Until then a
        right tap is told only that it was right — not how many are left.
        """
        t = self._mirrors.get(task_id)
        if t is None or t.shown_at is None:
            raise KeyError(task_id)
        took = time.monotonic() - t.shown_at
        want = set(t.reversed_at)
        if cell is None or cell < 0 or took > t.seconds + MIRROR_GRACE:
            return await self._mirror_over(t, "time", took, None)
        if cell >= len(t.cells):
            raise KeyError(task_id)
        if cell not in want:
            return await self._mirror_over(t, "wrong", took, cell)
        t.found.add(cell)
        if t.found >= want:
            return await self._mirror_over(t, "", took, cell)
        return {"done": False, "right": True, "found": len(t.found)}

    async def _mirror_over(self, t: MirrorTask, why: str, took: float,
                           cell: Optional[int]) -> dict[str, Any]:
        """Record the round, say how it went, and show him which ones they were —
        after a miss that is the lesson, after a pass it costs nothing."""
        self._mirrors.pop(t.id, None)
        passed = not why
        want = t.reversed_at
        cells = [{"digit": d, "mirrored": m, "found": i in t.found,
                  "tapped": i == cell and not m} for i, (d, m) in enumerate(t.cells)]
        ms = int(min(took, 600.0) * 1000)
        said = (f"spot the back-to-front numbers — {len(want)} of {len(t.cells)}")
        self.ctx.db.add_practice_attempt(
            task_id=t.id, try_no=1, day=self.today(), subject=t.subject, number=0,
            words=said, passed=passed, digits=cells, strokes=None, ms=ms,
            judged_by="grid", kind=MIRROR)
        shown = " ".join(f"{d}{'↔' if m else ''}" for d, m in t.cells)
        how = ("found all of them" if passed else
               f"ran out of time ({len(t.found)} of {len(want)} found)" if why == "time"
               else f"tapped a {t.cells[cell][0]} that was the right way round "
                    f"({len(t.found)} of {len(want)} found)")
        await self.ctx.audit(
            f"practice:{t.subject}", "practice.mirror", f"{len(want)} of {len(t.cells)}",
            f"{how} in {took:.1f}s (allowed {t.seconds:g}s) · {shown}", ok=passed)
        stats = await self.publish(t.subject)
        return {"done": True, "passed": passed, "why": why, "reversed": want,
                "found": sorted(t.found), "tapped": cell if why == "wrong" else None,
                "digits": [d for d, _m in t.cells],
                "seconds": round(took, 1), "allowed": t.seconds, "stats": stats}

    # ── judging ──────────────────────────────────────────────────────────────
    async def judge(self, task_id: str, boxes: list[dict[str, Any]],
                    ms: int = 0) -> dict[str, Any]:
        """Judge one written number. `boxes[i]` = {strokes: [[[x,y],...]], png: dataURL}.

        Two judges, each asked only what it is good at, and neither able to overwrite
        the other's record:

        * **Which way round is it?** — the shape matcher, always, deterministically.
          Claude is never allowed to overturn this. On the first real session it read
          a mirrored 7 as a fine 7 and the page told a child his backwards digit was
          right; the matcher had it correct and was overruled.
        * **Is it the right digit at all?** — Claude, when there is a backend. The
          matcher is poor at this (3/6 on the same session: a good 7 read as a 9) so
          it does not decide it. With no backend this question simply is not asked,
          and the page checks only the facing — which is what it is for.

        On a **nudge** number the answer is judged in full and recorded in full, and
        then most of it is withheld from the reply — he is told only how many are
        wrong. The judging is identical either way; the only difference is how much of
        it he is shown.
        """
        task = self._tasks.get(task_id)
        if task is None:
            raise KeyError(task_id)
        task.tries += 1

        verdicts = [judge_shape(_strokes_of(b), d)
                    for b, d in zip(boxes, task.digits)]
        # Boxes short of the number asked for are blanks, not a shorter number.
        verdicts += [DigitVerdict(d, BLANK, why="nothing drawn")
                     for d in task.digits[len(boxes):]]

        # Identity is only worth asking about where the facing did not already settle
        # it: there is nothing to add to "this 3 is back to front".
        askable = [i for i, v in enumerate(verdicts) if v.verdict == PASS]
        asked, why_not = False, ""
        if askable:
            ok, why_not = self.claude.available()
            if ok:
                try:
                    asked = await self._second_opinion(verdicts, boxes, askable)
                    if not asked:
                        why_not = "the page sent no image of the digit to look at"
                except Exception as e:            # the shape verdict still stands
                    why_not = f"{type(e).__name__}: {e}"
                    log.warning("digit second opinion failed: %s", why_not)
            if not asked:
                for i in askable:
                    verdicts[i].claude_note = why_not

        # Both judges have had their say; now decide what actually counts against him.
        # This runs AFTER Claude, so a digit it identified as something else is still
        # caught, and BEFORE the coaching lines, so nothing excused gets one.
        for v in verdicts:
            apply_marking_policy(v)
            if v.verdict != PASS and not v.why:
                v.why = coach(v)

        wrong = [v for v in verdicts if not v.ok]
        passed = not wrong
        # Hold the answer back at most once per number, and only when there is a real
        # chance of finding it. The second check always tells him — being stuck with no
        # way forward is worse than being shown.
        hold = should_hold_back(task.nudge, task.tries, len(wrong))

        judged_by = "shape+claude" if asked else "shape"
        self.ctx.db.add_practice_attempt(
            task_id=task.id, try_no=task.tries,
            day=self.today(), subject=task.subject, number=task.number,
            words=task.words, passed=passed,
            digits=[v.to_json() for v in verdicts],
            strokes=[_strokes_of(b) for b in boxes], ms=ms,
            judged_by=judged_by, held_back=hold)
        if not hold:
            self._tasks.pop(task_id, None)

        # One audit line per check, naming what each judge said. This is the page's
        # answer to "why did it say that?" without anyone having to re-score strokes by
        # hand, and it records the full verdict even on a go where Luke was not shown it.
        await self.ctx.audit(
            f"practice:{task.subject}", "practice.attempt", str(task.number),
            self._audit_line(task, verdicts, judged_by, hold), ok=passed)

        stats = await self.publish(task.subject)
        out: dict[str, Any] = {
            "passed": passed, "words": task.words, "try": task.tries,
            "judged_by": judged_by, "stats": stats,
            "second_opinion": why_not if (askable and not asked) else "",
        }
        if hold:
            # Everything that would give it away stays behind — the digits, the per-box
            # verdicts, the stroke guides, and the number itself, which he has only ever
            # heard as words.
            # How many, and how many of those are reversals. The KIND of mistake is
            # the thing he is meant to be learning to spot, and naming it gives away
            # nothing about which box — "one of them is back to front" still leaves
            # him the whole job of finding it.
            out.update({"mode": "nudge", "wrong_count": len(wrong),
                        "reversed_count": sum(1 for v in wrong
                                              if v.verdict == BACKWARDS),
                        "digits": [], "guides": {}})
            return out
        out.update({"mode": "marked", "number": task.number,
                    "digits": [v.to_json() for v in verdicts],
                    "guides": {str(v.expect): glyph_guide(v.expect)
                               for v in verdicts if not v.ok}})
        return out

    @staticmethod
    def _audit_line(task: "Task", verdicts: list[DigitVerdict], judged_by: str,
                    held_back: bool = False) -> str:
        """A one-line, human-readable trace of every digit — including disagreements."""
        bits = []
        for v in verdicts:
            bit = f"{v.expect}:{v.verdict}"
            if v.facing != UPRIGHT:
                bit += f"({v.facing} {v.own_score:.3f}/{v.mirror_score:.3f})"
            if v.claude and isinstance(v.claude.get("digit"), int):
                seen = v.claude["digit"]
                if seen != v.expect or v.claude.get("mirrored"):
                    bit += f"[claude saw {seen}{'m' if v.claude.get('mirrored') else ''}]"
            bits.append(bit)
        where = f"{task.number} try {task.tries}" if task.tries > 1 else str(task.number)
        tail = " · held back (told the count only)" if held_back else ""
        return f"{where} — " + " ".join(bits) + f" · {judged_by}{tail}"

    async def _second_opinion(self, verdicts: list[DigitVerdict],
                              boxes: list[dict[str, Any]], askable: list[int]) -> bool:
        """Ask Claude which digit each drawing is, and record the answer either way.

        Its `mirrored` reading is stored but **never acted on**. That is not a hedge,
        it is what the evidence says: on the first real session it called a mirrored 7
        upright, while the matcher's own-versus-mirror comparison got all six drawings
        right. Each judge keeps the question it wins.

        Returns whether it actually asked — a box with no usable image is nothing to
        show a vision model, and calling that "judged by Claude" would put a second
        opinion in the record that was never sought.
        """
        pngs, idx = [], []
        for i in askable:
            png = _png_of(boxes[i]) if i < len(boxes) else None
            if png:
                pngs.append(png)
                idx.append(i)
        if not pngs:
            return False
        for i, row in zip(idx, await self.claude.read(pngs)):
            v = verdicts[i]
            digit, unclear = row.get("digit"), bool(row.get("unclear"))
            v.claude = {"digit": digit if isinstance(digit, int) else None,
                        "mirrored": bool(row.get("mirrored")),
                        "unclear": unclear}
            v.decided_by = "shape+claude"
            if unclear or not isinstance(digit, int):
                v.claude_note = "could not tell — left to the shape judge"
                continue
            if digit != v.expect:
                v.verdict, v.read = WRONG_DIGIT, digit
            if v.claude["mirrored"] and v.facing != MIRRORED:
                # Kept as a note rather than a verdict, so a pattern of these is
                # visible in the log if the balance of the two judges ever needs
                # revisiting — which is exactly how this split was arrived at.
                v.claude_note = "claude thought it was reversed; the shape judge did not"
        return True

    # ── the score, and the signals it feeds ──────────────────────────────────
    def day_stats(self, subject: str, day: Optional[str] = None) -> dict[str, Any]:
        return self.ctx.db.practice_day(subject, day or self.today())

    def target(self) -> int:
        return max(1, int(getattr(self.ctx.config.practice, "daily_target", 10) or 10))

    async def publish(self, subject: str) -> dict[str, Any]:
        """Put today's tally on the bus, for the rules to read.

        A rule watching `numbers_done_today` is woken by the bus itself the moment it
        flips — that is the only way data wakes a rule (rules/v2/engine.py).
        """
        from .models import Signal, SignalType
        stats = self.day_stats(subject)
        target = self.target()
        stats["target"] = target
        stats["done"] = stats["right"] >= target
        await self._emit(SIG_DONE, subject, stats["done"], SignalType.bool,
                         meta={"day": stats["day"], "right": stats["right"],
                               "target": target})
        for tmpl, val in ((SIG_CORRECT, stats["right"]),
                          (SIG_FIRST_TIME, stats["first_time"]),
                          (SIG_ATTEMPTS, stats["tried"]),
                          (SIG_REVERSALS, stats["reversals"])):
            key = tmpl.format(subject=subject)
            await self.ctx.bus.emit(Signal(
                key=key, value=val, type=SignalType.number,
                source="practice", subject=subject,
                meta={"day": stats["day"]}))
            await self.ctx.emit_signal_update(key)
        return stats

    async def _emit(self, tmpl: str, subject: str, value: Any, stype,
                    meta: Optional[dict] = None) -> None:
        from .models import Signal
        key = tmpl.format(subject=subject)
        await self.ctx.bus.emit(Signal(key=key, value=value, type=stype,
                                       source="practice", subject=subject,
                                       meta=meta or {}))
        await self.ctx.emit_signal_update(key)

    # ── midnight ─────────────────────────────────────────────────────────────
    async def start(self) -> None:
        """Republish the tallies at local midnight so they read 0 on the new day.

        Without this the bus keeps yesterday's count until the first number of the
        morning, and a rule asking "has he done his numbers today?" would answer yes at 06:00
        on the strength of yesterday's work.
        """
        for s in self._subjects():
            for tmpl in _RETIRED_SIGNALS:
                self.ctx.bus.forget(tmpl.format(subject=s))
            await self.publish(s)
        self._midnight = asyncio.create_task(self._roll())

    async def stop(self) -> None:
        if self._midnight:
            self._midnight.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._midnight
            self._midnight = None

    def _subjects(self) -> list[str]:
        return [s.id for s in (self.ctx.config.subjects or [])] or ["luke"]

    async def _roll(self) -> None:
        while True:
            now = datetime.now(self._tz())
            nxt = datetime.combine(now.date() + timedelta(days=1),
                                   datetime.min.time(), tzinfo=now.tzinfo)
            await asyncio.sleep(max(30.0, (nxt - now).total_seconds() + 30))
            try:
                for s in self._subjects():
                    await self.publish(s)
                log.info("practice tallies rolled over to %s", self.today())
            except Exception:
                log.exception("could not roll the practice tallies over")


# ── what the browser sends ───────────────────────────────────────────────────
def _strokes_of(box: dict[str, Any]) -> list[Stroke]:
    """Pull [[x,y],...] stroke lists out of one box, dropping anything malformed.

    Everything here came from a browser, so nothing is assumed: a point that is not
    two finite numbers is dropped rather than trusted into the matcher, where it would
    become a normalisation that silently ruins the whole reading.
    """
    out: list[Stroke] = []
    for raw in (box.get("strokes") or [])[:40]:
        pts: Stroke = []
        for p in (raw or [])[:400]:
            try:
                x, y = float(p[0]), float(p[1])
            except (TypeError, ValueError, IndexError):
                continue
            if math.isfinite(x) and math.isfinite(y):
                pts.append((x, y))
        if len(pts) > 1:
            out.append(pts)
    return out


def _png_of(box: dict[str, Any]) -> Optional[bytes]:
    """Decode the box's `data:image/png;base64,...` thumbnail, or None."""
    src = box.get("png") or ""
    if not isinstance(src, str) or "base64," not in src:
        return None
    try:
        raw = base64.b64decode(src.split("base64,", 1)[1], validate=True)
    except Exception:
        return None
    # A digit thumbnail is a couple of KB; anything big is not one of ours.
    return raw if 0 < len(raw) <= 400_000 else None
