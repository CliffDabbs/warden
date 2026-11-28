#!/usr/bin/env python3
"""Access control — anyone may look, only an account may change.

No network, no LLM, no live AdGuard: it builds the real FastAPI app against a throwaway
SQLite file with the in-memory fake AdGuard, and drives it with TestClient.

    python scripts/test_access_control.py

The invariant it guards is the whole point of the two tiers: **every** mutating route is
closed to a signed-out visitor, and every status read stays open. The dangerous failure
is not a wrong answer, it is a NEW ROUTE — someone adds `POST /api/actions/something`
next month and, if the gate were per-route, it would ship unprotected. So the sweep here
is generated from `app.routes` rather than typed out: whatever the app exposes, it gets
tried signed-out, and anything that answers is a failure.

The lifespan is deliberately NOT run. The AdGuard service defaults to the in-memory fake
until `connect()` swaps in the live backend, so skipping it guarantees this test cannot
reach the real AdGuard at 10.7.11.29 — and the rule engine, source registry and override
keeper never start.
"""
from __future__ import annotations

import contextlib
import os
import re
import sys
import tempfile
from pathlib import Path

# audit lines quote em-dashes and account names; a Windows console is cp1252 by default
with contextlib.suppress(Exception):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

TMP = Path(tempfile.mkdtemp(prefix="warden-acl-"))

# Set BEFORE importing warden.main — build_app() reads the environment at import time,
# and load_dotenv never overrides what is already set, so the real .env cannot leak in.
os.environ.update({
    "WARDEN_DB": str(TMP / "acl-test.db"),
    "ADGUARD_MODE": "fake",
    "ADGUARD_USER": "", "ADGUARD_PASS": "",
    "WARDEN_LLM": "off",                      # no model calls anywhere in this run
    "ANTHROPIC_API_KEY": "",
    "WARDEN_USERS": "cliff:cliff-pw,Claire:claire-pw",
    "WARDEN_USERNAME": "admin", "WARDEN_PASSWORD": "",
    "WARDEN_SECRET": "test-secret-pinned",
    "WARDEN_PUBLIC_VIEW": "1",
})

from fastapi.testclient import TestClient                    # noqa: E402
from starlette.websockets import WebSocketDisconnect         # noqa: E402

from warden.auth import COOKIE, Auth, parse_users            # noqa: E402
from warden.config import Settings                           # noqa: E402
from warden.auth import _PUBLIC_WRITE
from warden.main import build_app                            # noqa: E402

SAFE = {"GET", "HEAD", "OPTIONS"}
FAILURES: list[str] = []


def check(ok: bool, why: str, extra: str = "") -> None:
    if ok:
        print(f"  PASS  {why}")
    else:
        FAILURES.append(why)
        print(f"  FAIL  {why}" + (f"\n          {extra}" if extra else ""))


def head(title: str) -> None:
    print(f"\n── {title} " + "─" * max(0, 60 - len(title)))


def mutating_routes(app) -> list[tuple[str, str]]:
    """Every (method, path) under /api that changes something — read off the app.

    Taken from the OpenAPI schema rather than `app.routes`, because FastAPI wraps
    included routers in its own objects and the shape of that has changed between
    versions; the schema is the one view of "what does this app expose" that does not.
    """
    out: list[tuple[str, str]] = []
    for path, ops in app.openapi().get("paths", {}).items():
        if not path.startswith("/api/"):
            continue
        for method in ops:
            if method.upper() in SAFE:
                continue
            # a placeholder for every path param: the gate answers before routing, so
            # the value never has to name anything real
            out.append((method.upper(), re.sub(r"\{[^}]+\}", "x", path)))
    return sorted(set(out))


def main() -> int:
    app = build_app()
    client = TestClient(app)                  # no `with`: the lifespan stays unrun

    # ── 1. anyone may look ───────────────────────────────────────────────────
    head("signed out: the status is public")
    for path in ("/api/state", "/api/status", "/api/config", "/api/audit", "/api/automations",
                 "/api/sources", "/api/signals", "/api/actions/quick"):
        r = client.get(path)
        check(r.status_code == 200, f"GET {path} is open", f"got {r.status_code}")
    # Since 2026-11-04 the Devices page carries MAC addresses and every unknown address
    # with what it streams — the Attempts page's sensitivity, so the same treatment.
    # 2026-11-16: /api/timeouts carries the reasons a parent gave for taking a service
    # away; his strip says what and until when without them.
    for path in ("/api/devices", "/api/actions/reset", "/api/timeouts"):
        r = client.get(path)
        check(r.status_code == 401, f"GET {path} needs a parent", f"got {r.status_code}")
    r = client.get("/")
    check(r.status_code == 200, "GET / serves the dashboard to a signed-out visitor",
          f"got {r.status_code}")
    cfg = client.get("/api/config").json()["auth"]
    check(cfg == {"enabled": True, "public_view": True, "user": None,
                  "can_control": False, "can_run": False, "role": "viewer",
                  "accounts": 2},
          "/api/config tells the SPA it is read-only", repr(cfg))

    # ── 2. …and may change nothing at all ────────────────────────────────────
    head("signed out: every mutating route refuses")
    # There are exactly two deliberate exceptions, pinned here rather than skipped: the
    # Numbers page records a child's practice, and has his "check now" button, and he
    # has no account. If someone adds a third entry to _PUBLIC_WRITE, this fails and
    # they have to come and say why — which is the whole point of sweeping the routes
    # in the first place. (2026-10-28: check-now — it decides nothing, see checknow.py.
    # 2026-11-08: his spot-the-mistakes check and "another passage" — the server holds
    # where the mistakes are and answers only with counts, see proofread.py.
    # 2026-11-28: the grid of back-to-front digits — asking to see it, and each tap on
    # it. The server holds which are reversed and its own clock, see practice.py.)
    check(_PUBLIC_WRITE == {"/api/practice/attempt", "/api/practice/check-now",
                            "/api/practice/spot", "/api/practice/spot/new",
                            "/api/practice/mirror/start", "/api/practice/mirror/tap"},
          "the public-write list is still just the child's practice page, his "
          "check-now button and his spot-the-mistakes", f"got {sorted(_PUBLIC_WRITE)}")
    routes = [r for r in mutating_routes(app) if r[1] not in _PUBLIC_WRITE]
    check(len(routes) >= 15, f"swept {len(routes)} mutating routes off the app itself")
    for method, path in routes:
        r = client.request(method, path, json={})
        check(r.status_code == 401, f"{method} {path} -> 401", f"got {r.status_code}")

    head("signed out: the practice page works, but cannot award itself anything")
    r = client.post("/api/practice/attempt", json={"task_id": "nope", "boxes": []})
    check(r.status_code != 401, "a signed-out child may record practice",
          f"got {r.status_code}")
    check(r.status_code == 409, "…and an unknown number is refused on its merits",
          f"got {r.status_code}")
    # The real protection is not the gate, it is that the answer never left the server:
    # a forged request cannot claim a pass, because nothing in it is trusted to say so.
    task = app.state.ctx.practice.next_task("luke")
    day = app.state.ctx.practice.today()
    before = app.state.ctx.db.practice_day("luke", day)["right"]
    r = client.post("/api/practice/attempt", json={
        "task_id": task["task_id"], "passed": True, "boxes": [],
        "digits": [{"verdict": "pass"}]})
    after = app.state.ctx.db.practice_day("luke", day)["right"]
    check(r.status_code == 200 and r.json()["passed"] is False,
          "claiming a pass in the request body does not make it one",
          f"got {r.status_code} {r.text[:120]}")
    check(after == before, "…and the day's tally does not move",
          f"{before} -> {after}")

    head("signed out: \"check now\" looks, and asserts nothing")
    r = client.post("/api/practice/check-now", json={"answer": True, "applied": True})
    check(r.status_code == 200, "a signed-out child may press check-now",
          f"got {r.status_code} {r.text[:120]}")
    check(r.json().get("rules") == [] and r.json().get("refreshed") == [],
          "…which, with no rule watching his work, wakes nothing and scrapes nothing — "
          "whatever the body says", r.text[:200])

    head("a kid account: may press Run, and nothing else")
    # Luke needs to make Warden go and re-read Atom after he has done his work. He does
    # not need the switches, and the sweep below is what stops the role quietly growing:
    # every mutating route is tried AS the kid, and anything that answers must be one of
    # the two Run routes by name.
    kid_env = dict(os.environ)
    os.environ["WARDEN_KIDS"] = "luke:kidpw"
    kid_app = build_app()
    # Errors from the handlers are not the point here — only whether the GATE refused.
    # The sweep uses a placeholder id, so reaching a Run route raises "unknown source";
    # that is a pass, not a failure, so let it come back as a 500 rather than re-raise.
    kid_client = TestClient(kid_app, raise_server_exceptions=False)
    kid_auth = kid_app.state.ctx.auth
    kid_cookie = {"Cookie": f"{COOKIE}={kid_auth.make_token('luke')}"}
    parent_cookie = {"Cookie": f"{COOKIE}={kid_auth.make_token('cliff')}"}

    cfg = kid_client.get("/api/config", headers=kid_cookie).json()["auth"]
    check(cfg["role"] == "kid" and cfg["can_run"] is True and cfg["can_control"] is False,
          "a kid is told it is a kid: may run, may not control", repr(cfg))
    check(kid_client.get("/api/config", headers=parent_cookie).json()["auth"]["role"]
          == "parent", "…and a parent account is still a parent")

    allowed, refused = [], []
    for method, path in mutating_routes(kid_app):
        if path in _PUBLIC_WRITE:
            continue
        r = kid_client.request(method, path, headers=kid_cookie, json={})
        (allowed if r.status_code != 401 else refused).append(f"{method} {path}")
    check(sorted(allowed) == ["POST /api/automations/x/run", "POST /api/handwriting/poll",
                              "POST /api/sources/x/run"],
          f"of {len(allowed) + len(refused)} mutating routes, a kid may reach exactly "
          f"the two Run ones and \"look for my handwriting page now\"",
          f"reachable: {sorted(allowed)}")
    for path in ("/api/llm", "/api/llm/1", "/api/attempts", "/api/handwriting/pages",
                 "/api/handwriting/pages/1/image"):
        check(kid_client.get(path, headers=kid_cookie).status_code == 401,
              f"GET {path} stays shut to a kid")
    check(kid_client.get("/api/state", headers=kid_cookie).status_code == 200,
          "…but a kid still sees everything a viewer sees")
    os.environ.clear()
    os.environ.update(kid_env)

    head("signed out: the gate does not depend on the router")
    # The router only matches uppercase methods, so a lowercase verb would 405 anyway —
    # but the gate must refuse it on its own terms, not by luck of the routing table.
    r = client.request("post", "/api/actions/service", json={})
    check(r.status_code == 401, "a lowercase verb is refused, not routed",
          f"got {r.status_code}")
    r = client.post("/api/actions/service/", json={}, follow_redirects=False)
    check(r.status_code == 401, "…and so is the trailing-slash spelling",
          f"got {r.status_code}")

    head("signed out: reads that are not status stay shut")
    for path in ("/api/llm", "/api/llm/1", "/api/hosts/nas/discover", "/api/attempts"):
        r = client.get(path)
        check(r.status_code == 401, f"GET {path} -> 401", f"got {r.status_code}")

    # ── 3. signing in ────────────────────────────────────────────────────────
    head("signing in")
    r = client.post("/login", data={"username": "nobody", "password": "x"},
                    follow_redirects=False)
    check(r.status_code == 401, "an unknown username is refused", f"got {r.status_code}")
    r = client.post("/login", data={"username": "cliff", "password": "wrong"},
                    follow_redirects=False)
    check(r.status_code == 401, "a wrong password is refused", f"got {r.status_code}")
    check(not client.cookies.get(COOKIE), "no cookie is handed out on a refusal")

    r = client.post("/login", data={"username": "CLIFF", "password": "cliff-pw",
                                    "next": "/"}, follow_redirects=False)
    check(r.status_code == 303 and bool(r.cookies.get(COOKIE)),
          "the right password signs in (and the username is case-insensitive)",
          f"got {r.status_code}")
    client.cookies.set(COOKIE, r.cookies[COOKIE])

    for bad in ("https://evil.example/x", "//evil.example/x", "/\\evil.example/x"):
        r = client.post("/login", data={"username": "cliff", "password": "cliff-pw",
                                        "next": bad}, follow_redirects=False)
        check(r.headers.get("location") == "/",
              f"`next={bad}` cannot bounce you off this site",
              repr(r.headers.get("location")))

    # `next` is written into value="…" on the one page that is public by definition
    r = client.get('/login?next=/x"><script>alert(1)</script>')
    check("<script>alert(1)</script>" not in r.text and "alert(1)" not in r.text,
          "`next` cannot inject markup into the login page",
          r.text[r.text.find("hidden"):][:160] if "hidden" in r.text else "")

    cfg = client.get("/api/config").json()["auth"]
    check(cfg["user"] == "cliff" and cfg["can_control"] is True,
          "/api/config now names the signed-in account", repr(cfg))

    # ── 4. a signed-in account may change things, and is named for it ─────────
    head("signed in: changes go through, attributed by name")
    conf = client.get("/api/config").json()
    group = conf["groups"][0]
    service = group["services"][0]["id"]
    r = client.post("/api/actions/service",
                    json={"group": group["name"], "service": service, "state": "blocked"})
    check(r.status_code == 200, f"POST /api/actions/service ({group['name']}/{service})",
          f"got {r.status_code}: {r.text[:160]}")
    rows = client.get("/api/audit?limit=20").json()
    actors = [e["actor"] for e in rows if e["action"] == "set_service"]
    check(actors and actors[0] == "user:cliff",
          "the audit line names the account, not the device", repr(actors[:3]))
    check(any(e["action"] == "sign_in" and e["actor"] == "user:cliff" for e in rows),
          "signing in is itself in the feed")

    r = client.get("/api/llm")
    check(r.status_code == 200, "GET /api/llm opens up once signed in", f"got {r.status_code}")
    r = client.get("/api/attempts")
    check(r.status_code == 200, "…and so does GET /api/attempts (who tried what)",
          f"got {r.status_code}")

    # ── 5. the protection kill-switch ────────────────────────────────────────
    head("signed in: the reason gate still stands on top of the login")
    r = client.post("/api/actions/protection", json={"enabled": False, "reason": "meh"})
    check(r.status_code == 422, "a too-short reason is still refused", f"got {r.status_code}")
    r = client.post("/api/actions/protection",
                    json={"enabled": False, "reason": "the kids want to watch netflix"})
    check(r.status_code == 422, "a streaming excuse is still refused", f"got {r.status_code}")
    r = client.post("/api/actions/protection",
                    json={"enabled": False, "reason": "my work VPN will not connect"})
    check(r.status_code == 200,
          "a real reason works WITHOUT a device name — the account is the identity",
          f"got {r.status_code}: {r.text[:160]}")
    rows = client.get("/api/audit?limit=20").json()
    hit = next((e for e in rows if e["action"] == "set_protection"), None)
    check(bool(hit) and "cliff (signed in)" in (hit or {}).get("detail", ""),
          "the lockout line says which account did it",
          repr((hit or {}).get("detail")))
    client.post("/api/actions/protection", json={"enabled": True})   # put it back

    # ── 6. signing out ───────────────────────────────────────────────────────
    head("signing out")
    r = client.get("/logout", follow_redirects=False)
    check(r.headers.get("location") == "/",
          "signing out drops you into the read-only view, not a login wall",
          repr(r.headers.get("location")))
    client.cookies.clear()
    r = client.post("/api/actions/service",
                    json={"group": group["name"], "service": service, "state": "allowed"})
    check(r.status_code == 401, "and the controls are shut again", f"got {r.status_code}")

    # ── 7. forged and stale cookies ──────────────────────────────────────────
    head("cookies")
    auth = app.state.ctx.auth
    good = auth.make_token("cliff")
    check(auth.user_for({COOKIE: good}) == "cliff", "a real token names its account")
    bad = good[:-1] + ("0" if good[-1] != "0" else "1")
    check(auth.user_for({COOKIE: bad}) is None, "a tampered signature authenticates nobody")
    check(auth.user_for({COOKIE: "cliff.but-no-signature"}) is None, "so does a bare guess")
    check(auth.user_for({COOKIE: "luke." + good.split(".", 1)[1]}) is None,
          "and so does another name wearing cliff's signature")

    other = Auth(Settings(auth_users="cliff:NEW-pw,Claire:claire-pw",
                          auth_secret="test-secret-pinned"))
    check(other.user_for({COOKIE: good}) is None,
          "changing cliff's password signs cliff out")
    check(other.user_for({COOKIE: auth.make_token("Claire")}) == "Claire",
          "…and leaves Claire signed in (the signature is stamped per account)")

    # ── 8. the live socket follows the view tier ─────────────────────────────
    head("the live socket")
    try:
        with client.websocket_connect("/ws") as ws:
            got = ws.receive_json()
        check(got.get("type") == "state", "a signed-out viewer gets live updates",
              repr(got)[:120])
    except WebSocketDisconnect as e:
        check(False, "a signed-out viewer gets live updates", f"closed: {e}")

    # ── 9. parsing the account list ──────────────────────────────────────────
    head("WARDEN_USERS parsing")
    parsed = parse_users("cliff:pw1, Claire:with:colons ,  , broken , bad name:pw")
    check(parsed == {"cliff": "pw1", "Claire": "with:colons"},
          "first colon splits; blanks, entries with no colon and bad names are dropped",
          repr(parsed))

    # ── 10. no accounts at all = the out-of-the-box open hub ─────────────────
    head("no accounts configured")
    open_auth = Auth(Settings())
    check(open_auth.enabled is False, "the gate is off")
    check(open_auth.can_control({}) is True and open_auth.can_view({}) is True,
          "and anyone may do anything — Warden still boots with nothing set up")

    # ── 11. WARDEN_PUBLIC_VIEW=0 puts the old wall back ──────────────────────
    head("WARDEN_PUBLIC_VIEW=0")
    os.environ["WARDEN_PUBLIC_VIEW"] = "0"
    try:
        private = TestClient(build_app())
        r = private.get("/api/state")
        check(r.status_code == 401, "GET /api/state needs a sign-in", f"got {r.status_code}")
        r = private.get("/", follow_redirects=False)
        check(r.status_code == 303 and r.headers.get("location", "").startswith("/login"),
              "and a browser is sent to the login page", f"got {r.status_code}")
        try:
            with private.websocket_connect("/ws"):
                check(False, "the live socket is shut too")
        except WebSocketDisconnect:
            check(True, "the live socket is shut too")
    finally:
        os.environ["WARDEN_PUBLIC_VIEW"] = "1"

    print("\n" + ("ALL PASS" if not FAILURES
                  else f"{len(FAILURES)} FAILED:\n  - " + "\n  - ".join(FAILURES)))
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
