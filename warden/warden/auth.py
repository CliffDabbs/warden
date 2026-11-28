"""Auth — who may *look* at Warden, and who may *change* it.

Two tiers, and the split is the point:

  * **Anyone** on the LAN can see the current state of things — the dashboard, the
    devices, the rules, the reminders, the activity feed. Status is not a secret in a
    house where everyone lives under these rules; being able to see that YouTube is
    blocked until 4pm settles an argument rather than starting one.
  * **A named account** is needed to change any of it. Every mutating request
    (POST/PUT/PATCH/DELETE) — every toggle, quick action, rule edit, device unblock and
    the whole-house protection switch — needs a signed-in user, and the audit line then
    records *which person*, not which device claimed to be which person.

Accounts are `WARDEN_USERS=cliff:pw1,claire:pw2` (the first colon splits, so a password
may contain colons but not commas). `WARDEN_USERNAME`/`WARDEN_PASSWORD` still work and
define one more account, so an existing single-password install keeps working.

With **no accounts configured at all** the whole gate is off and everything is open —
Warden still boots with nothing set up. Set `WARDEN_PUBLIC_VIEW=0` to go back to the old
all-or-nothing behaviour, where signing in is needed even to look.

Deliberately minimal and dependency-free (stdlib hmac/hashlib):
  * on login we set a signed session cookie. The signature uses a secret that is stable
    across restarts (WARDEN_SECRET, or derived from the credentials), so the cookie
    survives reboots and lasts ~10 years — "practically forever".
  * the cookie carries no secret, only `username.hmac(username, password-stamp)`,
    compared in constant time. Fine for a personal LAN tool. Because the signature is
    stamped with that user's own password, changing one person's password signs out
    only that person — as long as WARDEN_SECRET is pinned. Leave it unset and the whole
    secret is derived from the credentials, so any password change signs everyone out.

The HTTP middleware enforces the split; the WebSocket only ever pushes state, so it is
gated on *viewing*, not on control. Static assets and /healthz stay public either way.
"""
from __future__ import annotations

import hashlib
import hmac
import html
import logging
import re
from typing import Mapping, Optional
from urllib.parse import quote

from starlette.requests import Request
from starlette.responses import JSONResponse, RedirectResponse

from .config import Settings

log = logging.getLogger("warden.auth")

COOKIE = "warden_session"
MAX_AGE = 10 * 365 * 24 * 3600           # ~10 years
_PUBLIC_EXACT = {"/login", "/logout", "/healthz", "/favicon.ico"}
_PUBLIC_PREFIX = ("/static/",)
_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})

# Writes a signed-out visitor may still make, honoured ONLY where public viewing is
# already on. The handwriting page is used by a child who has no Warden account and
# never will have one, and refusing to record his own practice would make the page
# useless to the only person it is for. It is a narrow exception and stays narrow:
# the request writes a row to his practice log and moves his own day tally, and it
# cannot assert a result — the server judges the strokes (see routes_practice), so
# the most a forged request can do is add a failed attempt.
#
# The second is his "check now" button, and it is narrow the same way: it re-reads his
# own sources and wakes only the rules already watching his work (checknow.py), which
# then decide exactly as they would at their next look, once every couple of minutes
# at most. It cannot say what the answer is — at worst Warden looks a little sooner.
#
# The last two are his "spot the mistakes": a check of the words he tapped, and
# "another passage". Narrow the same way as /attempt: the server holds where the
# mistakes are and judges the taps, answering only with counts, so a forged request
# can't claim the day's tick without finding them; and a new passage only ever adds
# one to do (the model writes the first few a day, the list the rest).
_PUBLIC_WRITE = {"/api/practice/attempt", "/api/practice/check-now",
                 "/api/practice/spot", "/api/practice/spot/new",
                 # the grid of back-to-front digits: asking to see it, and each tap on
                 # it — judged on the server like a written number, against its clock
                 "/api/practice/mirror/start", "/api/practice/mirror/tap"}

# What a KID account may POST. Running a source is "go and look again"; running a rule
# is "apply the rule you already wrote, now". Neither invents a decision — the rule's
# own conditions still have to hold — so the worst a kid can do is make Warden act on
# the current truth sooner than it would have. Everything that sets state directly
# (switches, groups, devices, protection, editing rules) stays with the parents.
_KID_RUN = (
    re.compile(r"^/api/sources/[^/]+/run$"),
    re.compile(r"^/api/automations/[^/]+/run$"),
    re.compile(r"^/api/handwriting/poll$"),       # "I've scanned it — look now"
)


def kid_may(path: str, method: str) -> bool:
    return method == "POST" and any(r.match(path) for r in _KID_RUN)

# Usernames go into a cookie value verbatim, so keep them to characters that survive
# the trip. Anything else is a configuration mistake, and is dropped with a warning
# rather than silently producing an account nobody can sign in to.
_USERNAME_OK = re.compile(r"^[A-Za-z0-9._-]{1,64}$")

# Reads that are NOT "the current status of things", and so stay behind the login even
# when public viewing is on:
#   * /api/llm[/id] — the verbatim prompts and replies, which quote the household's
#     school messages and every rule's reasoning. The Activity feed still shows that a
#     call happened; reading the transcript is a parent's business.
#   * /api/hosts/{name}/discover — probes the NAS over SSH for how to start and stop
#     its services. That is preparation for a change, not a status read.
#   * /api/attempts — what every device in the house has been looking up. A per-device
#     browsing record, and its "not managed, got through" rows are a list of which
#     devices get round the blocks: exactly what a kid should not be handed.
#   * /api/handwriting/pages[/...] — the scanned pages and the transcripts of what Luke
#     wrote. His own strip (/api/practice/today) says done-or-why-not without either.
#   * /api/devices — MAC addresses, and every unknown address on the network with what
#     it streams: the same "which devices get round the blocks" list as /api/attempts.
#   * /api/actions/reset — the reset preview: what is unblocked by hand, and where.
#   * /api/timeouts — the reasons a parent gave for taking a service away, and the
#     record of each. His strip (/api/practice/today) says what and until when.
_ADMIN_READ_EXACT = {"/api/llm", "/api/attempts", "/api/devices", "/api/actions/reset",
                     "/api/timeouts"}
_ADMIN_READ_PREFIX = ("/api/llm/", "/api/handwriting/pages")
_ADMIN_READ_RE = re.compile(r"^/api/hosts/[^/]+/discover$")


def parse_users(raw: str) -> dict[str, str]:
    """`"cliff:pw1, claire:pw2"` -> `{"cliff": "pw1", "claire": "pw2"}`.

    Split on the FIRST colon, so a password may contain colons; entries are separated
    by commas (or newlines), so a password may not contain a comma.
    """
    out: dict[str, str] = {}
    for entry in (raw or "").replace("\n", ",").split(","):
        entry = entry.strip()
        if not entry:
            continue
        user, sep, password = entry.partition(":")
        user, password = user.strip(), password.strip()
        if not sep or not user or not password:
            log.warning("WARDEN_USERS: ignoring %r — expected user:password", entry)
            continue
        if not _USERNAME_OK.match(user):
            log.warning("WARDEN_USERS: ignoring %r — a username may only use letters, "
                        "digits, dot, dash and underscore", user)
            continue
        out[user] = password
    return out


class Auth:
    """The account list, the cookie signing, and the two questions asked of a request:
    *may it look?* and *may it change something?*"""

    def __init__(self, settings: Settings) -> None:
        accounts = parse_users(settings.auth_users)
        # the original single-account settings still define an account
        if settings.auth_password:
            name = (settings.auth_username or "admin").strip()
            if _USERNAME_OK.match(name):
                accounts.setdefault(name, settings.auth_password)
            else:
                log.warning("WARDEN_USERNAME %r is not a usable username — ignored", name)

        # keyed by casefolded name (so "Cliff" signs in as "cliff"); the value keeps the
        # spelling to display, and the password to stamp signatures with
        kids = parse_users(settings.auth_kids)
        self._accounts: dict[str, tuple[str, str]] = {
            u.casefold(): (u, p) for u, p in {**accounts, **kids}.items()
        }
        # Kid accounts sign in the same way and appear in the audit the same way; the
        # only difference is what the gate lets them POST.
        self._kids: frozenset[str] = frozenset(u.casefold() for u in kids)
        self.enabled = bool(self._accounts)
        # may a signed-out visitor see the status? (the whole point of the two tiers)
        self.public_view = bool(settings.public_view)

        derived = "warden|" + "|".join(
            sorted(f"{k}:{p}" for k, (_, p) in self._accounts.items()))
        self._secret = hashlib.sha256(
            (settings.auth_secret or derived).encode("utf-8")).digest()

        # Consecutive failed sign-ins, for the throttle. Counted globally rather than
        # per-IP on purpose: behind docker bridge networking every request arrives from
        # the gateway address, so per-IP counting would be per-house anyway — and a
        # global count is the one a scripted guesser cannot sidestep by changing device.
        self._fails = 0

    @property
    def usernames(self) -> list[str]:
        return sorted(name for name, _ in self._accounts.values())

    # ── token ────────────────────────────────────────────────────────────────
    def _sig(self, key: str) -> Optional[str]:
        """Signature for a casefolded username, or None if there is no such account.

        Stamped with a hash of that account's own password, so changing one person's
        password invalidates only their cookies (given a pinned WARDEN_SECRET).
        """
        acct = self._accounts.get(key)
        if acct is None:
            return None
        stamp = hashlib.sha256(acct[1].encode("utf-8")).hexdigest()
        return hmac.new(self._secret, f"warden|{key}|{stamp}".encode("utf-8"),
                        hashlib.sha256).hexdigest()

    def make_token(self, username: str) -> str:
        key = username.casefold()
        return f"{key}.{self._sig(key) or ''}"

    def _token_user(self, token: str) -> Optional[str]:
        """The display name this token authenticates, or None if it authenticates nobody."""
        key, sep, sig = token.rpartition(".")
        if not sep:
            return None
        key = key.casefold()
        expected = self._sig(key)
        if expected is None or not hmac.compare_digest(sig, expected):
            return None
        return self._accounts[key][0]

    # ── checks ───────────────────────────────────────────────────────────────
    def check_credentials(self, username: str, password: str) -> Optional[str]:
        """The canonical username on a correct sign-in, else None."""
        if not self.enabled:
            return None
        acct = self._accounts.get((username or "").strip().casefold())
        if acct is None:
            return None
        return acct[0] if hmac.compare_digest(password or "", acct[1]) else None

    # ── sign-in throttle ─────────────────────────────────────────────────────
    def failure_delay(self) -> float:
        """Seconds to stall the next sign-in attempt, after repeated failures.

        Nothing at all for the first few — a mistyped password should not be punished —
        then a doubling wait capped at 8s. That is invisible to a person and ruinous to
        a script working through a word list.
        """
        over = self._fails - 3
        return 0.0 if over <= 0 else float(min(2 ** min(over, 3), 8))

    def note_attempt(self, ok: bool) -> None:
        self._fails = 0 if ok else min(self._fails + 1, 32)

    def user_for(self, cookies: Mapping[str, str]) -> Optional[str]:
        """Who is signed in on this request, or None."""
        if not self.enabled:
            return None
        tok = cookies.get(COOKIE)
        return self._token_user(tok) if tok else None

    def is_kid(self, username: Optional[str]) -> bool:
        return bool(username) and username.casefold() in self._kids

    def role(self, cookies: Mapping[str, str]) -> str:
        """`parent` | `kid` | `viewer` — what this browser is, in one word."""
        if not self.enabled:
            return "parent"
        who = self.user_for(cookies)
        if who is None:
            return "viewer"
        return "kid" if self.is_kid(who) else "parent"

    def can_control(self, cookies: Mapping[str, str]) -> bool:
        """May this request change something? (With no accounts set up: yes, anyone.)"""
        return not self.enabled or self.user_for(cookies) is not None

    def can_view(self, cookies: Mapping[str, str]) -> bool:
        """May this request see the current state?"""
        return (not self.enabled) or self.public_view or self.user_for(cookies) is not None

    # kept under its old name — it always meant "is this request allowed to act"
    def check_cookies(self, cookies: Mapping[str, str]) -> bool:
        return self.can_control(cookies)


def signed_in_user(request: Request) -> Optional[str]:
    """The account the middleware attached to this request (None when signed out)."""
    return (request.scope.get("state") or {}).get("warden_user")


def actor(request: Request) -> str:
    """The audit `actor` for a request: `user:cliff`, or plain `user` with no accounts.

    The Activity feed splits an actor on ":" to colour its badge, so a named actor keeps
    the same "user" colour while finally saying *which* user.
    """
    who = signed_in_user(request)
    return f"user:{who}" if who else "user"


def _admin_read(path: str) -> bool:
    return (path in _ADMIN_READ_EXACT
            or path.startswith(_ADMIN_READ_PREFIX)
            or bool(_ADMIN_READ_RE.match(path)))


def safe_next(raw: str) -> str:
    """A redirect target that cannot leave this site.

    Must be one leading slash and nothing that a browser would read as the start of an
    authority — `//host` is protocol-relative, and several browsers treat `/\host` the
    same way. Anything else becomes the dashboard.
    """
    return raw if (raw.startswith("/") and not raw.startswith(("//", "/\\"))) else "/"


def _deny(path: str, method: str, detail: str, status: int = 401):
    """401 for the SPA's fetches, a redirect to the login page for a browser."""
    if path.startswith("/api/") or path == "/ws":
        return JSONResponse({"detail": detail}, status_code=status)
    nxt = f"?next={quote(path, safe='/')}" if method in _SAFE_METHODS and path != "/" else ""
    return RedirectResponse(f"/login{nxt}", status_code=303)


def make_auth_middleware(auth: Auth):
    """ASGI HTTP middleware dispatch enforcing view/control (no-op with no accounts)."""

    async def dispatch(request: Request, call_next):
        # Attach the signed-in user to the request even when the gate is off, so route
        # handlers have one place to ask and audit lines read the same either way.
        user = auth.user_for(request.cookies) if auth.enabled else None
        request.scope.setdefault("state", {})["warden_user"] = user

        path = request.url.path
        method = request.method.upper()
        is_kid = user is not None and auth.is_kid(user)

        # A parent (or an unguarded Warden) passes straight through.
        if not auth.enabled or (user is not None and not is_kid):
            return await call_next(request)

        if path in _PUBLIC_EXACT or path.startswith(_PUBLIC_PREFIX):
            return await call_next(request)

        # ── a kid: may look at anything a viewer may, and may press Run ──────
        if is_kid:
            if method in _SAFE_METHODS and not _admin_read(path):
                return await call_next(request)
            if kid_may(path, method) or path in _PUBLIC_WRITE:
                return await call_next(request)
            return _deny(path, method,
                         "that needs a grown-up — you can run the sources and rules")

        # ── nobody is signed in ──────────────────────────────────────────────
        if not auth.public_view:
            return _deny(path, method, "sign in to use Warden")
        if method not in _SAFE_METHODS and path not in _PUBLIC_WRITE:
            return _deny(path, method,
                         "read-only — sign in to change anything in Warden")
        if _admin_read(path):
            return _deny(path, method, "sign in to read this")
        return await call_next(request)

    return dispatch


# ── login page (dark, matches the app) ───────────────────────────────────────
def login_page(error: bool = False, public_view: bool = True, next_url: str = "/") -> str:
    msg = ('<p class="err">Wrong username or password.</p>' if error else "")
    back = ('<a class="back" href="/">&larr; back to the status page</a>' if public_view else "")
    # goes straight into value="…" below, so escape it — a `next` carrying a quote is
    # otherwise an injection point on the one page that is public by definition
    nxt = html.escape(safe_next(next_url), quote=True)
    why = ("Anyone can see what Warden is doing. Signing in is what lets you change it."
           if public_view else "Warden is private on this network.")
    return f"""<!doctype html><html lang="en"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Warden - sign in</title>
<style>
  :root {{ color-scheme: dark; }}
  * {{ box-sizing: border-box; }}
  body {{ margin:0; min-height:100vh; display:grid; place-items:center;
    font-family: ui-sans-serif, system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
    background: radial-gradient(1200px 600px at 50% -10%, #1b2440 0%, #0b0f1a 60%); color:#e7ecf5; }}
  .card {{ width:min(92vw,380px); background:#131826; border:1px solid #232a3d;
    border-radius:16px; padding:32px 28px; box-shadow:0 20px 60px rgba(0,0,0,.45); }}
  .brand {{ display:flex; align-items:center; gap:12px; margin-bottom:10px; }}
  .brand svg {{ width:36px; height:36px; }}
  .brand h1 {{ font-size:20px; margin:0; font-weight:700; }}
  .brand span {{ display:block; font-size:12px; color:#8b93a7; font-weight:400; }}
  .why {{ font-size:13px; color:#8b93a7; margin:0; line-height:1.5; }}
  label {{ display:block; font-size:12px; color:#9aa3b8; margin:14px 0 6px; }}
  input {{ width:100%; padding:11px 13px; border-radius:10px; border:1px solid #2b3350;
    background:#0d1120; color:#e7ecf5; font-size:15px; }}
  input:focus {{ outline:none; border-color:#5b7cfa; box-shadow:0 0 0 3px rgba(91,124,250,.25); }}
  button {{ width:100%; margin-top:20px; padding:12px; border:0; border-radius:10px;
    background:linear-gradient(180deg,#6b8afd,#5b7cfa); color:#fff; font-size:15px;
    font-weight:600; cursor:pointer; }}
  button:hover {{ filter:brightness(1.06); }}
  .err {{ color:#ff8a8a; font-size:13px; margin:14px 0 0; }}
  .back {{ display:block; margin-top:18px; text-align:center; font-size:13px;
    color:#8b93a7; text-decoration:none; }}
  .back:hover {{ color:#c3cbdd; }}
</style></head><body>
  <form class="card" method="post" action="/login">
    <div class="brand">
      <svg viewBox="0 0 24 24" fill="none"><path d="M12 2l7 3v6c0 4.5-3 8-7 9-4-1-7-4.5-7-9V5l7-3z"
        fill="#5b7cfa"/><path d="M9 12l2 2 4-4" stroke="#fff" stroke-width="2"
        stroke-linecap="round" stroke-linejoin="round"/></svg>
      <div><h1>Warden</h1><span>parental control hub</span></div>
    </div>
    <p class="why">{why}</p>
    <input type="hidden" name="next" value="{nxt}">
    <label for="u">Username</label>
    <input id="u" name="username" autocomplete="username" autofocus required>
    <label for="p">Password</label>
    <input id="p" name="password" type="password" autocomplete="current-password" required>
    {msg}
    <button type="submit">Sign in</button>
    {back}
  </form>
</body></html>"""
