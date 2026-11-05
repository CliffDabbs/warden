"""Number handwriting practice — serve a number, judge what gets drawn for it.

The page this backs is used by a child, not by a parent, so it sits slightly outside
the rest of the API's habits and the differences are deliberate:

* **The answer never goes to the browser.** `/next` sends the number in WORDS and a
  box count; the digits stay on the server against the task id. Judging happens here,
  from the strokes. Since the day's tally is meant to unblock streaming, the tally has
  to be movable only by writing the number, not by editing a response.
* **Recording an attempt is a write that needs no account.** Luke has no Warden
  login. `/attempt` is on the auth module's short list of writes a viewer may make
  (see `_PUBLIC_WRITE` there) — it touches nothing but his own practice log.
* **No `after_change`.** Nothing here moves a switch, so there is no AdGuard snapshot
  to push. The signals it emits push themselves.
"""
from __future__ import annotations

import logging

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from ..practice import GLYPHS, glyph_guide

log = logging.getLogger("warden.practice")

router = APIRouter()

MAX_BOXES = 8            # a number is 3-4 digits; this is slack, not a target


class Box(BaseModel):
    """One drawn digit. `strokes` are [[x, y], ...] in the box's own coordinates —
    the matcher normalises them, so the browser's pixel size does not matter."""
    strokes: list[list[list[float]]] = Field(default_factory=list)
    png: str = ""            # data: URL, only ever read when Claude is consulted


class AttemptBody(BaseModel):
    task_id: str
    boxes: list[Box] = Field(default_factory=list)
    ms: int = 0              # how long the number took, for the record


def _svc(request: Request):
    svc = getattr(request.app.state.ctx, "practice", None)
    if svc is None:
        raise HTTPException(503, "practice service not available")
    return svc


def _subject(request: Request, given: str = "") -> str:
    """Default to the first configured subject — this is a one-child page in practice."""
    subjects = [s.id for s in (request.app.state.ctx.config.subjects or [])]
    if given and given in subjects:
        return given
    return subjects[0] if subjects else "luke"


@router.get("/practice/next")
async def next_number(request: Request, subject: str = "") -> dict:
    """A number to write, in words, plus how many boxes it needs."""
    return _svc(request).next_task(_subject(request, subject))


@router.post("/practice/attempt")
async def attempt(body: AttemptBody, request: Request) -> dict:
    """Judge one written number: a verdict per digit, and today's tally after it."""
    if len(body.boxes) > MAX_BOXES:
        raise HTTPException(400, f"too many boxes ({len(body.boxes)})")
    try:
        return await _svc(request).judge(
            body.task_id, [b.model_dump() for b in body.boxes], ms=max(0, body.ms))
    except KeyError:
        # The server restarted, or the page sat open past the task's life. Not an
        # error worth showing a child — the page just asks for a new number.
        raise HTTPException(409, "that number has expired — here's a new one")


@router.get("/practice/stats")
async def stats(request: Request, subject: str = "") -> dict:
    """Today, the last few attempts, and a fortnight of daily totals."""
    ctx = request.app.state.ctx
    who = _subject(request, subject)
    svc = _svc(request)
    return {
        "today": svc.day_stats(who),
        "recent": ctx.db.practice_recent(who, limit=12),
        "history": ctx.db.practice_history(who, days=14),
        "second_opinion": (lambda ok, why: {"available": ok, "why": why})(
            *svc.claude.available()),
    }


@router.get("/practice/glyphs")
async def glyphs() -> dict:
    """The taught form of every digit, as stroke paths in a unit box.

    The same paths the matcher judges against, so the "this is how a 7 goes" guide the
    page animates cannot drift away from what the page will accept.
    """
    return {"glyphs": {str(d): glyph_guide(d) for d in sorted(GLYPHS)}}


@router.get("/practice/today")
async def today(request: Request, subject: str = "") -> dict:
    """The day's three pieces of work, for the strip at the top of the Numbers page.

    A guide for Luke, not the decision: whether screens come on is the rule's call
    (it judges Atom on the week's pace, not today's islands). What this does is tell
    him which of the three is still outstanding, and — for the scanned page, which
    otherwise vanishes into a scanner without a word — why it didn't count.
    """
    ctx = request.app.state.ctx
    who = _subject(request, subject)
    hw = getattr(ctx, "handwriting", None)
    if hw is not None and hw.subject == who:
        # A model-written passage is written the first time it is needed, and kept: the
        # first visit of a new writing day may wait a few seconds for it.
        await hw.ensure_passage(hw.today())

    def sig(key: str):
        s = ctx.bus.get(key)
        return None if s is None else s.value

    done_i, due_i = sig(f"atom.{who}.islands_completed_today"), sig(f"atom.{who}.islands_due_today")
    atom = {"completed": done_i, "due": due_i,
            "done": (done_i >= due_i) if isinstance(done_i, (int, float))
            and isinstance(due_i, (int, float)) else None}
    stats = _svc(request).day_stats(who)
    target = _svc(request).target()
    check = getattr(ctx, "checknow", None)
    return {
        "subject": who,
        "atom": atom,
        "numbers": {"right": stats["right"], "target": target,
                    "done": stats["right"] >= target},
        "handwriting": hw.today_view() if hw and hw.subject == who else None,
        "check": check.status(who) if check is not None else None,
    }


@router.post("/practice/check-now")
async def check_now(request: Request, subject: str = "") -> dict:
    """His "check now" button: re-read his sources, then wake the rules waiting on his
    work (checknow.py). Public, like /attempt — and like it, it cannot assert anything:
    the rules decide exactly as they would at their next look."""
    check = getattr(request.app.state.ctx, "checknow", None)
    if check is None:
        raise HTTPException(503, "check-now not available")
    return await check.run(_subject(request, subject))
