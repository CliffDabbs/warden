"""Warden entrypoint — build the app, wire services, serve the SPA + JSON API.

Run:  python -m warden        (or uvicorn warden.main:app)
The lifespan builds every service and stitches them together via AppContext, which
is exposed to routers as request.app.state.ctx.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
from pathlib import Path

from urllib.parse import parse_qs

from dotenv import load_dotenv
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from .auth import COOKIE, MAX_AGE, Auth, login_page, make_auth_middleware, safe_next
from .config import Settings, load_config
from .context import AppContext
from .db import DB
from .models import utcnow
from .rules.vocab import build_vocabulary
from .signals.bus import SignalBus

log = logging.getLogger("warden")

HERE = Path(__file__).resolve().parent
REPO = HERE.parent                       # warden/
WEB_DIR = REPO / "web"
CONFIG_PATH = REPO / "config" / "warden.yaml"


async def _seed_rules(ctx: AppContext) -> None:
    """On first boot, turn the plain-English rules listed in warden.yaml into rules.

    Parsed offline (no model call) so first boot is fast and works without a key. A
    seed the parser can't read arrives switched off with its sentence in the rule box,
    for a person to split in the builder.
    """
    if ctx.db.list_automations():
        return
    for i, text in enumerate(ctx.config.rules):
        auto = ctx.engine.describer._fallback(f"seed-{i+1}", text, "seeded from warden.yaml")
        auto.source = "seed"
        auto.enabled = auto.trigger.mode == "picked" and bool(auto.trigger.picked)
        ctx.db.upsert_automation(auto)
    log.info("seeded %d rules", len(ctx.config.rules))


def build_app() -> FastAPI:
    load_dotenv(REPO / ".env")
    settings = Settings.from_env()
    config = load_config(CONFIG_PATH)
    db = DB(settings.db_path)
    bus = SignalBus(db)
    ctx = AppContext(settings, config, db, bus)

    # heavy services — imported here so a failure in one is easy to localise
    from .adguard.service import build_adguard
    from .rules.compiler import RuleCompiler
    from .rules.dispatch import Dispatcher
    from .rules.v2.engine import RuleEngine
    from .adapters.registry import SourceRegistry
    from .documents import DocumentReader
    from .hosts import HostControl
    from .overrides import DeviceUnblocks
    from .devicewatch import DeviceWatch
    from .reminders import ReminderBuilder
    from .practice import PracticeService
    from .handwriting import HandwritingService
    from .checknow import CheckNow
    from .querylog import QueryLogCollector
    from .timeouts import Timeouts

    ctx.adguard = build_adguard(settings, config)
    # devices under a live override are exempt from group writes; the service asks
    # the DB on every write so an override taken seconds ago is already in force.
    ctx.adguard.exemptions = lambda: db.live_unblocks(utcnow().isoformat())
    # A service taken away from a child for a run of days (warden/timeouts.py): its
    # switches stay shut through every write, whoever asked, until the day it lifts.
    ctx.timeouts = Timeouts(ctx)
    ctx.adguard.banned = ctx.timeouts.banned
    # …except on the one device a parent has opened it in spite of the timeout, for
    # a while (a device unblock with `despite`): the hold spares exactly that device.
    ctx.adguard.spared = lambda: db.live_unblocks(utcnow().isoformat(), despite_only=True)
    ctx.unblocks = DeviceUnblocks(ctx)
    ctx.hosts = HostControl(ctx)
    ctx.compiler = RuleCompiler(settings, build_vocabulary(config))
    # Every prompt Warden sends and every reply it gets is recorded and shown in the
    # Activity feed; without this line the compiler makes the calls but nothing keeps
    # them, and "why did it decide that?" has no answer after the fact.
    ctx.compiler.journal = ctx.record_llm
    ctx.dispatch = Dispatcher(ctx)
    # The one rules engine: trigger → rule → outcome (docs/rules-rework-PLAN.md).
    ctx.engine = RuleEngine(ctx)
    ctx.reader = DocumentReader(ctx)
    ctx.reminders = ReminderBuilder(ctx)
    ctx.practice = PracticeService(ctx)
    # Watches the scanner's folder for Luke's handwriting page (warden/handwriting.py).
    ctx.handwriting = HandwritingService(ctx)
    # Luke's "check now" button: his sources re-read, then the rules waiting on him.
    ctx.checknow = CheckNow(ctx)
    # Reads AdGuard's query log on its own clock and keeps Warden's own tally of who
    # tried what (warden/querylog.py) — AdGuard's log is too short-lived to answer it.
    ctx.querylog = QueryLogCollector(ctx)
    ctx.registry = SourceRegistry(ctx)
    # Follows managed devices by MAC as their addresses move, and lists the ones
    # nobody has sorted yet (warden/devicewatch.py).
    ctx.devicewatch = DeviceWatch(ctx)
    ctx.auth = Auth(settings)

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI):
        await ctx.adguard.connect()
        await _seed_rules(ctx)
        await ctx.dispatch.start()
        await ctx.engine.start()
        await ctx.registry.start()
        await ctx.unblocks.start()
        await ctx.timeouts.start()
        await ctx.devicewatch.start()
        await ctx.practice.start()
        await ctx.handwriting.start()
        await ctx.querylog.start()
        log.info("Warden ready — AdGuard mode=%s", ctx.adguard.mode)
        yield
        await ctx.querylog.stop()          # first: its last flush needs the DB, not AdGuard
        await ctx.handwriting.stop()
        await ctx.practice.stop()
        await ctx.devicewatch.stop()
        await ctx.timeouts.stop()
        await ctx.unblocks.stop()
        await ctx.registry.stop()
        await ctx.engine.stop()
        await ctx.dispatch.stop()
        await ctx.adguard.close()

    app = FastAPI(title="Warden", version="0.1.0", lifespan=lifespan)
    app.state.ctx = ctx

    # The view/control gate (no-op when no accounts are configured) — must wrap
    # everything, so no router can be reached without passing it.
    app.middleware("http")(make_auth_middleware(ctx.auth))

    # routers
    from .api import (
        routes_state, routes_automations, routes_sources, routes_actions,
        routes_devices, routes_reminders, routes_practice, routes_attempts,
        routes_handwriting, routes_timeouts, ws,
    )
    app.include_router(routes_timeouts.router, prefix="/api")
    app.include_router(routes_state.router, prefix="/api")
    app.include_router(routes_automations.router, prefix="/api")
    app.include_router(routes_sources.router, prefix="/api")
    app.include_router(routes_actions.router, prefix="/api")
    app.include_router(routes_devices.router, prefix="/api")
    app.include_router(routes_reminders.router, prefix="/api")
    app.include_router(routes_practice.router, prefix="/api")
    app.include_router(routes_attempts.router, prefix="/api")
    app.include_router(routes_handwriting.router, prefix="/api")
    app.include_router(ws.router)   # /ws (no prefix)

    # static SPA
    if (WEB_DIR / "static").is_dir():
        app.mount("/static", StaticFiles(directory=str(WEB_DIR / "static")), name="static")

    @app.get("/", response_class=HTMLResponse)
    async def index() -> HTMLResponse:
        """The SPA shell, with its asset URLs stamped with their own mtimes.

        Nothing sets Cache-Control on /static, so a browser is free to guess how long
        app.js stays fresh — and it guesses days for a file that hasn't changed in a
        while. After a deploy that showed up as new API behaviour driving an old UI:
        the server had the feature, the page had no button for it, and the only fix was
        a hard refresh nobody thinks to do. Stamping the URLs makes a changed file a
        different URL, so an upgrade lands the moment the container restarts.
        """
        html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
        for asset in ("/static/css/app.css", "/static/js/app.js"):
            f = WEB_DIR / asset.lstrip("/")
            stamp = int(f.stat().st_mtime) if f.exists() else 0
            html = html.replace(asset, f"{asset}?v={stamp}")
        return HTMLResponse(html, headers={"Cache-Control": "no-cache"})

    # ── auth routes (meaningful only when accounts are configured) ────────────
    @app.get("/login", response_class=HTMLResponse)
    async def login_get(request: Request) -> HTMLResponse:
        nxt = safe_next(request.query_params.get("next", "/"))
        if ctx.auth.user_for(request.cookies):             # already signed in
            return RedirectResponse(nxt, status_code=303)
        return HTMLResponse(login_page(public_view=ctx.auth.public_view, next_url=nxt))

    @app.post("/login")
    async def login_post(request: Request):
        form = parse_qs((await request.body()).decode("utf-8"))
        user = (form.get("username") or [""])[0]
        pw = (form.get("password") or [""])[0]
        nxt = safe_next((form.get("next") or ["/"])[0])
        delay = ctx.auth.failure_delay()      # slow a scripted guesser to a crawl
        if delay:
            await asyncio.sleep(delay)
        who = ctx.auth.check_credentials(user, pw)
        ctx.auth.note_attempt(bool(who))
        if who:
            resp = RedirectResponse(nxt, status_code=303)
            resp.set_cookie(COOKIE, ctx.auth.make_token(who), max_age=MAX_AGE,
                            httponly=True, samesite="lax", path="/")
            # Signing in is what lets someone change the house's controls, so it is
            # itself worth a line in the feed — "who was holding the keys at 8pm".
            await ctx.audit(f"user:{who}", "sign_in", "", "signed in")
            return resp
        await ctx.audit("user", "sign_in_failed", "",
                        f"wrong credentials for \"{user[:40]}\"", ok=False)
        return HTMLResponse(
            login_page(error=True, public_view=ctx.auth.public_view, next_url=nxt),
            status_code=401)

    @app.get("/logout")
    async def logout(request: Request) -> RedirectResponse:
        # Back to the dashboard when anyone may look at it — signing out drops you to
        # the read-only view, which is the normal place to be.
        resp = RedirectResponse("/" if ctx.auth.public_view else "/login", status_code=303)
        resp.delete_cookie(COOKIE, path="/")
        return resp

    @app.get("/healthz")
    async def healthz() -> dict:
        return {"ok": True, "adguard_mode": ctx.adguard.mode}

    return app


app = build_app()


def main() -> None:
    import uvicorn
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    s = app.state.ctx.settings
    uvicorn.run("warden.main:app", host=s.host, port=s.port, ws="wsproto", reload=False)


if __name__ == "__main__":
    main()
