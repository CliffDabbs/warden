"""Devices — every device on the network, what Warden makes of each, and a parent's levers.

The dashboard thinks in groups; this thinks in devices:

  * the managed ones, with their services one by one, so a parent can unblock ONE
    service on ONE device ("Disney+ on the Living Room TV") until the 8pm reset or for
    two hours (overrides.py);
  * what each managed device IS — its MAC address(es) and hostname — and any warning
    that it isn't where AdGuard thinks it is (devicewatch.py), with the fix one click
    away;
  * everything else on the network, "to sort": bring it under control in a group, or
    say it's fine to leave alone.

Every mutation here is a POST/DELETE, so auth.py's method gate covers it — parents
only. Same contract as routes_actions: mutate, then audit + push, attributed to the
account that got past the gate (the keepers do the audit/push themselves).
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from ..auth import actor
from ..overrides import UNTIL

router = APIRouter()


class UnblockBody(BaseModel):
    client: str
    services: list[str] = Field(default_factory=list)     # empty = all of its group's
    until: str = "reset"                                  # reset | 2h
    # open a switch a timeout holds, on this one device, for this while (named
    # services only — "all" never does); the row records which timeout
    despite: bool = False


class ReblockBody(BaseModel):
    client: str
    services: list[str] = Field(default_factory=list)     # empty = all its unblocks


class ManageBody(BaseModel):
    group: str
    ip: str = ""                 # an unknown address, to become a new AdGuard client…
    name: str = ""
    client: str = ""             # …or an existing AdGuard client to bring into the group


class IgnoreBody(BaseModel):
    key: str                     # mac:aa:bb:… | ip:10.7.11.5
    note: str = ""


class MoveBody(BaseModel):
    client: str
    ip: str


def _ctx(request: Request):
    return request.app.state.ctx


async def _guard(op):
    try:
        return await op
    except ValueError as e:
        raise HTTPException(400, str(e))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(502, f"{type(e).__name__}: {e}")


@router.get("/devices")
async def list_devices(request: Request) -> dict:
    ctx = _ctx(request)
    by_client: dict[str, list] = {}
    for u in ctx.db.list_unblocks():
        by_client.setdefault(u.client, []).append(u)
    devices = await ctx.adguard.list_devices(by_client)
    watch = await ctx.devicewatch.view() if ctx.devicewatch else {}
    groups = {g.name: [{"id": s.id, "name": s.name, "icon": s.icon}
                       for s in ctx.config.services_for_group(g.name)]
              for g in ctx.config.groups}
    return {
        "devices": [{**d.model_dump(mode="json"),
                     "identity": (watch.get("identity") or {}).get(d.name)}
                    for d in devices],
        "groups": groups,
        "until": list(UNTIL),
        **{k: v for k, v in watch.items() if k != "identity"},
    }


@router.post("/devices/unblock")
async def unblock(body: UnblockBody, request: Request) -> dict:
    ctx = _ctx(request)
    rows = await _guard(ctx.unblocks.unblock(body.client, body.services, body.until,
                                             actor(request), despite=body.despite))
    return {"ok": True, "unblocks": [r.model_dump() for r in rows]}


@router.delete("/devices/unblock")
async def reblock(body: ReblockBody, request: Request) -> dict:
    ctx = _ctx(request)
    changed = await _guard(ctx.unblocks.reblock(body.client, body.services, actor(request)))
    return {"ok": True, "changed": changed}


@router.post("/devices/manage")
async def manage(body: ManageBody, request: Request) -> dict:
    ctx = _ctx(request)
    return await _guard(ctx.devicewatch.manage(ip=body.ip, group=body.group, name=body.name,
                                               client=body.client, who=actor(request)))


@router.post("/devices/ignore")
async def ignore(body: IgnoreBody, request: Request) -> dict:
    ctx = _ctx(request)
    await _guard(ctx.devicewatch.ignore(body.key, body.note, actor(request)))
    return {"ok": True}


@router.delete("/devices/ignore")
async def unignore(body: IgnoreBody, request: Request) -> dict:
    ctx = _ctx(request)
    await _guard(ctx.devicewatch.unignore(body.key, actor(request)))
    return {"ok": True}


@router.post("/devices/move")
async def move(body: MoveBody, request: Request) -> dict:
    ctx = _ctx(request)
    return await _guard(ctx.devicewatch.move(body.client, body.ip, actor(request)))


@router.post("/devices/watch")
async def watch_now(request: Request) -> dict:
    """Look now — read the leases, follow, re-check — rather than at the next poll."""
    ctx = _ctx(request)
    return await _guard(ctx.devicewatch.run())
