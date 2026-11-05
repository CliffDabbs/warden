#!/usr/bin/env python3
"""Who tried to reach YouTube, Netflix & co — the query-log collector, offline.

No network, no LLM, no live AdGuard: a scripted stand-in answers the query log, the
blocked-services catalogue (a real subset of AdGuard's, in fixtures/) and the client
lists; storage is a throwaway SQLite file per scenario; the API is the real app under
TestClient with its lifespan NOT run, so no collector loop starts and nothing can reach
the real AdGuard at 10.7.11.29.

    python scripts/test_attempts.py

What it holds:
  * a looked-up name is filed under the service whose rule covers it, the way AdGuard
    matches the same rule — www.youtube.com and i.ytimg.com are YouTube; notyoutube.com
    and youtube.com.evil.example are nothing; `||espn.in` really does take espn.info
  * a row is counted ONCE: every poll re-reads rows already counted, and so does a
    restart — AdGuard's buffer does not move on just because Warden did
  * a stretch AdGuard threw away is recorded as a gap, once, and never as "quiet"
  * a device is named by its own AdGuard client, never by a CIDR catch-all like
    10.7.11.0/26 — that names half the house, which is the answer this page exists to beat
  * Netflix telemetry dropped by a tracker list is not "Netflix blocked"
  * the page is for parents: signed out or a kid, it is a 401
  * in fake mode the collector reads nothing and says so, rather than inventing traffic
"""
from __future__ import annotations

import asyncio
import contextlib
import inspect
import json
import os
import sys
import tempfile
import traceback
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

with contextlib.suppress(Exception):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

TMP = Path(tempfile.mkdtemp(prefix="warden-attempts-"))

# Set BEFORE importing warden.main — build_app() runs at import and load_dotenv never
# overrides what is set. The real .env points WARDEN_DB at data/warden.db, the live
# container's database; opening that from the host corrupts it.
os.environ.update({
    "WARDEN_DB": str(TMP / "attempts-app.db"),
    "ADGUARD_MODE": "fake", "ADGUARD_USER": "", "ADGUARD_PASS": "",
    "WARDEN_LLM": "off", "ANTHROPIC_API_KEY": "",
    "WARDEN_USERS": "cliff:cliff-pw", "WARDEN_KIDS": "luke:luke-pw",
    "WARDEN_USERNAME": "admin", "WARDEN_PASSWORD": "",
    "WARDEN_SECRET": "test-secret-pinned", "WARDEN_PUBLIC_VIEW": "1",
    "WARDEN_TZ": "Europe/London",
})

from fastapi.testclient import TestClient                            # noqa: E402

from warden.adguard.fake import FakeAdGuard                           # noqa: E402
from warden.adguard.service import AdGuardService                     # noqa: E402
from warden.config import Settings                                    # noqa: E402
from warden.db import DB                                              # noqa: E402
from warden.main import build_app                                     # noqa: E402
from warden.models import (ClientConfig, GroupConfig, QueryLogConfig,  # noqa: E402
                           ServiceConfig, WardenConfig, utcnow)
from warden.querylog import (ENCRYPTED_DNS, QueryLogCollector,        # noqa: E402
                             ServiceMatcher, build_index, hint_for, looks_like,
                             outcome, parse_time, row_key)

PASS, FAIL = [], []


def check(name, got, want):
    if got == want:
        PASS.append(name)
        print(f"  PASS  {name}")
    else:
        FAIL.append(name)
        print(f"  FAIL  {name}\n          got  {got!r}\n          want {want!r}")


def check_true(name, got):
    check(name, bool(got), True)


# ── fixtures: the house, the catalogue, the clients, the rows ───────────────
CATALOG = json.loads((HERE / "fixtures" / "blocked_services.json").read_text(encoding="utf-8"))
BST = timezone(timedelta(hours=1))


def build_config(**querylog) -> WardenConfig:
    return WardenConfig(
        groups=[GroupConfig(name="kids", tag="user_child", match_tags=["user_child"]),
                GroupConfig(name="tv", match_tags=["device_tv"])],
        clients=[ClientConfig(name="Asta iPad", group="kids", ids=["10.7.11.31"], subject="asta"),
                 ClientConfig(name="Living Room TV", group="tv", ids=["10.7.11.155"])],
        # tiktok/roblox deliberately absent: the page must still see them
        services=[ServiceConfig(id="youtube", name="YouTube", groups=["kids", "tv"]),
                  ServiceConfig(id="netflix", name="Netflix", groups=["kids", "tv"])],
        querylog=QueryLogConfig(**querylog),
    )


class ScriptedAdGuard(FakeAdGuard):
    """The fake, plus AdGuard's real catalogue and a CIDR catch-all like the live one."""

    def __init__(self, config: WardenConfig) -> None:
        super().__init__(config)
        self._clients["10.7.11.0/26"] = {"name": "10.7.11.0/26", "ids": ["10.7.11.0/26"],
                                         "tags": ["device_other"], "blocked_services": []}
        self._auto_clients = [
            {"ip": "10.7.11.40", "name": "surface.home.arpa", "source": "rDNS"},
            {"ip": "10.7.11.27", "name": "", "source": "ARP"},
            {"ip": "10.7.11.160", "name": "", "source": "ARP"},          # never asks
            {"ip": "10.7.11.31", "name": "asta-ipad.home.arpa", "source": "rDNS"},
        ]
        self.calls: list[tuple[int, str]] = []

    async def get_blocked_services_catalog(self):
        return json.loads(json.dumps(CATALOG))

    async def get_querylog(self, limit, older_than=""):
        self.calls.append((int(limit), older_than))
        return await super().get_querylog(limit, older_than)


def stamp(dt: datetime) -> str:
    """AdGuard's own shape: local offset, nanoseconds."""
    return dt.astimezone(BST).strftime("%Y-%m-%dT%H:%M:%S.%f") + "123+01:00"


def row(t: datetime, client: str, host: str, reason: str = "NotFilteredNotFound", **kw) -> dict:
    return {"time": stamp(t), "client": client, "question": {"name": host, "type": "A", "class": "IN"},
            "reason": reason, "elapsedMs": "0.5", "client_info": {"name": "10.7.11.0/26"}, **kw}


def make(tag: str, **querylog):
    """A collector over a scripted, 'live' AdGuard and a fresh DB."""
    cfg = build_config(**querylog)
    settings = Settings(db_path=str(TMP / f"{tag}.db"), tz="Europe/London",
                        adguard_url="http://10.7.11.29")
    db = DB(settings.db_path)
    svc = AdGuardService(settings, cfg)
    fake = ScriptedAdGuard(cfg)
    svc._fake = svc._backend = fake
    svc.mode = "live"                   # _live stays None: no network is possible
    ctx = types.SimpleNamespace(settings=settings, config=cfg, db=db, adguard=svc)
    return QueryLogCollector(ctx), fake, ctx


def total(db: DB, field: str = None) -> int:
    rows = db.service_hits_since("2000-01-01")
    if field:
        return sum(r[field] for r in rows)
    return sum(r["allowed"] + r["blocked"] + r["tracker"] + r["restricted"] for r in rows)


# ── pure pieces ──────────────────────────────────────────────────────────────
def test_parse_time():
    print("-- time parsing ------------------------------------------------")
    t = parse_time("2026-09-28T22:15:38.465432652+01:00")
    check("a nanosecond +01:00 stamp becomes aware UTC", t,
          datetime(2026, 9, 28, 21, 15, 38, 465432, tzinfo=timezone.utc))
    check("…as does a Z stamp", parse_time("2026-09-28T21:15:38Z"),
          datetime(2026, 9, 28, 21, 15, 38, tzinfo=timezone.utc))
    check("…and one with trailing zeros trimmed", parse_time("2026-09-28T22:15:38.1+01:00"),
          datetime(2026, 9, 28, 21, 15, 38, 100000, tzinfo=timezone.utc))
    check("rubbish is None, not an exception", parse_time("yesterday"), None)
    a = row(utcnow(), "10.7.11.31", "youtube.com")
    check("a row's key is stable", row_key(a), row_key(dict(a)))
    check("…and differs by client", row_key(a) == row_key({**a, "client": "10.7.11.32"}), False)


def test_outcome():
    print("-- what happened to a lookup ----------------------------------")
    check("a service block is a block", outcome({"reason": "FilteredBlockedService"}), "blocked")
    check("a custom rule (list 0) is a block",
          outcome({"reason": "FilteredBlackList", "rules": [{"filter_list_id": 0}]}), "blocked")
    check("a subscribed ad/tracker list is 'tracker', not a block",
          outcome({"reason": "FilteredBlackList", "rules": [{"filter_list_id": 1}]}), "tracker")
    check("safe search is 'restricted'", outcome({"reason": "FilteredSafeSearch"}), "restricted")
    check("an allow-listed lookup is allowed", outcome({"reason": "NotFilteredWhiteList"}), "allowed")
    check("a plain lookup is allowed", outcome({"reason": "NotFilteredNotFound"}), "allowed")
    check("a rewrite to NXDOMAIN is a block",
          outcome({"reason": "RewriteRule", "status": "NXDOMAIN"}), "blocked")
    check("a rewrite to 0.0.0.0 is a block",
          outcome({"reason": "RewriteRule", "answer": [{"value": "0.0.0.0"}]}), "blocked")
    check("parental is a block", outcome({"reason": "FilteredParental"}), "blocked")


def test_matcher():
    print("-- hostname -> service, AdGuard's way --------------------------")
    everything = ServiceMatcher(CATALOG, lambda sid, g: True)
    m = everything.match
    check("www.youtube.com is YouTube", m("www.youtube.com"), "youtube")
    check("i.ytimg.com is YouTube", m("i.ytimg.com"), "youtube")
    check("a googlevideo shard is YouTube", m("rr3---sn-a5mekn6d.googlevideo.com"), "youtube")
    check("case and a trailing dot don't matter", m("WWW.YouTube.COM."), "youtube")
    check("notyoutube.com is nothing", m("notyoutube.com"), None)
    check("youtube.com.evil.example is nothing", m("youtube.com.evil.example"), None)
    check("a Netflix TV's API host is Netflix", m("nrdp26.prod.ftl.netflix.com"), "netflix")
    check("netflix's wildcard beats amazon's $dnstype catch-all",
          m("dualstack.apiproxy-123.amazonaws.com"), "netflix")
    check("…while any other amazonaws host is amazon's", m("s3.amazonaws.com"), "amazon")
    check("`||espn.in` takes espn.info too, as AdGuard does", m("espn.info"), "espn")
    check("`|netflix.com.edgesuite.net^` is exact", m("netflix.com.edgesuite.net"), "netflix")
    check("…and not a subdomain of it", m("x.netflix.com.edgesuite.net"), None)
    check("qq.com is QQ", m("im.qq.com"), "qq")
    check("…but $denyallow hands wx.qq.com to WeChat", m("wx.qq.com"), "wechat")
    check("a mid-name wildcard (vimeo) matches", m("skyfire.vod-adaptive.akamaized.net"), "vimeo")
    check("a /regex/ rule (spotify) matches", m("x._spotify-connect._tcp.local"), "spotify")
    check("`||slack-files.com ^` (literal space) never matches", m("slack-files.com"), None)
    check("primevideo.com goes to the narrower amazon_streaming", m("primevideo.com"),
          "amazon_streaming")
    check("the catalogue's display names are kept", everything.names.get("disneyplus"), "Disney+")

    streaming_only = ServiceMatcher(CATALOG, lambda sid, g: g == "streaming").match
    check("an unwatched group is not matched (roblox is gaming)",
          streaming_only("www.roblox.com"), None)
    check("…nor the noisy amazon catch-all when shopping isn't watched",
          streaming_only("s3.amazonaws.com"), None)


def test_fingerprints():
    print("-- what an address looks like --------------------------------")
    check("a Samsung TV's phone-home is recognised",
          hint_for("lcprd1.samsungcloudsolution.net"), "Samsung TV")
    check("dns.google is an encrypted-DNS attempt", hint_for("dns.google"), ENCRYPTED_DNS)
    check("…and so is a subdomain of cloudflare-dns.com",
          hint_for("mozilla.cloudflare-dns.com"), ENCRYPTED_DNS)
    check("a Netflix device platform host marks a TV or box",
          hint_for("nrdp26.logs.netflix.com"), "TV or streaming box")
    check("the Fire tablet's portal check marks it", hint_for("tabletcaptiveportal.com"),
          "Fire TV / Fire tablet")
    check("a PC with a few oculus lookups is still a Windows PC",
          looks_like({"Windows PC": 115, "Meta Quest": 4}), "Windows PC")
    check("two stray lookups are not evidence", looks_like({"Samsung TV": 2}), None)
    check("the Shield reads as Android TV, not a phone",
          looks_like({"Android device": 26, "Android TV / Google TV": 8}), "Android TV / Google TV")
    check("encrypted DNS is never a device type", looks_like({ENCRYPTED_DNS: 50}), None)


def test_index():
    print("-- naming an address -----------------------------------------")
    idx = build_index({
        "clients": [{"name": "10.7.11.0/26", "ids": ["10.7.11.0/26"]},
                    {"name": "Asta iPad", "ids": ["10.7.11.31", "aa:bb:cc:dd:ee:ff"]},
                    {"name": "Phone6", "ids": ["FD00::0001"]}],
        "auto_clients": [{"ip": "10.7.11.31", "name": "asta-ipad.home.arpa", "source": "rDNS"},
                         {"ip": "10.7.11.40", "name": "surface.home.arpa", "source": "rDNS"},
                         {"ip": "10.7.11.160", "name": "", "source": "ARP"}],
        "groups": {"Asta iPad": "kids"},
    })
    check("a persistent client's exact address wins over its rDNS name",
          (idx["10.7.11.31"]["name"], idx["10.7.11.31"]["group"]), ("Asta iPad", "kids"))
    check("the CIDR catch-all names nobody", "10.7.11.5" in idx, False)
    check("an rDNS name is used when there's no client",
          (idx["10.7.11.40"]["name"], idx["10.7.11.40"]["source"]), ("surface.home.arpa", "rDNS"))
    check("a nameless ARP entry is kept (proof it exists) with no name",
          idx["10.7.11.160"]["name"], None)
    check("IPv6 ids are canonicalised", idx["fd00::1"]["name"], "Phone6")


# ── the collector ────────────────────────────────────────────────────────────
async def test_counts_once():
    print("-- a row is counted once --------------------------------------")
    col, fake, ctx = make("once")
    now = utcnow()
    fake._querylog = [
        row(now - timedelta(seconds=5), "10.7.11.31", "www.youtube.com", "FilteredBlockedService",
            service_name="youtube"),
        row(now - timedelta(seconds=6), "10.7.11.40", "www.tiktok.com"),
        row(now - timedelta(seconds=6), "10.7.11.41", "www.tiktok.com"),     # same instant
        row(now - timedelta(seconds=7), "10.7.11.168", "nrdp26.logs.netflix.com",
            "FilteredBlackList", rules=[{"filter_list_id": 1}]),
        row(now - timedelta(seconds=8), "10.7.11.27", "api.bitget.com.cdn.cloudflare.net"),
        # the stale tail of a log that stopped being saved: never counted
        row(now - timedelta(days=13), "10.7.11.50", "www.youtube.com"),
    ]
    n = await col.poll_once()
    check("the first poll counts the five fresh rows, not the stale one", n, 5)
    check("a poll again over the same buffer counts nothing", await col.poll_once(), 0)
    fake._querylog.insert(0, row(now - timedelta(seconds=1), "10.7.11.40", "i.ytimg.com"))
    check("…and one new row is one new count", await col.poll_once(), 1)
    col.flush()
    hits = {(h["client"], h["service"]): h for h in ctx.db.service_hits_since("2000-01-01")}
    check("rows at the same instant from two devices are both there",
          {k for k in hits if k[1] == "tiktok"}, {("10.7.11.40", "tiktok"), ("10.7.11.41", "tiktok")})
    check("tiktok is counted though Warden has no tiktok switch",
          hits[("10.7.11.40", "tiktok")]["allowed"], 1)
    check("Asta's blocked YouTube is a block", hits[("10.7.11.31", "youtube")]["blocked"], 1)
    check("Netflix telemetry on a tracker list is 'tracker', not a block",
          (hits[("10.7.11.168", "netflix")]["tracker"], hits[("10.7.11.168", "netflix")]["blocked"]),
          (1, 0))
    check("a lookup of no watched service is not a hit", ("10.7.11.27", None) in hits, False)
    devs = {d["client"]: d for d in ctx.db.lookup_devices()}
    check("…but the address is still in the device list", devs["10.7.11.27"]["lookups"], 1)
    check("the stale row's device was not counted either", "10.7.11.50" in devs, False)


async def test_restart():
    print("-- a restart does not recount the buffer -----------------------")
    col, fake, ctx = make("restart")
    now = utcnow()
    fake._querylog = [row(now - timedelta(seconds=s), "10.7.11.31", "www.youtube.com")
                      for s in (3, 4, 5)]
    await col.poll_once()
    await col.stop()                               # final flush, as on shutdown
    again = QueryLogCollector(ctx)                 # a new process over the same DB
    fake._querylog.insert(0, row(now - timedelta(seconds=1), "10.7.11.31", "youtube.com"))
    n = await again.poll_once()
    again.flush()
    check("after a restart only the one new row counts", n, 1)
    check("…so the tally is four, not seven", total(ctx.db), 4)
    check("collecting-since survives the restart", again.status()["since"] is not None, True)


async def test_gap():
    print("-- rows AdGuard threw away are a gap, not a quiet spell ----------")
    col, fake, ctx = make("gap")
    now = utcnow()
    fake._querylog = [row(now - timedelta(minutes=10), "10.7.11.31", "youtube.com")]
    await col.poll_once()
    # the buffer was flushed and the write failed: our row is gone, and the page now
    # runs from new rows straight into the file's stale tail
    fake._querylog = [row(now - timedelta(minutes=1), "10.7.11.31", "youtube.com"),
                      row(now - timedelta(days=13), "10.7.11.31", "youtube.com")]
    n = await col.poll_once()
    st = col.status()
    check("the new row counts, the stale tail doesn't", n, 1)
    check("one gap is recorded", len(st["gaps"]), 1)
    check("…spanning about nine minutes", 500 <= st["gap_seconds_24h"] <= 560, True)
    await col.poll_once()
    check("polling again over the same page records no second gap", len(col.status()["gaps"]), 1)
    fake._querylog = []                            # buffer emptied, nothing new yet
    await col.poll_once()
    check("an empty page is not a gap by itself", len(col.status()["gaps"]), 1)

    print("-- …and AdGuard's own unsaved log is reported, steadily ----------")
    fake._querylog = ([row(now - timedelta(seconds=s), "10.7.11.31", "youtube.com")
                       for s in range(1, 300)]
                      + [row(now - timedelta(days=13), "10.7.11.31", "youtube.com")])
    col._stale_probe_at = None                     # the ten-minute probe is due
    await col.poll_once()
    check("the saved log's stale tail is reported as AdGuard's newest saved row",
          (col.status()["adguard_log"]["saved_log_newest"] or "")[:10],
          (now - timedelta(days=13)).date().isoformat())
    col._limit = 200                               # a normal poll's page never reaches the file
    await col.poll_once()
    check("…and the warning does not flicker with the buffer's fill level",
          col.status()["adguard_log"]["saved_log_newest"] is not None, True)


async def test_catch_up():
    print("-- a burst bigger than one page is paged back through --------------")
    col, fake, ctx = make("catchup")
    now = utcnow()
    fake._querylog = [row(now - timedelta(minutes=50), "10.7.11.31", "youtube.com")]
    await col.poll_once()
    col._limit = 200
    fake._querylog = [row(now - timedelta(seconds=i), "10.7.11.40", "www.tiktok.com")
                      for i in range(1, 501)] + fake._querylog
    fake.calls.clear()
    n = await col.poll_once()
    check("all 500 rows of the burst are counted", n, 500)
    check("no gap: the last row was found", col.status()["gaps"], [])
    check("the re-read went past the memory buffer before paging",
          [c for c in fake.calls[:2]], [(200, ""), (1500, "")])
    col._limit = 200
    base = utcnow()                                # newer than the first burst, not future
    fake._querylog = [row(base - timedelta(microseconds=100 * i), "10.7.11.41",
                          "www.tiktok.com") for i in range(1, 2601)] + fake._querylog
    fake.calls.clear()
    n = await col.poll_once()
    check("a 2600-row burst is paged back through in full", n, 2600)
    check("…with AdGuard's own `oldest` passed back verbatim",
          any(o and o.endswith("123+01:00") for _, o in fake.calls), True)
    check("…and still no gap", col.status()["gaps"], [])


async def test_ignore_and_service_name():
    print("-- config: ignored clients, and AdGuard's own service verdict ----------")
    col, fake, ctx = make("ignore", ignore_clients=["10.7.11.27"], watch_groups=["streaming"])
    now = utcnow()
    fake._querylog = [
        row(now - timedelta(seconds=2), "10.7.11.27", "www.youtube.com"),
        row(now - timedelta(seconds=3), "10.7.11.40", "www.roblox.com"),     # gaming: unwatched
        row(now - timedelta(seconds=4), "10.7.11.41", "www.roblox.com", "FilteredBlockedService",
            service_name="roblox"),
    ]
    await col.poll_once()
    col.flush()
    hits = {(h["client"], h["service"]) for h in ctx.db.service_hits_since("2000-01-01")}
    check("an ignored address is never recorded", any(c == "10.7.11.27" for c, _ in hits), False)
    check("an unwatched service looked up freely is not a hit", ("10.7.11.40", "roblox") in hits, False)
    check("…but one AdGuard blocked AS that service always is", ("10.7.11.41", "roblox") in hits, True)


async def test_fake_mode_and_prune():
    print("-- fake mode reads nothing; old hours are forgotten ------------------")
    col, fake, ctx = make("fake")
    ctx.adguard.mode = "fake"
    fake._querylog = [row(utcnow(), "10.7.11.31", "youtube.com")]
    check("in fake mode a poll reads nothing", await col.poll_once(), 0)
    check("…and the page says why", col.status()["state"], "fake")
    old = (utcnow() - timedelta(days=40)).replace(minute=0, second=0, microsecond=0).isoformat()
    ctx.db.querylog_flush([{"hour": old, "client": "10.7.11.31", "service": "youtube",
                            "allowed": 3, "first_seen": old, "last_seen": old, "domains": {}}],
                          [], {})
    ctx.adguard.mode = "live"
    await col.poll_once()                          # first poll prunes past keep_days
    check("hours older than keep_days are pruned",
          [h for h in ctx.db.service_hits_since("2000-01-01") if h["hour"] == old], [])


async def test_report():
    print("-- the page's payload ----------------------------------------------")
    col, fake, ctx = make("report")
    now = utcnow()
    fake._stats = {"top_clients": [{"10.7.11.31": 900}, {"10.7.11.5": 40}, {"10.7.11.162": 107}]}
    fake._querylog = [
        row(now - timedelta(seconds=2), "10.7.11.31", "www.youtube.com", "FilteredBlockedService",
            service_name="youtube"),
        row(now - timedelta(seconds=3), "10.7.11.5", "www.tiktok.com"),
        row(now - timedelta(seconds=4), "10.7.11.162", "dns.google"),
        row(now - timedelta(seconds=5), "10.7.11.162", "tabletcaptiveportal.com"),
        row(now - timedelta(seconds=6), "10.7.11.162", "tabletcaptiveportal.com"),
        row(now - timedelta(seconds=7), "10.7.11.162", "tabletcaptiveportal.com"),
    ]
    await col.poll_once()
    rep = await col.report(24)                     # unflushed counts must show up
    rows = {(r["client"], r["service"]): r for r in rep["rows"]}
    asta = rows[("10.7.11.31", "youtube")]
    check("Asta's iPad is named from its own client, and managed by kids",
          (asta["name"], asta["managed"], asta["group"]), ("Asta iPad", True, "kids"))
    inside = rows[("10.7.11.5", "tiktok")]
    check("an address inside the /26 is NOT named after the catch-all",
          (inside["name"], inside["name_source"], inside["managed"]), (None, "ip", False))
    check("the unmanaged device that got through is counted per service",
          [s["unmanaged_allowed"] for s in rep["services"] if s["id"] == "tiktok"], [1])
    check("the service's display name comes from AdGuard's catalogue",
          inside["service_name"], "TikTok")
    check("an hourly timeline comes with each row", len(inside["timeline"]), 1)
    devs = {d["client"]: d for d in rep["devices"]}
    check("AdGuard's 24h count is on each device", devs["10.7.11.31"]["lookups_24h"], 900)
    check("the Fire tablet looks like one", devs["10.7.11.162"]["looks_like"], "Fire TV / Fire tablet")
    check("…and is flagged for asking for its own DNS", devs["10.7.11.162"]["encrypted_dns"], 1)
    silent = {d["client"] for d in rep["silent"]}
    check("an ARP-only address with no lookups is in the silent list", "10.7.11.160" in silent, True)
    check("…and one that asked is not", "10.7.11.31" in silent, False)
    check("a 30-day window is drawn by day", (await col.report(720))["timeline_unit"], "day")


async def test_review_fixes():
    print("-- what the adversarial review found ---------------------------------")
    # background hosts: the App Store, Edge's config, website pixels are not "using" a service
    col, fake, ctx = make("background")
    now = utcnow()
    fake._querylog = [
        row(now - timedelta(seconds=2), "10.7.11.167", "bag.itunes.apple.com"),
        row(now - timedelta(seconds=3), "10.7.11.167", "p17-buy.itunes.apple.com"),
        row(now - timedelta(seconds=4), "10.7.11.50", "config.edge.skype.com"),
        row(now - timedelta(seconds=5), "10.7.11.50", "config.teams.microsoft.com"),
        row(now - timedelta(seconds=6), "10.7.11.50", "analytics.tiktok.com"),
        row(now - timedelta(seconds=7), "10.7.11.50", "tr6.snapchat.com"),
        row(now - timedelta(seconds=8), "10.7.11.50", "xsts.auth.xboxlive.com"),
        row(now - timedelta(seconds=9), "10.7.11.40", "www.snapchat.com"),         # real use
        row(now - timedelta(seconds=10), "10.7.11.41", "analytics.tiktok.com",     # blocked AS tiktok
            "FilteredBlockedService", service_name="tiktok"),
    ]
    await col.poll_once()
    col.flush()
    hits = {(h["client"], h["service"]) for h in ctx.db.service_hits_since("2000-01-01")}
    check("App Store, Edge config, Teams config, pixels and Game Bar are not attempts",
          {k for k in hits if k[0] in ("10.7.11.167", "10.7.11.50")}, set())
    check("…while real Snapchat use still is", ("10.7.11.40", "snapchat") in hits, True)
    check("…and AdGuard's own 'blocked as TikTok' verdict is never second-guessed",
          ("10.7.11.41", "tiktok") in hits, True)

    # `||d` without ^ ranks as specifically as its ^ form (Valorant's CDN vs Riot's)
    m = ServiceMatcher(CATALOG, lambda sid, g: True).match
    check("Valorant's own CDN host is Valorant, not Riot Games", m("valorant.scd.riotcdn.net"), "valorant")
    check("…while the rest of riotcdn.net stays Riot Games", m("lol.dyn.riotcdn.net"), "riot_games")

    # no catalogue, no reading: rows wait in AdGuard rather than being consumed blind
    col, fake, ctx = make("nocatalog")
    real = fake.get_blocked_services_catalog

    async def down():
        raise RuntimeError("timeout")
    fake.get_blocked_services_catalog = down
    fake._querylog = [row(utcnow() - timedelta(seconds=2), "10.7.11.40", "www.tiktok.com")]
    raised = False
    try:
        await col.poll_once()
    except RuntimeError:
        raised = True
    check("with the catalogue unreadable a poll fails instead of consuming rows", raised, True)
    fake.get_blocked_services_catalog = real
    col._matcher_at = None
    check("…and once it's back the waiting row is counted", await col.poll_once(), 1)

    # a first read into an empty buffer and a stale file tail must not set the mark
    col, fake, ctx = make("staletail")
    fake._querylog = [row(utcnow() - timedelta(days=13), "10.7.11.31", "youtube.com")]
    await col.poll_once()
    check("a stale tail alone sets no high-water mark", col._max_seen, None)
    fake._querylog.insert(0, row(utcnow() - timedelta(seconds=1), "10.7.11.31", "youtube.com"))
    await col.poll_once()
    check("…so 'counting since' is today, not 13 days ago",
          (col.status()["since"] or "")[:10], utcnow().date().isoformat())

    # a high-water mark in the future (clock stepped back) is pulled back to now
    col, fake, ctx = make("clock")
    fake._querylog = [row(utcnow() - timedelta(seconds=30), "10.7.11.31", "youtube.com")]
    await col.poll_once()
    col._max_seen = utcnow() + timedelta(hours=1)
    fake._querylog.insert(0, row(utcnow() - timedelta(seconds=1), "10.7.11.40", "www.tiktok.com"))
    check("a future high-water mark does not hide the next hour's rows", await col.poll_once(), 1)

    # the missed-time figure is a tally: hundreds of small gaps, and one huge one, add up right
    col, fake, ctx = make("tally")
    now = utcnow()
    for i in range(600):
        a = now - timedelta(hours=23) + timedelta(seconds=137 * i)
        col._record_gap(a, a + timedelta(seconds=7), now)
    check("600 seven-second gaps are 70 minutes, not the last 50 of them",
          round(col._missed_seconds(now) / 60), 70)
    col._missed.clear()
    col._record_gap(now - timedelta(hours=30), now - timedelta(minutes=10), now)
    check("a 30-hour outage counts at most the 24 hours in the window",
          col._missed_seconds(now) <= 24 * 3600, True)
    check("…and only ten gaps are listed", len(col._gaps) <= 10, True)

    # the page's payload
    col, fake, ctx = make("payload")
    now = utcnow()
    fake._stats = {"time_units": "days", "dns_queries": [0] * 7,
                   "top_clients": [{"10.7.11.31": 9000}]}
    fake._clients["Phone6"] = {"name": "Phone6", "ids": ["fd00::1"], "tags": [], "blocked_services": []}
    fake._querylog = [
        row(now - timedelta(seconds=2), "10.7.11.31", "youtube.com"),
        row(now - timedelta(seconds=3), "10.7.11.168", "nrdp26.logs.netflix.com",
            "FilteredBlackList", rules=[{"filter_list_id": 1}]),
    ]
    await col.poll_once()
    rep = await col.report(24)
    check("silent IPv4 and IPv6 addresses together do not crash the page",
          {"10.7.11.160", "fd00::1"} <= {d["client"] for d in rep["silent"]}, True)
    check("AdGuard's statistics span is read, not assumed", rep["stats_hours"], 168)
    check("a 24h window sends 25 hourly slots", len(rep["slots"]), 25)
    rep30 = await col.report(720)
    check("a 30-day window's slots end with today's local date",
          rep30["slots"][-1], now.astimezone(ZoneInfo("Europe/London")).date().isoformat())
    tele = [r for r in rep["rows"] if r["client"] == "10.7.11.168"][0]
    check("a tracker-only hour draws no strip cell", tele["timeline"], [])

    # names: never borrowed from the address's previous owner; unknown when unreadable
    ctx.db.querylog_flush([], [{"client": "10.7.11.160", "name": "Asta iPad", "name_source": "client",
                                "first_seen": now.isoformat(), "last_seen": now.isoformat(),
                                "lookups": 1, "hints": {}}], {})
    rep = await col.report(24)
    d160 = {d["client"]: d for d in rep["devices"]}["10.7.11.160"]
    check("an address AdGuard knows but can't name is not called by its old owner's name",
          d160["name"], None)
    ctx.db.querylog_flush([], [{"client": "10.7.11.160", "name": None, "name_source": "ARP",
                                "first_seen": now.isoformat(), "last_seen": now.isoformat(),
                                "lookups": 1, "hints": {}}], {})
    stored = {d["client"]: d for d in ctx.db.lookup_devices()}["10.7.11.160"]
    check("a stored name keeps its own source", (stored["name"], stored["name_source"]),
          ("Asta iPad", "client"))
    fresh, _, _ = make("unreadable")
    fresh.ctx.db.querylog_flush(
        [{"hour": _hour(now), "client": "10.7.11.31", "service": "youtube", "allowed": 1,
          "first_seen": now.isoformat(), "last_seen": now.isoformat(), "domains": {},
          "name": "Asta iPad"}], [], {})
    fresh.ctx.adguard.mode = "fake"                # AdGuard unreachable: no directory
    r31 = (await fresh.report(24))["rows"][0]
    check("with AdGuard's client list unread, 'managed' is unknown rather than 'no'",
          (r31["name"], r31["managed"]), ("Asta iPad", None))


def _hour(dt):
    return dt.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0).isoformat()


def test_api():
    print("-- the API: parents only -------------------------------------------")
    app = build_app()
    client = TestClient(app)                       # no `with`: the lifespan stays unrun
    r = client.get("/api/attempts")
    check("signed out, GET /api/attempts is a 401", r.status_code, 401)
    kid = TestClient(app)
    kid.post("/login", data={"username": "luke", "password": "luke-pw"}, follow_redirects=False)
    check("a kid gets a 401 too", kid.get("/api/attempts").status_code, 401)
    client.post("/login", data={"username": "cliff", "password": "cliff-pw"},
                follow_redirects=False)
    r = client.get("/api/attempts")
    check("signed in as a parent it answers", r.status_code, 200)
    body = r.json()
    check("…in fake mode, empty and saying so",
          (body["collector"]["state"], body["rows"]), ("fake", []))
    check("the window is clamped to keep_days",
          client.get("/api/attempts?hours=100000").json()["window_hours"], 720)


def main() -> int:
    print("=" * 62)
    print("Attempts: who tried which service (offline)")
    print("=" * 62)
    tests = (test_parse_time, test_outcome, test_matcher, test_fingerprints, test_index,
             test_counts_once, test_restart, test_gap, test_catch_up,
             test_ignore_and_service_name, test_fake_mode_and_prune, test_report,
             test_review_fixes, test_api)
    for fn in tests:
        try:
            asyncio.run(fn()) if inspect.iscoroutinefunction(fn) else fn()
        except Exception:
            FAIL.append(fn.__name__)
            print(f"  FAIL  {fn.__name__} raised:")
            traceback.print_exc()
    print("=" * 62)
    print(f"{len(PASS)} passed, {len(FAIL)} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
