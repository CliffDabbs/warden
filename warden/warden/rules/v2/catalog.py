"""The vocabulary the builder's dropdowns and the sentence-splitter both read.

One source of truth for "what can I name in an automation": which facts exist and what
they currently say, which comparators suit each type, which groups, services,
categories, devices and host services can be acted on.

The UI renders its pickers from this, and `describe.py` puts the same list in the
splitter's prompt — so a drafted automation can only mention things that really exist,
and the person editing it afterwards sees exactly the same choices.
"""
from __future__ import annotations

from typing import Any, Optional

# Comparators worth offering per fact type. `present`/`missing` are on everything
# because "has this been collected at all?" is a real question to ask of a scraper.
COMPARATORS: dict[str, list[str]] = {
    "bool":   ["is", "is_not", "present", "missing"],
    "number": ["==", "!=", ">", ">=", "<", "<=", "present", "missing"],
    "string": ["==", "!=", "in", "present", "missing"],
    "any":    ["is", "is_not", "==", "!=", ">", ">=", "<", "<=", "present", "missing"],
}

# How each comparator reads in the builder, so a row says something a person can check
# at a glance rather than "op: >=".
COMPARATOR_LABELS = {
    "is": "is true", "is_not": "is false", "==": "equals", "!=": "is not",
    ">": "is more than", ">=": "is at least", "<": "is less than",
    "<=": "is at most", "in": "is one of", "present": "has a value",
    "missing": "has no value",
}

TRIGGER_KINDS = [
    {"kind": "at", "label": "At a time", "hint": "20:00, optionally only on some days"},
    {"kind": "every", "label": "Every so often", "hint": "every 60 min between 16:00 and 19:00"},
    {"kind": "on_fact", "label": "When a fact changes", "hint": "atom.luke.on_track"},
    {"kind": "cron", "label": "Cron", "hint": "the escape hatch: 0 20 * * *"},
    {"kind": "manual", "label": "Only by hand", "hint": "never fires on its own"},
]

# What a picked outcome row can aim at. Each resolves at FIRE time, which is the point:
# a category picks up a service added to config next month with no edit here.
SELECTOR_SCOPES = [
    {"scope": "groups", "label": "whole group(s)", "needs": ["groups"]},
    {"scope": "service", "label": "one service, in group(s)", "needs": ["service", "groups"]},
    {"scope": "category", "label": "a category of services, in group(s)",
     "needs": ["category", "groups"]},
    {"scope": "client", "label": "one device", "needs": ["client"]},
    {"scope": "device_of", "label": "a person's devices", "needs": ["device_of"]},
]

_MAX_PATH_DEPTH = 3


def _scalar_paths(obj: Any, prefix: str, depth: int = 0,
                  out: Optional[list[str]] = None) -> list[str]:
    """Dotted paths to the scalar leaves of a source's state of play.

    Bounded in depth and skipping lists, because the point is a browsable menu for the
    picker, not a dump — a rule that needs to reach deeper is better written as words
    and left to the judge, which gets the whole state anyway.
    """
    out = [] if out is None else out
    if depth >= _MAX_PATH_DEPTH or not isinstance(obj, dict):
        return out
    for key, value in obj.items():
        if key in ("data_quality",):
            continue
        path = f"{prefix}.{key}"
        if isinstance(value, (str, int, float, bool)) or value is None:
            out.append(path)
        elif isinstance(value, dict):
            _scalar_paths(value, path, depth + 1, out)
    return out


def build(ctx, facts=None) -> dict:
    """The whole vocabulary. `facts` (a FactSnapshot) adds live values when given."""
    cfg = ctx.config
    describes = {d.key: d for d in cfg.signals}

    signals: list[dict] = []
    seen: set[str] = set()
    live_by_key = {}
    if facts is not None:
        live_by_key = {s["key"]: s for s in facts.signals}
    for key, defn in describes.items():
        live = live_by_key.get(key)
        stype = defn.type.value if hasattr(defn.type, "value") else str(defn.type)
        signals.append({
            "key": key, "describe": defn.describe, "type": stype,
            "source": defn.source, "subject": defn.subject,
            "value": (live or {}).get("value"),
            "known": live is not None,
            "comparators": COMPARATORS.get(stype, COMPARATORS["any"]),
        })
        seen.add(key)
    # signals nothing declared but something emitted anyway (practice writes some)
    for key, live in sorted(live_by_key.items()):
        if key in seen:
            continue
        stype = live.get("type") or "any"
        signals.append({
            "key": key, "describe": live.get("describe", ""), "type": stype,
            "source": live.get("source"), "subject": live.get("subject"),
            "value": live.get("value"), "known": True, "undeclared": True,
            "comparators": COMPARATORS.get(stype, COMPARATORS["any"]),
        })

    source_paths: list[dict] = []
    if facts is not None:
        for key, state in sorted(facts.sources.items()):
            paths = sorted(_scalar_paths(state, key))
            if paths:
                source_paths.append({"source": key, "paths": paths[:80],
                                     "truncated": len(paths) > 80})

    categories = sorted({s.category for s in cfg.services if getattr(s, "category", None)})
    devices: list[dict] = []
    if facts is not None:
        by_name = {}
        for g in facts.snapshot.groups:
            for c in g.clients:
                by_name[c.name] = {"name": c.name, "group": g.name, "subject": c.subject}
        devices = sorted(by_name.values(), key=lambda d: d["name"].lower())
    else:
        devices = [{"name": c.name, "group": c.group, "subject": c.subject}
                   for c in cfg.clients]

    return {
        "facts": signals,
        "source_paths": source_paths,
        "comparators": COMPARATORS,
        "comparator_labels": COMPARATOR_LABELS,
        "trigger_kinds": TRIGGER_KINDS,
        "selector_scopes": SELECTOR_SCOPES,
        "groups": [g.name for g in cfg.groups],
        "services": [{"id": s.id, "name": s.name,
                      "category": getattr(s, "category", None),
                      "groups": list(s.groups)} for s in cfg.services],
        "categories": categories,
        "devices": devices,
        "subjects": [{"id": s.id, "name": s.name} for s in cfg.subjects],
        "host_services": [{"id": m.id, "name": m.name, "description": m.description}
                          for m in cfg.managed_services],
        "states": ["allowed", "blocked"],
    }


def prompt_reference(cat: dict) -> str:
    """The same vocabulary, compact, for the splitter's prompt."""
    lines = ["FACTS (name these exactly):"]
    for f in cat["facts"]:
        val = f"  = {f['value']!r}" if f.get("known") else "  (no value yet)"
        lines.append(f"  {f['key']} [{f['type']}]{val}"
                     + (f" — {f['describe']}" if f["describe"] else ""))
    for sp in cat.get("source_paths", []):
        lines.append(f"  paths into the {sp['source']} source's state of play:")
        lines.append("    " + ", ".join(sp["paths"][:25])
                     + (" …" if sp.get("truncated") or len(sp["paths"]) > 25 else ""))
    lines.append("GROUPS: " + ", ".join(cat["groups"]))
    lines.append("SERVICES: " + ", ".join(
        f"{s['id']}" + (f" (category {s['category']})" if s["category"] else "")
        for s in cat["services"]))
    if cat["categories"]:
        lines.append("CATEGORIES: " + ", ".join(cat["categories"]))
    lines.append("DEVICES: " + ", ".join(
        f"{d['name']}" + (f" [{d['subject']}]" if d.get("subject") else "")
        for d in cat["devices"]))
    lines.append("PEOPLE: " + ", ".join(f"{s['id']}={s['name']}" for s in cat["subjects"]))
    if cat["host_services"]:
        lines.append("HOST SERVICES (GLOBAL — everyone in the house): " + ", ".join(
            f"{m['id']} ({m['name']})" for m in cat["host_services"]))
    return "\n".join(lines)
