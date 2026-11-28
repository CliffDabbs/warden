"""Timeouts — a service taken away from a child for a run of days (warden/timeouts.py).

Parents only, the lot: the reads carry the reason a parent gave and the record of every
change (`_ADMIN_READ_EXACT` in auth.py), and the writes are writes. The child's own view
— what, and until when — rides on `/api/practice/today`; the dashboard's badges on
`/api/state`.
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from ..auth import actor

router = APIRouter()


class StartBody(BaseModel):
    subject: str
    service: str
    days: int = Field(5, ge=1, le=365)
    reason: str = ""


class ChangeBody(BaseModel):
    days: int = Field(..., ge=-365, le=365)     # +1 adds a day, -1 takes one off
    why: str = ""


class EndBody(BaseModel):
    why: str = ""


def _svc(request: Request):
    tmo = getattr(request.app.state.ctx, "timeouts", None)
    if tmo is None:
        raise HTTPException(503, "timeouts not available")
    return tmo


def _listing(tmo) -> dict:
    cfg = tmo.ctx.config.timeouts
    return {
        "timeouts": tmo.view(parent=True),
        "ended": tmo.recent(),
        "config": {"work_rule": cfg.work_rule, "extend_at": cfg.extend_at,
                   "extend_days": cfg.extend_days, "default_days": cfg.default_days},
        "today_done": tmo.work_done(),
    }


@router.get("/timeouts")
async def list_timeouts(request: Request) -> dict:
    """Every timeout in force, with reasons and history; the recently ended; the
    settings; and whether the work rule has judged today's work done."""
    return _listing(_svc(request))


@router.post("/timeouts")
async def start_timeout(body: StartBody, request: Request) -> dict:
    tmo = _svc(request)
    try:
        t = await tmo.start_timeout(body.subject, body.service, body.days, body.reason,
                                    actor(request))
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {**_listing(tmo), "started": t.id}


@router.post("/timeouts/{tid}/change")
async def change_timeout(tid: str, body: ChangeBody, request: Request) -> dict:
    tmo = _svc(request)
    try:
        await tmo.change(tid, body.days, actor(request), body.why)
    except KeyError:
        raise HTTPException(404, "no such timeout, or it has ended")
    except ValueError as e:
        raise HTTPException(400, str(e))
    return _listing(tmo)


@router.post("/timeouts/{tid}/end")
async def end_timeout(tid: str, body: Optional[EndBody], request: Request) -> dict:
    tmo = _svc(request)
    try:
        await tmo.end_timeout(tid, actor(request), (body.why if body else ""))
    except KeyError:
        raise HTTPException(404, "no such timeout, or it has ended")
    return _listing(tmo)
