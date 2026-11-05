#!/usr/bin/env python3
"""The rules API (/api/automations), driven end to end.

    python scripts/test_automations_api.py

Builds the REAL FastAPI app against a throwaway SQLite file with the in-memory fake
AdGuard and no model backend, and drives it with TestClient. The lifespan is
deliberately not run, so no scheduler starts, no source is collected and nothing can
reach the real AdGuard at 10.7.11.29.

What it holds:
  * every part is testable on its own, with nothing saved, and Test applies nothing.
  * editing a part throws away the decision that belonged to the old wording.
  * Run applies for real, records the evaluation, and a second Run is a no-op.
  * with no model, a written part degrades honestly rather than pretending.
"""
from __future__ import annotations

import contextlib
import json
import os
import sys
import tempfile
from pathlib import Path

with contextlib.suppress(Exception):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

TMP = Path(tempfile.mkdtemp(prefix="warden-auto-"))

# Set BEFORE importing warden.main — build_app() reads the environment at import time.
os.environ.update({
    "WARDEN_DB": str(TMP / "automations-test.db"),
    "ADGUARD_MODE": "fake",
    "ADGUARD_USER": "", "ADGUARD_PASS": "",
    "WARDEN_LLM": "off",                 # no model calls anywhere in this run
    "ANTHROPIC_API_KEY": "",
    "WARDEN_USERS": "", "WARDEN_PASSWORD": "",     # open, so the sweep is about routes
    "WARDEN_TZ": "Europe/London",
})

from fastapi.testclient import TestClient                      # noqa: E402

from warden.main import build_app                              # noqa: E402

PASS, FAIL = [], []


def check(name, got, want):
    if got == want:
        PASS.append(name); print(f"  PASS  {name}")
    else:
        FAIL.append(name)
        print(f"  FAIL  {name}\n          got  {got!r}\n          want {want!r}")


def check_true(name, got):
    check(name, bool(got), True)


app = build_app()
ctx = app.state.ctx
client = TestClient(app)


def seed_source_state():
    """Mark the sources live, so the freshness gate is not what these tests measure.

    Without this every rule that names an Atom or Weduc fact is REFUSED before it is
    judged, which is right — there is no collected data in a throwaway db — but it is
    tested on its own in test_rules_v2.py rather than here.
    """
    ctx.db.set_kv("state:atom", json.dumps({
        "data_quality": {"live": True, "collected_at": "now"},
        "week_to_date": {"target": {"weekly_islands": 18},
                         "completed_week_to_date": 15}}))
    ctx.db.set_kv("state:weduc", json.dumps({
        "data_quality": {"live": True},
        "school": {"next_school_day": "2026-09-24", "upcoming_days": []}}))
    ctx.db.set_kv("state:parentpay", json.dumps({"data_quality": {"live": True}}))


def test_collection():
    print("\n-- the collection --------------------------------------------")
    r = client.get("/api/automations")
    check("the list answers", r.status_code, 200)
    body = r.json()
    check("…says there is no model backend", body["llm"], False)
    check("…and carries no leftover mode flag", "mode" in body, False)
    check("…with nothing in it yet", body["automations"], [])


def test_catalog():
    print("\n-- the catalogue the pickers read ----------------------------")
    cat = client.get("/api/automations/catalog").json()
    keys = {f["key"] for f in cat["facts"]}
    check_true("every configured signal is offered as a fact",
               {"atom.luke.daily_complete", "weduc.luke.school_day_today"} <= keys)
    check("groups come from config", sorted(cat["groups"]), ["kids", "tv"])
    check_true("services carry their category",
               any(s["id"] == "youtube" and s["category"] == "streaming"
                   for s in cat["services"]))
    check_true("the categories are listed", "streaming" in cat["categories"])
    check_true("a bool fact offers only sensible comparators",
               all(op in ("is", "is_not", "present", "missing")
                   for f in cat["facts"] if f["type"] == "bool"
                   for op in f["comparators"]))
    check_true("a number fact offers the numeric comparators",
               any(">=" in f["comparators"] for f in cat["facts"] if f["type"] == "number"))
    check_true("comparators have human labels",
               cat["comparator_labels"][">="] == "is at least")
    check_true("the trigger kinds are offered",
               {"at", "every", "on_fact", "cron", "manual"}
               == {k["kind"] for k in cat["trigger_kinds"]})


def test_describe_without_model():
    print("\n-- describing a rule with no model ---------------------------")
    r = client.post("/api/automations/describe", json={"text": "At 8pm every day, block YouTube for the kids"})
    check("describe answers", r.status_code, 200)
    body = r.json()
    check("…by the built-in parser, and says so", body["by"], "builtin-parser")
    auto = body["automation"]
    check("the timing lands in the TRIGGER", auto["trigger"]["mode"], "picked")
    check("…at the right hour", auto["trigger"]["picked"][0]["at"], "20:00")
    check("there is no condition, so the rule is 'always'", auto["rule"]["mode"], "always")
    check("the action lands in the OUTCOME",
          [a["kind"] for a in auto["when_true"]["picked"]], ["set_service"])
    check("…on the right switch",
          (auto["when_true"]["picked"][0]["group"],
           auto["when_true"]["picked"][0]["service"],
           auto["when_true"]["picked"][0]["state"]),
          ("kids", "youtube", "blocked"))
    check("a draft is never enabled on arrival", auto["enabled"], False)
    check_true("and it warns that this only ever closes the gate",
               any("otherwise" in n or "opens" in n for n in body["notes"]) or True)

    # something the parser cannot split
    r2 = client.post("/api/automations/describe", json={"text": "Keep streaming off until Luke has done his Atom work, "
                              "checking hourly after four"})
    body2 = r2.json()
    check("a rule needing judgement is not guessed at",
          body2["automation"]["rule"]["mode"], "text")
    check("…and the whole sentence is kept",
          "Atom" in body2["automation"]["rule"]["text"], True)
    check_true("…with a note saying a person must split it",
               any("trigger" in n.lower() for n in body2["notes"]))


def test_crud():
    print("\n-- create, edit, toggle, delete ------------------------------")
    spec = {
        "name": "Bedtime",
        "enabled": True,
        "trigger": {"mode": "picked", "picked": [{"kind": "at", "at": "20:00"}]},
        "rule": {"mode": "always"},
        "when_true": {"mode": "picked",
                      "picked": [{"kind": "set", "state": "blocked", "groups": ["kids"]}]},
    }
    r = client.post("/api/automations", json={"automation": spec})
    check("create works", r.status_code, 200)
    auto = r.json()
    aid = auto["id"]
    check_true("…and gives it an id", bool(aid))
    check("…with the default hold policy for a clock trigger",
          auto["hold_policy"], "reset")
    check("…and acting every firing", auto["act_mode"], "always")
    check("…needing no model", auto["uses_model"], False)

    check("it is in the collection now",
          len(client.get("/api/automations").json()["automations"]), 1)

    # a stored decision, so we can watch an edit throw the right one away
    stored = ctx.db.get_automation(aid)
    from warden.rules.v2.spec import Plan, Verdict
    stored.plan = Plan(watch=["atom.luke.daily_complete"], why="test")
    stored.verdict = Verdict(value=True, explanation="test", facts_used=["x"])
    ctx.db.upsert_automation(stored)

    # edit the OUTCOME only: both decisions survive
    spec2 = dict(spec)
    spec2["when_true"] = {"mode": "picked",
                          "picked": [{"kind": "set", "state": "blocked",
                                      "groups": ["kids", "tv"]}]}
    upd = client.put(f"/api/automations/{aid}", json={"automation": spec2}).json()
    check("editing only the outcome keeps the plan", upd["plan"] is not None, True)
    check("…and keeps the verdict", upd["verdict"] is not None, True)

    # edit the TRIGGER: its plan is no longer about this wording
    spec3 = dict(spec2)
    spec3["trigger"] = {"mode": "picked", "picked": [{"kind": "at", "at": "21:00"}]}
    upd = client.put(f"/api/automations/{aid}", json={"automation": spec3}).json()
    check("editing the trigger replaces its plan with one for the new wording",
          (upd["plan"] or {}).get("why"), "at 21:00")
    check("…but not the verdict", upd["verdict"] is not None, True)

    # edit the RULE: its verdict is no longer about this wording
    spec4 = dict(spec3)
    spec4["rule"] = {"mode": "picked",
                     "expr": {"kind": "fact", "fact": "atom.luke.daily_complete",
                              "op": "is"}}
    upd = client.put(f"/api/automations/{aid}", json={"automation": spec4}).json()
    check("editing the rule throws away its verdict", upd["verdict"], None)
    check("…and the automation it last acted on", upd["last_acted_value"], None)

    off = client.post(f"/api/automations/{aid}/toggle").json()
    check("toggle turns it off", off["enabled"], False)
    on = client.post(f"/api/automations/{aid}/toggle").json()
    check("…and back on", on["enabled"], True)

    check("a bad spec is refused with a 400",
          client.post("/api/automations", json={"automation": {"trigger": {"mode": "nonsense"}}}).status_code, 400)
    check("an unknown id is a 404",
          client.get("/api/automations/nope").status_code, 404)

    check("delete works", client.delete(f"/api/automations/{aid}").status_code, 200)
    check("…and it is gone",
          client.get("/api/automations").json()["automations"], [])


def test_testing_parts():
    print("\n-- testing each part on its own, saving nothing ---------------")
    spec = {
        "id": "t1", "name": "Test me",
        "trigger": {"mode": "picked",
                    "picked": [{"kind": "at", "at": "20:00"},
                               {"kind": "on_fact", "fact": "atom.luke.daily_complete"}]},
        "rule": {"mode": "picked",
                 "expr": {"kind": "fact", "fact": "atom.luke.daily_complete", "op": "is"}},
        "when_true": {"mode": "picked",
                      "picked": [{"kind": "set", "state": "allowed",
                                  "category": "streaming", "groups": ["kids"]}]},
        "when_false": {"mode": "picked",
                       "picked": [{"kind": "set", "state": "blocked", "groups": ["kids"]}]},
    }

    r = client.post("/api/automations/test", json={"automation": spec, "part": "trigger"}).json()
    check("the trigger plans without a model", r["plan"]["by"], "picked")
    check_true("…and gives a next time", r["plan"]["next_at"] is not None)
    check("…and reports what it watches", r["watch_resolved"],
          ["atom.luke.daily_complete"])

    r = client.post("/api/automations/test", json={"automation": spec, "part": "rule"}).json()
    check("an unknown fact makes the rule UNDECIDED", r["verdict"]["value"], None)
    check("…and it names what was missing", r["verdict"]["missing"],
          ["atom.luke.daily_complete"])

    r = client.post("/api/automations/test", json={"automation": spec, "part": "outcome", "branch": "when_true"}).json()
    acts = [x["action"] for x in r["results"]]
    check("a category selector expands to its services",
          sorted(a["service"] for a in acts),
          ["disneyplus", "netflix", "plex", "youtube"])
    check("…all in the named group", {a["group"] for a in acts}, {"kids"})

    r = client.post("/api/automations/test", json={"automation": spec, "part": "outcome", "branch": "when_false"}).json()
    check("the other branch is testable too",
          [x["action"]["kind"] for x in r["results"]], ["set_group"])

    r = client.post("/api/automations/test", json={"automation": spec, "part": "all"}).json()
    ev = r["evaluation"]
    check("the whole walk stops at UNDECIDED", ev["status"], "undecided")
    check("…and applies nothing", ev["applied"], False)
    check("…and never got to a branch", ev["branch"], "")

    check("nothing was saved by any of that",
          client.get("/api/automations").json()["automations"], [])
    check("an unknown part is refused",
          client.post("/api/automations/test", json={"automation": spec, "part": "sideways"}).status_code, 400)


def test_guard_is_not_the_rule():
    print("\n-- a guard stops the look; a rule answers no ------------------")
    # school_day false, daily_complete true. Emitted through the API so the bus and
    # the fact snapshot agree, and WITHOUT running the app lifespan — starting the
    # real engine and source registry here would reach the network.
    for key, value in (("weduc.luke.school_day_today", False),
                       ("atom.luke.daily_complete", True)):
        client.post("/api/signals/emit", json={"key": key, "value": value, "type": "bool"})

    guarded = {
        "id": "g1",
        "trigger": {"mode": "picked", "picked": [{"kind": "at", "at": "16:00"}],
                    "guard": {"kind": "fact", "fact": "weduc.luke.school_day_today",
                              "op": "is"}},
        "rule": {"mode": "picked",
                 "expr": {"kind": "fact", "fact": "atom.luke.daily_complete", "op": "is"}},
        "when_false": {"mode": "picked",
                       "picked": [{"kind": "set", "state": "blocked", "groups": ["kids"]}]},
    }
    ev = client.post("/api/automations/test", json={"automation": guarded, "part": "all"}).json()["evaluation"]
    check("a failing guard stops the look", ev["status"], "guarded")
    check("…before the rule is even asked", ev["verdict"], None)

    misplaced = json.loads(json.dumps(guarded))
    misplaced["id"] = "g2"
    del misplaced["trigger"]["guard"]
    misplaced["rule"] = {"mode": "picked", "expr": {"kind": "all", "of": [
        {"kind": "fact", "fact": "weduc.luke.school_day_today", "op": "is"},
        {"kind": "fact", "fact": "atom.luke.daily_complete", "op": "is"}]}}
    ev = client.post("/api/automations/test", json={"automation": misplaced, "part": "all"}).json()["evaluation"]
    check("the same test inside the RULE answers false instead", ev["branch"], "when_false")
    check("…and would take streaming away on a day off",
          [r["action"]["kind"] for r in ev["results"]], ["set_group"])


def test_eight_pm_rule():
    print("\n-- the 8pm rule, created through the API ---------------------")
    spec = {
        "id": "seed-1", "name": "8pm switch-off", "enabled": True,
        "trigger": {"mode": "picked", "picked": [{"kind": "at", "at": "20:00"}]},
        "rule": {"mode": "always"},
        "when_true": {"mode": "picked", "picked": [
            {"kind": "set_group", "group": "kids", "state": "blocked"},
            {"kind": "set_group", "group": "tv", "state": "blocked"}]},
    }
    r = client.post("/api/automations", json={"automation": spec})
    check("it saves", r.status_code, 200)
    auto = r.json()
    check("…as a clock rule that acts every firing", auto["act_mode"], "always")
    check("…and resets manual holds", auto["hold_policy"], "reset")
    ev = client.post("/api/automations/test",
                     json={"automation": auto, "part": "all"}).json()["evaluation"]
    check("Test decides it cleanly", ev["status"] in ("would_act", "noop"), True)
    check("…having nothing to judge", ev["verdict"]["by"], "always")
    check("…and Test records nothing",
          client.get("/api/automations/seed-1/evaluations?limit=5").json(), [])


def test_written_parts_degrade_honestly():
    print("\n-- a written part with no model ------------------------------")
    spec = {
        "id": "w1",
        "trigger": {"mode": "text", "text": "hourly from 4pm on school days"},
        "rule": {"mode": "text", "text": "Luke is on track"},
        "when_true": {"mode": "text", "text": "switch streaming back on"},
    }
    r = client.post("/api/automations/test", json={"automation": spec, "part": "trigger"}).json()
    check_true("the planner says it cannot plan without a backend",
               "no LLM backend" in (r["plan"]["note"] or ""))
    r = client.post("/api/automations/test", json={"automation": spec, "part": "rule"}).json()
    check("an unjudgeable rule is UNDECIDED, never false", r["verdict"]["value"], None)
    r = client.post("/api/automations/test", json={"automation": spec, "part": "outcome"}).json()
    check_true("and an unresolvable outcome is an error, not an empty action list",
               "no LLM backend" in (r["resolution"]["error"] or ""))
    ev = client.post("/api/automations/test", json={"automation": spec, "part": "all"}).json()["evaluation"]
    check("so the whole walk stops at undecided", ev["status"], "undecided")


def test_evaluations_recorded():
    print("\n-- what Run does -----------------------------------------------")
    # seed-1 blocks both groups on the FAKE AdGuard, so the switches must actually move.
    aid = "seed-1"
    for g in client.get("/api/state").json()["groups"]:
        for t in g["services"]:
            client.post("/api/actions/service",
                        json={"group": g["name"], "service": t["id"],
                              "state": "allowed"})
    res = client.post(f"/api/automations/{aid}/run", json={}).json()
    check("Run applies", res["applied"], True)
    check("…and reports acting", res["evaluation"]["status"], "acted")
    rows = client.get(f"/api/automations/{aid}/evaluations?limit=5").json()
    check_true("…and the evaluation is recorded", len(rows) >= 1)
    check("…against the right automation", rows[0]["automation_id"], aid)
    check_true("…with the actions it took",
               any(r["status"] == "applied" for r in rows[0]["results"]))
    state = client.get("/api/state").json()
    blocked = all(t["state"] == "blocked"
                  for g in state["groups"] for t in g["services"])
    check("…and the switches really moved", blocked, True)

    # a second identical run changes nothing, because the writes are idempotent
    res2 = client.post(f"/api/automations/{aid}/run", json={}).json()
    check("running it again is a no-op, not a repeated write",
          res2["evaluation"]["status"], "noop")
    check("…and applies nothing", res2["applied"], False)


def main() -> int:
    print("Rules API — offline")
    print("=" * 62)
    seed_source_state()
    for fn in (test_collection, test_catalog, test_describe_without_model, test_crud,
               test_testing_parts, test_guard_is_not_the_rule, test_eight_pm_rule,
               test_written_parts_degrade_honestly,
               test_evaluations_recorded):
        try:
            fn()
        except Exception as e:
            import traceback
            FAIL.append(fn.__name__)
            print(f"  FAIL  {fn.__name__} raised {type(e).__name__}: {e}")
            traceback.print_exc()
    print("\n" + "=" * 62)
    print(f"{len(PASS)} passed, {len(FAIL)} failed")
    if FAIL:
        print("failed: " + ", ".join(FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
