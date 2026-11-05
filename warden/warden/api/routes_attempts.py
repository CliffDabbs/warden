"""Attempts — who tried to reach which service, read off AdGuard's query log.

A read-only projection of what warden/querylog.py has counted: no audit, no
after_change. Parent-only (auth.py `_ADMIN_READ_EXACT`): it is a record of what each
device in the house has been looking up, and a list of "not managed, got through"
rows is a map of how to get round the blocks — neither is for the kids.
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request

router = APIRouter()


@router.get("/attempts")
async def get_attempts(request: Request, hours: int = 24) -> dict:
    """Every (device, service) pair in the last `hours`, every device, and the silent ones.

    `hours` is clamped to 1 .. querylog.keep_days x 24. Answers from Warden's own tally
    even when AdGuard is unreachable — names then fall back to what was stored.
    """
    ctx = request.app.state.ctx
    if ctx.querylog is None:
        raise HTTPException(503, "query-log collector not available")
    hours = max(1, min(int(hours), 24 * max(1, ctx.config.querylog.keep_days)))
    return await ctx.querylog.report(hours)
