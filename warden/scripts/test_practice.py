#!/usr/bin/env python3
"""The Numbers page: number generation, British number names, and the digit judge.

No server, no network, no LLM.

    python scripts/test_practice.py

## What is actually being guarded

The page asks one question of a drawing — **is this digit back to front?** — and the
shape judge answers only that. It compares the drawing against the expected digit's
glyph and against that glyph's mirror, which is a controlled comparison: both
candidates carry the same mismatch between a skeleton template and a seven-year-old
with a mouse, so the mismatch largely cancels and what is left is the thing being
measured.

It deliberately does **not** decide which digit was drawn. Ranking one drawing against
all twenty templates is not controlled, and on the first six real drawings it scored
3/6 — calling a good 7 a 9 and a good 5 a 6 — while the facing comparison scored 6/6.
Identity is Claude's question (see `ClaudeDigitJudge`); with no backend it is simply
not asked. `test_real_drawings` below is the regression that pins this, and it matters
more than everything under `test_synthetic`: the synthetic cases wobble the templates
themselves, which preserves their proportions and flatters the matcher. That is how
the open-set reading passed here while failing on the first real hand.
"""
from __future__ import annotations

import contextlib
import json
import math
import random
import sys
from pathlib import Path

# the section rules and the coaching lines use em-dashes; a Windows console is cp1252
with contextlib.suppress(Exception):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from warden.practice import (  # noqa: E402
    BACKWARDS, BLANK, GLYPHS, MAX_NUMBER, MIN_NUMBER, MIRRORED, NUDGE_MAX_WRONG, PASS,
    SYMMETRIC, TARGET_DIGITS, TIED, UNREADABLE, UPRIGHT, WRONG_DIGIT, DigitVerdict,
    apply_marking_policy, coach, judge_shape, random_number, should_hold_back, to_words,
)

checks: list[tuple[bool, str, str]] = []


def check(ok: bool, why: str, detail: str = "") -> None:
    checks.append((bool(ok), why, detail))


def head(title: str) -> None:
    checks.append((None, title, ""))          # type: ignore[arg-type]


def draw(digit: int, *, seed: int = 0, wobble: float = 0.0, mirror: bool = False,
         scale: float = 1.0, dx: float = 0.0, dy: float = 0.0,
         px: bool = True) -> list[list[tuple[float, float]]]:
    """A drawing of `digit`, optionally shaky, mirrored, resized or moved."""
    rng = random.Random(seed)
    out = []
    for stroke in GLYPHS[digit][0].strokes:
        ph, ph2 = rng.uniform(0, 6.283), rng.uniform(0, 6.283)
        pts = []
        for i, (x, y) in enumerate(stroke):
            if wobble:
                x += wobble * math.sin(i * 0.5 + ph)
                y += wobble * math.cos(i * 0.4 + ph2)
            if mirror:
                x = 1.0 - x
            x, y = x * scale + dx, y * scale + dy
            # Boxes on the page are ~132x176 device pixels, not a unit square; running
            # the suite through those coordinates is what proves normalisation.
            pts.append((40 + x * 150, 20 + y * 190) if px else (x, y))
        out.append(pts)
    return out


# ── the numbers ──────────────────────────────────────────────────────────────
head("number names")
WORDS = {
    100: "one hundred",
    105: "one hundred and five",
    357: "three hundred and fifty-seven",
    999: "nine hundred and ninety-nine",
    1000: "one thousand",
    2007: "two thousand and seven",
    3070: "three thousand and seventy",
    3500: "three thousand, five hundred",
    3572: "three thousand, five hundred and seventy-two",
    9999: "nine thousand, nine hundred and ninety-nine",
    # the five-digit stretch: the thousands part runs to ninety-nine, which is where a
    # naive `_ONES[n // 1000]` walks off the end of its own table
    10000: "ten thousand",
    10500: "ten thousand, five hundred",
    15042: "fifteen thousand and forty-two",
    20007: "twenty thousand and seven",
    21000: "twenty-one thousand",
    53275: "fifty-three thousand, two hundred and seventy-five",
    99999: "ninety-nine thousand, nine hundred and ninety-nine",
}
for n, want in WORDS.items():
    got = to_words(n)
    check(got == want, f"{n} reads as {want!r}", f"got {got!r}")

head("the numbers served")
rng = random.Random(20260918)
sample = [random_number(rng) for _ in range(3000)]
check(all(MIN_NUMBER <= n <= MAX_NUMBER for n in sample),
      f"every number is between {MIN_NUMBER} and {MAX_NUMBER}",
      f"out of range: {[n for n in sample if not MIN_NUMBER <= n <= MAX_NUMBER][:5]}")
thin = [n for n in sample if sum(int(c) in TARGET_DIGITS for c in str(n)) < 2]
check(not thin, "every number carries at least two of 2, 3, 5 and 7",
      f"{len(thin)} without, e.g. {thin[:5]}")
check({len(str(n)) for n in sample} == {3, 4, 5},
      "3-, 4- and 5-digit numbers all come up",
      f"lengths seen: {sorted({len(str(n)) for n in sample})}")
# A five-digit number made mostly of digits he can already write is a wasted go, so the
# target count scales with the length rather than staying at a flat two.
for length in (3, 4, 5):
    same = [n for n in sample if len(str(n)) == length]
    density = (sum(sum(int(c) in TARGET_DIGITS for c in str(n)) for n in same)
               / max(1, len(same) * length))
    check(density > 0.6,
          f"{length}-digit numbers are still mostly target digits ({density:.0%})",
          f"only {density:.0%}")
check(len(set(sample)) > 500, "the numbers are varied, not a short cycle",
      f"only {len(set(sample))} distinct in 3000")


# ── the real drawings: the regression that counts ────────────────────────────
head("real hand-drawn digits (scripts/fixtures/real_digits.json)")
fixtures = json.loads((HERE / "fixtures" / "real_digits.json").read_text(encoding="utf-8"))
check(len(fixtures) >= 6, f"{len(fixtures)} real samples on file")
wrong = []
for f in fixtures:
    strokes = [[tuple(p) for p in s] for s in f["strokes"]]
    v = judge_shape(strokes, f["expect"])
    ok = v.verdict == f["truth"]
    if not ok:
        wrong.append(f"{f['ref']} want {f['expect']}: expected {f['truth']}, got "
                     f"{v.verdict} (own {v.own_score:.4f} / mirror {v.mirror_score:.4f})")
    check(ok, f"{f['ref']}: a real {f['expect']} drawn by hand reads as {f['truth']}",
          wrong[-1] if wrong else "")
check(not wrong, "every real drawing on file is judged correctly",
      "; ".join(wrong))


# ── the shape judge, on synthetic drawings ───────────────────────────────────
head("synthetic: clean and mirrored glyphs")
for d in range(10):
    v = judge_shape(draw(d), d)
    check(v.verdict == PASS and v.facing in (UPRIGHT, TIED),
          f"a clean {d} is not called back to front", f"got {v.verdict}/{v.facing}")

for d in range(10):
    v = judge_shape(draw(d, mirror=True), d)
    want = PASS if d in SYMMETRIC else BACKWARDS
    check(v.verdict == want,
          f"a mirrored {d} reads as "
          + ("still fine (it is symmetric)" if d in SYMMETRIC else "back to front"),
          f"got {v.verdict}")

check(SYMMETRIC == frozenset({0, 8}), "only 0 and 8 count as their own mirror",
      f"got {sorted(SYMMETRIC)}")

head("synthetic: a real hand's worth of wobble")
false_backwards: list[str] = []
passes = total = 0
for wobble in (0.010, 0.020, 0.030, 0.045, 0.060):
    for d in range(10):
        for seed in range(8):
            scale = random.Random(seed * 31 + d).uniform(0.75, 1.25)
            v = judge_shape(draw(d, seed=seed, wobble=wobble, scale=scale), d)
            total += 1
            passes += v.verdict == PASS
            if v.verdict == BACKWARDS:
                false_backwards.append(f"{d} @ wobble {wobble} seed {seed}")
check(not false_backwards,
      "a correct digit is NEVER called back to front, however shaky",
      f"{len(false_backwards)} false accusations: {false_backwards[:6]}")
check(passes / total > 0.97,
      f"shaky-but-correct digits pass ({passes}/{total} = {passes/total:.0%})",
      f"only {passes/total:.0%} passed")

caught = missed = 0
for d in TARGET_DIGITS:
    for wobble in (0.010, 0.025, 0.040):
        for seed in range(8):
            v = judge_shape(draw(d, seed=seed, wobble=wobble, mirror=True), d)
            caught += v.verdict == BACKWARDS
            missed += v.verdict != BACKWARDS
check(caught / (caught + missed) > 0.85,
      f"a reversed 2, 3, 5 or 7 is caught through the wobble ({caught}/{caught+missed})",
      f"only {caught}/{caught+missed} caught")

head("synthetic: size, position and the odd ways a digit gets written")
big = judge_shape(draw(3, scale=2.6, dx=1.0, dy=0.4), 3)
small = judge_shape(draw(3, scale=0.4, dx=0.1, dy=0.1), 3)
check(big.verdict == PASS and small.verdict == PASS,
      "the same 3 passes drawn huge or tiny, anywhere in the box",
      f"big={big.verdict} small={small.verdict}")
for label, variant, digit in (("a crossed 7", GLYPHS[7][1], 7),
                              ("a plain stick 1", GLYPHS[1][1], 1)):
    strokes = [[(40 + x * 150, 20 + y * 190) for x, y in s] for s in variant.strokes]
    check(judge_shape(strokes, digit).verdict == PASS, f"{label} passes",
          f"got {judge_shape(strokes, digit).verdict}")

check(judge_shape([], 3).verdict == BLANK, "an untouched box is blank, not wrong")
check(judge_shape([[(50.0, 50.0)]], 5).verdict == BLANK,
      "a single click is blank, not wrong")


# ── what the shape judge does NOT claim ──────────────────────────────────────
head("the boundary between the two judges")
# Drawing a 3 when a 5 was asked for is NOT the shape judge's to catch. It reports on
# facing alone, so an upright 3 is "not back to front" — which is true, and all it
# said. Identity belongs to Claude, and where there is no backend the question goes
# unasked. Pinning that here stops the open-set reading creeping back into the verdict.
v = judge_shape(draw(3), 5)
check(v.verdict != BACKWARDS,
      "an upright 3 offered as a 5 is not reported as a reversal (it isn't one)",
      f"got {v.verdict}")
check(bool(v.nearest) and v.nearest[0][1] == 3,
      "…but the open-set reading is still RECORDED, for the audit trail",
      f"nearest={v.nearest[:1]}")

head("the audit record")
v = judge_shape(draw(7, mirror=True), 7)
j = v.to_json()
check(set(j) >= {"expect", "verdict", "read", "mirrored", "why", "shape", "claude",
                 "claude_note", "decided_by"},
      "every verdict carries a full audit block", f"keys: {sorted(j)}")
check(set(j["shape"]) >= {"facing", "own_score", "mirror_score", "facing_margin",
                          "nearest"},
      "…including both scores the facing decision was made from",
      f"shape keys: {sorted(j['shape'])}")
check(j["shape"]["facing"] == MIRRORED and j["claude"] is None
      and j["decided_by"] == "shape",
      "a digit settled offline says so, and shows no second opinion",
      f"got {j['shape']['facing']}/{j['claude']}/{j['decided_by']}")
# The bug that started all this: Claude's answer used to overwrite the shape reading,
# so a veto left no trace. The fields are separate now and must stay separate.
v2 = DigitVerdict(7, PASS)
v2.facing, v2.own_score, v2.mirror_score = MIRRORED, 0.0767, 0.0354
v2.claude = {"digit": 7, "mirrored": False, "unclear": False}
v2.decided_by = "shape+claude"
k = v2.to_json()
check(k["shape"]["facing"] == MIRRORED and k["claude"]["mirrored"] is False,
      "a disagreement between the two judges survives in the record, both sides intact",
      f"got {k}")


# ── what actually counts as wrong ────────────────────────────────────────────
head("what Warden will and will not mark him down for")


def marked(expect: int, verdict: str, read=None) -> DigitVerdict:
    """Run one finding through the marking policy and hand back the result."""
    v = DigitVerdict(expect, verdict, read=read, mirrored=(verdict == BACKWARDS))
    if verdict == BACKWARDS:
        v.facing = MIRRORED
    apply_marking_policy(v)
    if v.verdict != PASS:
        v.why = coach(v)
    return v


# A reversal is the thing this page is for, and it only counts on the four digits he
# actually turns round. A backwards 9 is real and is recorded, but he is not marked
# down for it — it is not what he is here to fix.
for d in TARGET_DIGITS:
    check(marked(d, BACKWARDS).verdict == BACKWARDS,
          f"a reversed {d} is marked wrong — it is one of the four he practises")
for d in (0, 1, 4, 6, 8, 9):
    v = marked(d, BACKWARDS)
    check(v.verdict == PASS, f"a reversed {d} is NOT marked wrong — not one of the four",
          f"got {v.verdict}")
    check(v.facing == MIRRORED and bool(v.excused),
          f"…but the reversed {d} is still recorded, with the reason it was let through",
          f"facing={v.facing} excused={v.excused!r}")

# The bar on the other six is deliberately low: if it could be the digit, it passes.
check(marked(5, UNREADABLE).verdict == UNREADABLE,
      "an unreadable 5 is marked wrong — it is a digit he is drilling")
check(marked(6, UNREADABLE).verdict == PASS,
      "an unreadable 6 passes — the bar on the others is low on purpose",
      f"got {marked(6, UNREADABLE).verdict}")

# Two things are not handwriting judgements, so they fail on any digit at all.
for d in (3, 9):
    check(marked(d, BLANK).verdict == BLANK,
          f"an empty box where a {d} should be is a missing answer, not a low bar")
    check(marked(d, WRONG_DIGIT, read=1).verdict == WRONG_DIGIT,
          f"writing something else where a {d} should be is a miss on any digit")

# The wording: a reversal has to say so, in the words he needs to recognise.
say = marked(3, BACKWARDS).why
check("back to front" in say, "a reversal is told to him as 'back to front'", say)
check(say.startswith("Your 3 is back to front"),
      "…and leads with it, rather than burying it after the advice", say)
check("back to front" not in marked(3, WRONG_DIGIT, read=9).why,
      "a plain wrong digit is NOT described as a reversal",
      marked(3, WRONG_DIGIT, read=9).why)

# The policy runs after the judges, so it never changes what they found.
v = marked(9, BACKWARDS)
check(v.to_json()["shape"]["facing"] == MIRRORED and v.to_json()["verdict"] == PASS,
      "an excused finding shows up in the audit as found-but-excused",
      f"{v.to_json()['shape']['facing']} / {v.to_json()['verdict']}")


# ── holding the answer back ──────────────────────────────────────────────────
head("when Warden says only how many are wrong")
for nudge, tries, wrong, want, why in [
    (True,  1, 1, True,  "one wrong on a nudge number's first check is held back"),
    (True,  1, 2, True,  "so are two"),
    (True,  1, NUDGE_MAX_WRONG + 1, False,
     f"more than {NUDGE_MAX_WRONG} is a guessing game, so it is marked instead"),
    (True,  1, 0, False, "nothing is held back when the whole number is right"),
    (True,  2, 1, False, "the SECOND check always tells him which — he cannot get stuck"),
    (True,  5, 1, False, "…and every check after that"),
    (False, 1, 1, False, "a normal number is marked straight away"),
]:
    check(should_hold_back(nudge, tries, wrong) is want, why,
          f"nudge={nudge} try={tries} wrong={wrong} gave "
          f"{should_hold_back(nudge, tries, wrong)}")


# ── the day's tallies count NUMBERS, not checks ──────────────────────────────
head("the score, when a number takes two goes")
import tempfile  # noqa: E402
from warden.db import DB  # noqa: E402

db = DB(str(Path(tempfile.mkdtemp(prefix="warden-practice-")) / "t.db"))
V = lambda *pairs: [{"expect": e, "verdict": v} for e, v in pairs]
# one nudged number, got wrong then corrected
db.add_practice_attempt(task_id="A", try_no=1, day="D", subject="luke", number=357,
                        words="x", passed=False, held_back=True, strokes=[],
                        digits=V((3, "pass"), (5, "backwards"), (7, "pass")))
db.add_practice_attempt(task_id="A", try_no=2, day="D", subject="luke", number=357,
                        words="x", passed=True, strokes=[],
                        digits=V((3, "pass"), (5, "pass"), (7, "pass")))
# one right first time, one never got right
db.add_practice_attempt(task_id="B", try_no=1, day="D", subject="luke", number=573,
                        words="x", passed=True, strokes=[],
                        digits=V((5, "pass"), (7, "pass"), (3, "pass")))
db.add_practice_attempt(task_id="C", try_no=1, day="D", subject="luke", number=235,
                        words="x", passed=False, strokes=[],
                        digits=V((2, "backwards"), (3, "pass"), (5, "pass")))
st = db.practice_day("luke", "D")
check(st["tried"] == 3, "a number checked twice is ONE number tried, not two",
      f"tried={st['tried']}")
check(st["checks"] == 4, "…while every check is still kept", f"checks={st['checks']}")
check(st["right"] == 2, "a number he went back and fixed counts as right",
      f"right={st['right']}")
check(st["first_time"] == 1, "…but only the clean one counts as first time",
      f"first_time={st['first_time']}")
check(st["corrected"] == 1, "…and the fix is counted separately",
      f"corrected={st['corrected']}")
check(st["reversals"] == 2,
      "a digit written backwards still counts even after he corrects it",
      f"reversals={st['reversals']}")
check(st["digits"]["5"]["backwards"] == 1 and st["digits"]["5"]["right"] == 3,
      "the per-digit breakdown spans every check", f"5: {st['digits']['5']}")


# ── report ───────────────────────────────────────────────────────────────────
def main() -> int:
    failed = 0
    for ok, why, detail in checks:
        if ok is None:
            print(f"\n── {why} " + "─" * max(0, 58 - len(why)))
            continue
        failed += not ok
        print(("  PASS  " if ok else "  FAIL  ") + why
              + ("" if ok else f"\n          {detail}"))
    total = sum(1 for c in checks if c[0] is not None)
    print(f"\n{total - failed}/{total} "
          + ("ALL PASS" if not failed else f"— {failed} FAILED"))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
