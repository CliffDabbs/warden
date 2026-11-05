"""Generic source recon — capture a session by hand, then record what the site calls.

Every adapter in this repo was built the same way and in the same order: sign in once
with a real browser, watch what the site's own pages ask for, and only then decide
whether an adapter is possible at all. This is that tool, for any new source.

    python -m warden.adapters.recon --name mathletics --base https://<the site>
    python -m warden.adapters.recon --name mathletics --base https://<the site> --watch
    python -m warden.adapters.recon --name mathletics --check

It answers four questions, in the order that matters, and a "no" at 1 or 3 is a reason
NOT to build the adapter rather than a problem to work around:

  1. Does a captured session survive, headlessly, days later?  (`--check`, repeatedly)
     This is the one that killed the Amazon Kids adapter: alive on day 0, dead by
     day 1.5. See docs/amazon-parent-dashboard-RECON.md. One check only ever proves
     "alive at age N" — the answer is the TREND, so the log is append-only.
  2. Is it JSON, or a server-rendered page we would be scraping?
  3. How is a call authorised? Cookie alone replays from httpx in the container; a
     bearer token or a per-page CSRF mint means a heavier, browser-bound adapter.
  4. What does the thing you actually want call? Recorded by YOU pressing it in
     `--watch`, never by a script hunting for a button on a real child's account.

Read-only by construction: it navigates, waits, and records. It never fills a form,
never clicks anything for you, and never holds a password — you sign in, it keeps the
session afterwards. Outputs live in data/ and are gitignored; they contain real session
material and your children's names, and they stay on this machine.
"""
from __future__ import annotations

import argparse
import asyncio
import datetime
import json
import re
import sys
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlparse

_HERE = Path(__file__).resolve().parent                # …/warden/warden/adapters
# One level shallower than an adapter's own login.py (…/adapters/<name>/login.py), so
# this is parents[1], not parents[2]. Getting it wrong puts data/ outside the app.
_REPO_ROOT = _HERE.parents[1]                          # …/warden  (holds data/)
_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")

_BODY_PREVIEW = 40000          # response bodies are truncated in the dump at this size

# Path fragments that mean "still signing in". Deliberately broad: a school platform may
# bounce through its own portal, Google, Microsoft, Clever or a SAML IdP before landing.
_DEFAULT_SIGNIN_MARKERS = (
    "/login", "/signin", "/sign-in", "/sign_in", "/auth", "/sso", "/oauth", "/saml",
    "/accounts/", "/ap/signin", "/ap/mfa", "/ap/cvf", "/adfs/",
)


def _signed_in(url: str, base: str, markers: tuple[str, ...],
               require_base: bool) -> bool:
    """Best-effort "have we landed?" — the URL is past the sign-in journey.

    Heuristic on purpose, and overridable with --signed-in-selector, because an SPA can
    keep one URL through the whole login and only a DOM check can tell.
    """
    low = url.lower()
    if any(m in low for m in markers):
        return False
    if require_base and not low.startswith(base.lower()):
        return False
    return True


def _install_recorder(page, captured: list[dict[str, Any]]) -> None:
    """Record every XHR/fetch the site makes, with enough detail to replay it.

    The auth fields are the point: a call riding on cookies alone can be replayed by
    httpx from the container, while one carrying a token the page minted needs a browser
    every time — which changes what an adapter can promise. POST bodies are kept,
    because a mutation is only reproducible with its payload.
    """
    async def on_response(resp) -> None:
        try:
            req = resp.request
            if req.resource_type not in ("xhr", "fetch"):
                return
            headers = await req.all_headers()
            ctype = (resp.headers or {}).get("content-type", "")
            entry: dict[str, Any] = {
                "method": req.method,
                "url": resp.url,
                "path": urlparse(resp.url).path,
                "status": resp.status,
                "content_type": ctype,
                "sent_cookie": "cookie" in headers,
                "has_auth_header": "authorization" in headers,
                "auth_scheme": (headers.get("authorization", "").split(" ")[0] or None),
                # If a mutation carries a token the page minted, an adapter must fetch a
                # page to get one before it can act. Keeping the VALUE (not just the
                # name) is what tells a fresh mint apart from an echo of a cookie that
                # httpx could read and replay unaided — the Amazon finding.
                "csrf_headers": {k: headers[k] for k in headers
                                 if "csrf" in k or "xsrf" in k or "x-requested-with" == k},
            }
            if req.method != "GET":
                entry["post_data"] = (req.post_data or "")[:4000]
                entry["post_content_type"] = headers.get("content-type", "")
            if "json" in ctype.lower():
                try:
                    body = await resp.text()
                    entry["body_bytes"] = len(body)
                    entry["body_preview"] = body[:_BODY_PREVIEW]
                    parsed = json.loads(body)
                    if isinstance(parsed, dict):
                        entry["top_level_keys"] = list(parsed.keys())[:40]
                    elif isinstance(parsed, list):
                        entry["list_len"] = len(parsed)
                        if parsed and isinstance(parsed[0], dict):
                            entry["first_item_keys"] = list(parsed[0].keys())[:40]
                except Exception:
                    pass
            captured.append(entry)
        except Exception:
            pass                  # recon must never break the browsing it observes

    page.on("response", lambda r: asyncio.ensure_future(on_response(r)))


async def _landed(page, base: str, markers: tuple[str, ...], selector: Optional[str],
                  require_base: bool) -> bool:
    if selector:
        try:
            return await page.locator(selector).count() > 0
        except Exception:
            return False
    return _signed_in(page.url, base, markers, require_base)


async def _wait_for_signin(page, base: str, markers: tuple[str, ...],
                           selector: Optional[str], require_base: bool,
                           timeout_s: int) -> bool:
    """Wait for the human to finish. Polls rather than racing a selector, because the
    journey varies: password, OTP, captcha, an IdP redirect, or nothing at all when the
    profile is already authenticated."""
    for _ in range(timeout_s):
        await page.wait_for_timeout(1000)
        if await _landed(page, base, markers, selector, require_base):
            return True
    return False


async def _prompt(text: str) -> None:
    """Block on the console without freezing the event loop (the browser stays alive)."""
    await asyncio.to_thread(input, text)


async def _run(args: argparse.Namespace) -> int:
    try:
        from playwright.async_api import async_playwright
    except ImportError:
        print("playwright is not installed in this environment:\n"
              "  .venv/Scripts/python -m pip install playwright\n"
              "  .venv/Scripts/python -m playwright install chromium")
        return 3

    base = (args.base or "").rstrip("/")
    markers = tuple(m.strip().lower() for m in (args.signin_markers or "").split(",")
                    if m.strip()) or _DEFAULT_SIGNIN_MARKERS
    selector = args.signed_in_selector or None
    data_dir = Path(args.data_dir)
    state_file = Path(args.state_file or data_dir / f"{args.name}_state.json")
    recon_file = Path(args.recon_file or data_dir / f"{args.name}_recon.json")
    state_file.parent.mkdir(parents=True, exist_ok=True)

    if not base and not args.check:
        print("--base is required (the site to sign in to)")
        return 2

    async with async_playwright() as pw:
        # ── --check: the saved session, headless, exactly as the container would ──
        if args.check:
            if not state_file.exists():
                print(f"no saved session at {state_file} — capture one first (no --check)")
                return 2
            if not base:
                try:
                    base = json.loads(recon_file.read_text(encoding="utf-8"))["base"]
                except Exception:
                    print("--base is required (no recorded base to fall back on)")
                    return 2
            browser = await pw.chromium.launch(headless=True)
            try:
                ctx = await browser.new_context(storage_state=str(state_file),
                                                user_agent=_UA,
                                                viewport={"width": 1400, "height": 1000})
                page = await ctx.new_page()
                captured: list[dict[str, Any]] = []
                _install_recorder(page, captured)
                await page.goto(base, wait_until="networkidle",
                                timeout=args.timeout * 1000)
                await page.wait_for_timeout(3000)
                ok = await _landed(page, base, markers, selector, args.require_base)
                captured_ts = datetime.datetime.fromtimestamp(state_file.stat().st_mtime)
                now = datetime.datetime.now()
                age_days = (now - captured_ts).total_seconds() / 86400
                print(f"session (captured {captured_ts:%d %b %H:%M}, "
                      f"{age_days:.2f} days old): "
                      f"{'ALIVE - still signed in' if ok else 'DEAD - bounced to sign-in'}")
                print(f"landed on: {page.url}")
                print(f"api calls seen: {len(captured)}")
                # Append, never overwrite: gate 1 is a TREND, and a single run only ever
                # proves "alive at age N". This is the file that answered Amazon.
                log_file = recon_file.with_name(recon_file.stem + "_check_log.jsonl")
                with log_file.open("a", encoding="utf-8") as f:
                    f.write(json.dumps({
                        "checked_at": now.isoformat(timespec="seconds"),
                        "session_captured_at": captured_ts.isoformat(timespec="seconds"),
                        "session_age_days": round(age_days, 2),
                        "alive": ok,
                        "landed_on": page.url,
                    }) + "\n")
                print(f"appended to {log_file}")
                if ok:
                    _dump(recon_file.with_name(recon_file.stem + "_check.json"),
                          captured, base)
                return 0 if ok else 1
            finally:
                await browser.close()

        # ── capture (and optionally watch): a real window, driven by a human ─────
        browser = await pw.chromium.launch(headless=False, args=["--start-maximized"])
        try:
            reuse = args.reuse and state_file.exists()
            ctx = await browser.new_context(
                storage_state=str(state_file) if reuse else None,
                user_agent=_UA, viewport=None)
            page = await ctx.new_page()
            captured = []
            _install_recorder(page, captured)

            print(f"\nOpening {base} — sign in with YOUR account.")
            print("Warden never sees the password; it only keeps the session afterwards.\n")
            await page.goto(base, wait_until="domcontentloaded",
                            timeout=args.timeout * 1000)

            if not await _wait_for_signin(page, base, markers, selector,
                                          args.require_base, args.signin_timeout):
                print(f"still not landed after {args.signin_timeout}s — "
                      f"currently at {page.url}")
                print("nothing saved. If you ARE signed in and it just can't tell, "
                      "re-run with --signed-in-selector '<a css selector only the "
                      "signed-in page has>'.")
                return 2

            await ctx.storage_state(path=str(state_file))
            print(f"signed in — session saved to {state_file}")

            if args.watch:
                print("\nRECORDING. Now drive the site yourself:")
                print("  * open each child / each page you would want Warden to read")
                print("  * open whatever shows progress, targets, assignments, results")
                print("  * if you want Warden to be able to CHANGE something, do it once")
                print("\nNothing is clicked for you.\n")
                await _prompt("Press Enter here when you're done... ")
                await ctx.storage_state(path=str(state_file))   # keep the freshest
                _dump(recon_file, captured, base)
            else:
                print("(add --watch to record what the site calls while you click around)")
            return 0
        finally:
            await browser.close()


def _dump(path: Path, captured: list[dict[str, Any]], base: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    hosts: dict[str, int] = {}
    for e in captured:
        host = urlparse(e["url"]).netloc
        hosts[host] = hosts.get(host, 0) + 1
    json_paths = sorted({e["path"] for e in captured
                         if "json" in (e.get("content_type") or "").lower()})
    payload = {
        "base": base,
        "recorded_at": datetime.datetime.now().isoformat(timespec="seconds"),
        "calls": captured,
        "summary": {
            "total": len(captured),
            "by_host": hosts,
            "mutations": [f"{e['method']} {e['path']}" for e in captured
                          if e["method"] != "GET"],
            "json_paths": json_paths,
            "any_auth_header": any(e.get("has_auth_header") for e in captured),
            "any_csrf_header": any(e.get("csrf_headers") for e in captured),
            "cookie_only": (not any(e.get("has_auth_header") for e in captured)
                            and any(e.get("sent_cookie") for e in captured)),
        },
    }
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    s = payload["summary"]
    print(f"\nrecorded {s['total']} api call(s) -> {path}")
    print(f"  hosts        : {', '.join(f'{h} x{n}' for h, n in sorted(hosts.items())) or '-'}")
    print(f"  json paths   : {len(json_paths)}")
    print(f"  mutations    : {', '.join(s['mutations']) or 'none recorded'}")
    print(f"  bearer tokens: {'yes' if s['any_auth_header'] else 'no (cookie auth)'}"
          f" | csrf headers: {'yes' if s['any_csrf_header'] else 'no'}")
    print("\ngate 2 (is it JSON?)      : "
          + ("YES" if json_paths else "NO / none seen — check whether the pages are "
                                      "server-rendered, which means DOM scraping"))
    print("gate 3 (how authorised?)  : "
          + ("cookie only — httpx can replay it from the container"
             if s["cookie_only"] else
             "NOT cookie-only — see any_auth_header / csrf_headers above; this may "
             "need a browser-bound adapter"))
    print("gate 1 (survives days?)   : run --check again tomorrow and next week")


def main() -> int:
    # A Windows console (and any redirected run, e.g. a scheduled --check) defaults to
    # the system codepage; a stray non-ASCII byte would crash the print, not the recon.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except Exception:
            pass

    ap = argparse.ArgumentParser(
        description="Capture a session by hand, then record what a site calls — "
                    "the first step for any new Warden source.")
    ap.add_argument("--name", required=True,
                    help="short source key; names the files in data/ (e.g. mathletics)")
    ap.add_argument("--base", default="", help="the site to open and sign in to")
    ap.add_argument("--data-dir", default=str(_REPO_ROOT / "data"))
    ap.add_argument("--state-file", default="", help="override the session path")
    ap.add_argument("--recon-file", default="", help="override the recon dump path")
    ap.add_argument("--watch", action="store_true",
                    help="after sign-in, record every API call while YOU drive the site")
    ap.add_argument("--check", action="store_true",
                    help="headlessly test the SAVED session — the feasibility question")
    ap.add_argument("--reuse", action="store_true",
                    help="start from the saved session (skips sign-in if it still works)")
    ap.add_argument("--signed-in-selector", default="",
                    help="a CSS selector only the signed-in page has; more reliable "
                         "than the URL for an SPA that never changes it")
    ap.add_argument("--signin-markers", default="",
                    help="comma-separated path fragments meaning 'still signing in' "
                         f"(default: {','.join(_DEFAULT_SIGNIN_MARKERS)})")
    ap.add_argument("--require-base", action="store_true", default=True,
                    help="treat landing outside --base as not signed in (default on)")
    ap.add_argument("--any-host", dest="require_base", action="store_false",
                    help="allow landing on another host (portal/IdP-hosted dashboards)")
    ap.add_argument("--timeout", type=int, default=60,
                    help="per-navigation timeout (seconds)")
    ap.add_argument("--signin-timeout", type=int, default=300,
                    help="how long to wait for you to finish signing in (seconds)")
    return asyncio.run(_run(ap.parse_args()))


if __name__ == "__main__":
    sys.exit(main())
