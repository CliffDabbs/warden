"""The rules API — trigger → rule → outcome (docs/rules-rework-PLAN.md §7).

Stored and served as "automations" (the IF part of each one is called its `rule`, so
the whole thing needs a different name in code). In the UI they are simply Rules.

Everything that changes state is a POST/PUT/DELETE, so `auth.py`'s method-based gate
covers it automatically; no route here needs its own check.
"""
from __future__ import annotations

from typing import Any, Optional
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from ..auth import actor
from ..models import utcnow
from ..rules.v2.spec import Automation, Evaluation

router = APIRouter()


# ── request bodies ───────────────────────────────────────────────────────────
class DescribeBody(BaseModel):
    text: str
    id: Optional[str] = None


class TestBody(BaseModel):
    """Test a spec that may never have been saved — that is the point of it."""
    automation: dict[str, Any] = Field(default_factory=dict)
    part: str = "all"                      # all | trigger | guard | rule | outcome
    branch: str = "when_true"


class SaveBody(BaseModel):
    automation: dict[str, Any]


class ToggleBody(BaseModel):
    enabled: Optional[bool] = None


# ── helpers ──────────────────────────────────────────────────────────────────
def _engine(request: Request):
    engine = getattr(request.app.state.ctx, "engine", None)
    if engine is None:
        raise HTTPException(status_code=503, detail="the rules engine is not available")
    return engine


def _parse(payload: dict[str, Any], *, new: bool = False) -> Automation:
    data = dict(payload or {})
    if new or not data.get("id"):
        data["id"] = data.get("id") or uuid4().hex[:8]
    try:
        return Automation.model_validate(data)
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"not a valid automation: {e}")


def _shape(auto: Automation) -> dict:
    """An automation plus the derived bits the card shows but does not store."""
    out = auto.model_dump(mode="json")
    out["hold_policy"] = auto.hold_policy()
    out["act_mode"] = auto.trigger.act_mode()
    out["uses_model"] = auto.uses_model()
    return out


# ── the collection ───────────────────────────────────────────────────────────
@router.get("/automations")
async def list_automations(request: Request) -> dict:
    ctx = request.app.state.ctx
    _engine(request)
    autos = ctx.db.list_automations()
    return {
        # A written part needs a backend; with none, say so once here rather than
        # letting every automation fail the same way at its own wake-up.
        "llm": bool(ctx.compiler and ctx.compiler.has_llm()),
        "automations": [_shape(a) for a in autos],
    }


@router.post("/automations")
async def create_automation(body: SaveBody, request: Request) -> dict:
    ctx = request.app.state.ctx
    engine = _engine(request)
    auto = _parse(body.automation, new=True)
    if ctx.db.get_automation(auto.id) is not None:
        raise HTTPException(status_code=409, detail=f"automation {auto.id} already exists")
    auto.created_at = auto.created_at or utcnow().isoformat()
    ctx.db.upsert_automation(auto)
    await ctx.audit(actor(request), "automation_create", auto.name or auto.id,
                    (auto.origin_text or "")[:200])
    await _rearm(engine, auto.id)
    return _shape(ctx.db.get_automation(auto.id) or auto)


@router.get("/automations/catalog")
async def get_catalog(request: Request) -> dict:
    """Facts, comparators, groups, services, categories, devices — what the pickers
    offer and what a written part may name."""
    return await _engine(request).catalog()


@router.post("/automations/describe")
async def describe(body: DescribeBody, request: Request) -> dict:
    """One sentence -> a DRAFT split into trigger / rule / outcome. Saves nothing."""
    ctx = request.app.state.ctx
    engine = _engine(request)
    facts = None
    try:
        from ..rules.v2.facts import FactSnapshot
        facts = await FactSnapshot.build(ctx)
    except Exception:
        pass                      # a draft without live values is still worth having
    auto = await engine.describer.describe(body.text, facts, automation_id=body.id)
    return {"automation": _shape(auto), "notes": auto.notes,
            "by": "model" if engine.describer.available() else "builtin-parser"}


@router.post("/automations/test")
async def test_spec(body: TestBody, request: Request) -> dict:
    """Decide a spec — saved or not — and apply nothing.

    It can answer one part at a time: is this rule true, what would this outcome do,
    when would this trigger look next.
    """
    engine = _engine(request)
    auto = _parse(body.automation)
    if body.part not in ("all", "trigger", "guard", "rule", "outcome"):
        raise HTTPException(status_code=400, detail=f"unknown part: {body.part}")
    try:
        return await engine.test_spec(auto, body.part, body.branch)
    except Exception as e:
        raise HTTPException(status_code=400,
                            detail=f"could not test this: {type(e).__name__}: {e}")


# ── one automation ───────────────────────────────────────────────────────────
@router.get("/automations/{aid}")
async def get_automation(aid: str, request: Request) -> dict:
    auto = request.app.state.ctx.db.get_automation(aid)
    if auto is None:
        raise HTTPException(status_code=404, detail=f"no such automation: {aid}")
    return _shape(auto)


@router.put("/automations/{aid}")
async def update_automation(aid: str, body: SaveBody, request: Request) -> dict:
    ctx = request.app.state.ctx
    engine = _engine(request)
    existing = ctx.db.get_automation(aid)
    if existing is None:
        raise HTTPException(status_code=404, detail=f"no such automation: {aid}")
    payload = dict(body.automation or {})
    payload["id"] = aid
    auto = _parse(payload)
    auto.created_at = existing.created_at
    # The decisions belong to the OLD wording. A trigger that changed must re-plan, and
    # a rule that changed must be re-judged — keeping either would be acting on a plan
    # nothing asked for.
    if auto.trigger.model_dump() != existing.trigger.model_dump():
        auto.plan = None
    else:
        auto.plan = existing.plan
    if auto.rule.model_dump() != existing.rule.model_dump():
        auto.verdict, auto.last_acted_value, auto.last_acted_at = None, None, None
    else:
        auto.verdict = existing.verdict
        auto.last_acted_value = existing.last_acted_value
        auto.last_acted_at = existing.last_acted_at
    ctx.db.upsert_automation(auto)
    await ctx.audit(actor(request), "automation_update", auto.name or aid,
                    "edited" + ("" if auto.plan else " (re-planning)"))
    await _rearm(engine, aid)
    return _shape(ctx.db.get_automation(aid) or auto)


@router.post("/automations/{aid}/toggle")
async def toggle_automation(aid: str, request: Request,
                            body: Optional[ToggleBody] = None) -> dict:
    ctx = request.app.state.ctx
    engine = _engine(request)
    auto = ctx.db.get_automation(aid)
    if auto is None:
        raise HTTPException(status_code=404, detail=f"no such automation: {aid}")
    auto.enabled = (not auto.enabled) if (body is None or body.enabled is None) \
        else bool(body.enabled)
    ctx.db.upsert_automation(auto)
    await ctx.audit(actor(request), "automation_toggle", auto.name or aid,
                    "enabled" if auto.enabled else "disabled")
    await _rearm(engine, aid)
    return _shape(auto)


@router.delete("/automations/{aid}")
async def delete_automation(aid: str, request: Request) -> dict:
    ctx = request.app.state.ctx
    engine = _engine(request)
    auto = ctx.db.get_automation(aid)
    if auto is None:
        raise HTTPException(status_code=404, detail=f"no such automation: {aid}")
    ctx.db.delete_automation(aid)
    await ctx.audit(actor(request), "automation_delete", auto.name or aid,
                    (auto.origin_text or "")[:200])
    await engine.reload()
    return {"ok": True, "id": aid}


@router.post("/automations/{aid}/run")
async def run_automation(aid: str, request: Request) -> dict:
    """Fire it now.

    Applies for real, exactly as a scheduled firing would. The Test button is the
    dry version.
    """
    ctx = request.app.state.ctx
    engine = _engine(request)
    auto = ctx.db.get_automation(aid)
    if auto is None:
        raise HTTPException(status_code=404, detail=f"no such automation: {aid}")
    ev = await engine.fire(aid, "manual")
    if ev is None:
        raise HTTPException(status_code=404, detail=f"no such automation: {aid}")
    return {"applied": ev.applied,
            "evaluation": ev.model_dump(mode="json"),
            "automation": _shape(ctx.db.get_automation(aid) or auto)}


@router.get("/automations/{aid}/evaluations")
async def evaluations(aid: str, request: Request, limit: int = 20) -> list[Evaluation]:
    """The last few firings, each with why it stopped where it did."""
    return request.app.state.ctx.db.automation_evaluations(aid, limit=max(1, min(limit, 100)))


async def _rearm(engine, aid: str) -> None:
    """Re-plan and re-arm after a change."""
    try:
        await engine.reload()
        await engine._replan(aid)
    except Exception:                 # a bad plan must not fail the save
        pass
