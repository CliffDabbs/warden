"""The scanned handwriting page — what Warden made of each page, and a parent's say.

Parents only, the lot (see `_ADMIN_READ_PREFIX` in auth.py): these carry the page
images and the transcripts of what he wrote, which is his business and his parents',
not every device on the LAN's. Luke's own view of the day — done or not, and why not —
is `/api/practice/today`, which carries neither.
"""
from __future__ import annotations

from datetime import timedelta

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel

from ..auth import actor

router = APIRouter()


class DecideBody(BaseModel):
    note: str = ""


def _svc(request: Request):
    svc = getattr(request.app.state.ctx, "handwriting", None)
    if svc is None:
        raise HTTPException(503, "handwriting service not available")
    return svc


def _page(svc, page: dict) -> dict:
    return {**page, "image": svc.image_path(page["id"]).exists()}


@router.get("/handwriting/pages")
async def pages(request: Request, days: int = 14) -> dict:
    """Every page from the last `days` days, newest first, with what was read."""
    svc = _svc(request)
    days = max(0, min(days, 120))
    since = (svc.today() - timedelta(days=days)).isoformat()
    return {"status": svc.status(), "today": svc.day_view(),
            "passage": svc.passage_info(svc.today()),
            "extra": svc.extra_info(),          # the A4 page for a day off a timeout
            "spot": svc.spot_info(svc.today()),
            "spot_attempts": svc.spot_attempts(days + 1),    # the same days as the pages
            # which kinds of challenge are in rotation, and what Atom says behind that
            "challenge": svc.challenge_info(svc.today()),
            # the neatness bar, and how his pages have measured up against it
            "quality": svc.quality_info(),
            "pages": [_page(svc, p) for p in
                      svc.ctx.db.handwriting_recent(svc.subject, since)]}


@router.get("/handwriting/pages/{page_id}/image")
async def image(page_id: int, request: Request) -> Response:
    p = _svc(request).image_path(page_id)
    if not p.exists():
        raise HTTPException(404, "no image for that page")
    return Response(p.read_bytes(), media_type="image/jpeg",
                    headers={"Cache-Control": "private, max-age=86400"})


@router.post("/handwriting/pages/{page_id}/accept")
async def accept(page_id: int, body: DecideBody, request: Request) -> dict:
    try:
        return _page(_svc(request), await _svc(request).decide(
            page_id, True, actor(request), body.note.strip()[:300]))
    except KeyError:
        raise HTTPException(404, "no such page")


@router.post("/handwriting/pages/{page_id}/reject")
async def reject(page_id: int, body: DecideBody, request: Request) -> dict:
    try:
        return _page(_svc(request), await _svc(request).decide(
            page_id, False, actor(request), body.note.strip()[:300]))
    except KeyError:
        raise HTTPException(404, "no such page")


@router.post("/handwriting/pages/{page_id}/reread")
async def reread(page_id: int, request: Request) -> dict:
    svc = _svc(request)
    if not svc.image_path(page_id).exists():
        raise HTTPException(409, "nothing stored to read for that page")
    try:
        return _page(svc, await svc.reread(page_id))
    except KeyError:
        raise HTTPException(404, "no such page")


@router.post("/handwriting/poll")
async def poll(request: Request) -> dict:
    """Look in the scanner folder now rather than at the next poll."""
    svc = _svc(request)
    new = await svc.poll()
    return {"new": new, "status": svc.status()}
