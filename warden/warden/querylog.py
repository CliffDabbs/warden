"""QueryLogCollector — who tried to reach YouTube, Netflix & co, from AdGuard's query log.

AdGuard answers "what did 10.7.11.168 look up?" only for as long as it remembers, and
on this network that has not been long. Its log is a ~1000-row buffer in memory that is
written to disk each time it fills; when the disk under it filled (Sep 2026) every
write failed and AdGuard threw the buffer away regardless — so its own Query Log page
showed about a minute of traffic, most of it one machine asking for the same crypto
exchange 540,000 times a day. Names were no better: a persistent client for
10.7.11.0/26 put that one label on every device in the range, and everything else was
a bare address or one of four `iphone.home.arpa`s.

So Warden keeps its own tally. Every `poll_seconds` it reads the newest rows, files
each looked-up hostname under the AdGuard blocked-service it belongs to (the rules come
from AdGuard's own catalogue, so "youtube" means exactly what AdGuard's YouTube switch
means), and adds hourly counts per (address, service) to `service_hits`. Every address
it sees at all goes into `lookup_devices` with the telltale lookups that say what kind
of thing it is. Names are resolved from AdGuard's client list at read time, so a device
named tomorrow is named in last week's rows too.

Things that look like shortcuts and are not:
  * `time` is neither unique nor ordered (AdGuard stamps a row before taking its lock),
    so rows are de-duplicated by a key over the whole row, within an overlap window
    behind the newest row seen — never by "newer than the last timestamp".
  * `older_than` only works with a timestamp AdGuard itself returned, echoed verbatim;
    anything else gets an empty page. It is used only to catch up after a gap.
  * A lost stretch is recorded as a gap and shown, so "nobody tried YouTube" is never
    said about an hour nobody could see.
  * Counts are DNS lookups, not views: one app opening is several lookups, a cached
    answer is still a lookup, and a TV's home screen pre-fetches things nobody chose.

Read-only against AdGuard, and deliberately quiet: no audit lines, no signals, no
after_change — a 15-second poller must not fill the feed or wake the rules.
"""
from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import json
import logging
import re
from collections import Counter
from fnmatch import fnmatchcase as fnmatch
from datetime import datetime, timedelta, timezone
from typing import Any, Optional
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

from .models import utcnow

log = logging.getLogger("warden.querylog")

FLUSH_SECONDS = 60            # counts reach the DB at most this stale (and on shutdown)
CATALOG_MAX_AGE = 6 * 3600    # AdGuard's service rules change with its version, rarely
DIRECTORY_MAX_AGE = 300       # names: DHCP/rDNS move slowly
AGH_CONFIG_MAX_AGE = 600
STATS_MAX_AGE = 60
PRUNE_SECONDS = 3600
FIRST_LIMIT = 1000            # AdGuard's default buffer; the first read takes all of it
MIN_LIMIT, MAX_LIMIT = 200, 1000
# A re-read after the last-seen row fell off the page asks for MORE than the memory
# buffer holds, so the page ends in the saved file — and so its `oldest` is a timestamp
# the file seek can land on. A memory row's time sent as older_than finds nothing there.
BEYOND_MEMORY = 1500
CATCHUP_PAGES = 20            # after a restart, page back at most this many x 1000 rows
FIRST_RUN_LOOKBACK = timedelta(hours=1)   # a first read never counts stale file rows
STALE_JUMP = timedelta(hours=6)           # rows this far apart = AdGuard's saved log is old
GAPS_SHOWN = 10               # the most recent gaps, listed; totals come from _missed
MISSED_KEEP = timedelta(hours=48)         # the per-hour missed-seconds tally behind "last 24h"
CLOCK_SLACK = timedelta(seconds=60)       # AdGuard's clock may run this far ahead of ours

# Rows AdGuard blocked for being on an ad/tracker list. `nrdp26.logs.netflix.com` blocked
# by the AdGuard DNS filter is Netflix's telemetry going nowhere, not Netflix being
# blocked, so these are counted apart ("tracker") and never shown as a block.
_BLOCKING = {"FilteredBlockedService", "FilteredParental", "FilteredSafeBrowsing"}

# When one hostname is claimed by two watched services with equally specific rules,
# the narrower product wins (AdGuard itself just takes whichever the client lists first).
SERVICE_PRIORITY = {
    "amazon_streaming": 2, "netflix": 2, "spotify_video": 2, "wechat": 2,
    "leagueoflegends": 2, "battle_net": 2, "origin": 2, "ok": 2,
}

# Hosts AdGuard's service rules cover that say nothing about anyone using the service.
# Checked against a night of this network's own traffic: without this list every iPhone
# updating its apps "tried Apple TV", every Windows PC "tried Skype, Teams and Xbox Live",
# and any browser that visited a shop "tried TikTok". fnmatch patterns; they only stop a
# lookup being ATTRIBUTED — it still counts toward the device — and never override
# AdGuard's own verdict when it blocked a lookup as a service. `querylog.ignore_hosts`
# adds to it.
BACKGROUND_HOSTS: tuple[str, ...] = (
    # the App Store and purchases live under itunes.apple.com, inside Apple Streaming's rules
    "bag.itunes.apple.com", "init.itunes.apple.com", "fpinit.itunes.apple.com",
    "iosapps.itunes.apple.com", "iosapps.itunes.g.aaplimg.com", "p*-buy.itunes.apple.com",
    "entitlements.itunes.apple.com", "su.itunes.apple.com",
    # Edge, Office and Windows fetch their settings from these, Skype and Teams or not
    "config.edge.skype.com", "edge-skype-com.s-0001.s-msedge.net", "config.teams.microsoft.com",
    # Windows' Game Bar signs in to Xbox Live on every PC; play is *.gssv-play-prod.xboxlive.com
    "*.auth.xboxlive.com", "title.mgt.xboxlive.com",
    # advertising pixels websites embed: visiting a shop is not using TikTok
    "analytics.tiktok.com", "analytics-*.tiktok.com", "tr.snapchat.com", "tr[0-9].snapchat.com",
    "ct.pinterest.com", "connect.facebook.net", "alb.reddit.com", "px.ads.linkedin.com",
)

# What an address looks like, from the lookups only that kind of thing makes. The
# weight is how much one lookup is worth: a Samsung TV's phone-home is unmistakable,
# while xboxlive.com is also every Windows PC with the Xbox app, and push.apple.com is
# every Apple thing ever made — so those need far more lookups to win.
LOOKS_LIKE: tuple[tuple[str, int, tuple[str, ...]], ...] = (
    ("Samsung TV", 10, ("samsungcloudsolution.", "samsungotn.net", "samsungacr.com",
                        "samsungqbe.com", "samsungrm.net", "samsungcloud.tv")),
    ("Android TV / Google TV", 10, ("androidtvchannels-pa.", "androidtvwatsonfe-pa.",
                                    "androidtv", "googletv", "tvlauncher")),
    ("Chromecast", 10, ("chromecast",)),
    ("LG TV", 10, ("lgtvsdp.com", "lgtvcommon.com", "lgsmartad.com", "lgappstv.com")),
    ("Roku", 10, ("roku.com",)),
    ("Fire TV / Fire tablet", 10, ("firetvcaptiveportal.com", "fireoscaptiveportal.com",
                                   "tabletcaptiveportal.com", "amazonsilk.com",
                                   "fire-card.devices.")),
    # Netflix's embedded-device platform (nrdpNN.*.netflix.com): TVs, sticks, consoles —
    # never a phone or a browser. The Shield and the Google TV both announce themselves so.
    ("TV or streaming box", 5, ("nrdp",)),
    ("Amazon Echo", 10, ("amazonalexa.com", "avs-alexa")),
    # a PC with Meta's Quest Link app phones oculus.com too, so weighted like a console
    ("Meta Quest", 3, ("oculus.com", "oculuscdn.com")),
    ("Sonos", 10, ("sonos.com",)),
    ("Home Assistant", 10, ("home-assistant.io", "nabucasa.com")),
    ("Smart plug (Tuya)", 10, ("tuyaeu.com", "tuyaus.com", "tuya.com")),
    ("Printer", 10, ("epsonconnect.com", "hpeprint.com", "hpsmart.com")),
    ("Xbox", 3, ("xboxlive.com",)),
    ("PlayStation", 3, ("playstation.net",)),
    ("Nintendo Switch", 3, ("nintendo.net", "nintendowifi.net")),
    ("Apple device", 1, ("mesu.apple.com", "push.apple.com", "icloud.com")),
    ("Windows PC", 1, ("msftconnecttest.com", "windowsupdate.com",
                       "settings-win.data.microsoft.com")),
    ("Android device", 1, ("connectivitycheck.gstatic.com", "android.clients.google.com",
                           "android.googleapis.com")),
)

# Looking up a public DNS-over-HTTPS/TLS resolver by name is the first step of NOT using
# AdGuard: whatever asked is about to send its lookups somewhere AdGuard never sees (the
# Fire tablet on this network asks for dns.google). Counted apart from LOOKS_LIKE — it
# says what a device is doing, not what it is.
ENCRYPTED_DNS = "Encrypted DNS"
_ENCRYPTED_DNS_HOSTS = ("dns.google", "cloudflare-dns.com", "one.one.one.one",
                        "dns.quad9.net", "dns.adguard.com", "dns.adguard-dns.com",
                        "dns.nextdns.io", "doh.opendns.com", "dns.opendns.com",
                        "doh.cleanbrowsing.org", "dns.mullvad.net")
_LOOKS_WEIGHT = {label: w for label, w, _ in LOOKS_LIKE}
LOOKS_MIN_LOOKUPS = 3         # one stray lookup is a web page, not a device type


def looks_like(hints: dict[str, int]) -> Optional[str]:
    """The most convincing label for an address, or None if nothing is convincing."""
    best, best_score = None, 0
    for label, n in (hints or {}).items():
        if n < LOOKS_MIN_LOOKUPS or label == ENCRYPTED_DNS:
            continue
        score = n * _LOOKS_WEIGHT.get(label, 1)
        if score > best_score:
            best, best_score = label, score
    return best


# ── pure helpers (unit-tested directly) ──────────────────────────────────────
_FRACTION = re.compile(r"(\.\d{6})\d+")


def parse_time(raw: str) -> Optional[datetime]:
    """AdGuard's RFC3339Nano `time` (local offset, up to 9 decimals) as aware UTC."""
    if not raw:
        return None
    s = _FRACTION.sub(r"\1", raw.strip())
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def row_key(row: dict) -> str:
    """Identity of one logged query — the same whether served from memory or the file."""
    q = row.get("question") or {}
    raw = "|".join(str(x) for x in (
        row.get("time", ""), row.get("client", ""), row.get("client_id", ""),
        q.get("name", ""), q.get("type", ""), q.get("class", ""), row.get("elapsedMs", "")))
    return hashlib.blake2b(raw.encode("utf-8"), digest_size=8).hexdigest()


def outcome(row: dict) -> str:
    """allowed | blocked | tracker | restricted — what happened to this lookup."""
    reason = row.get("reason") or ""
    if reason in _BLOCKING:
        return "blocked"
    if reason == "FilteredBlackList":
        # filter_list_id 0 is the custom rules list — the household's own (and
        # Warden's) rules. Any other id is a subscribed ad/tracker list.
        if any((r or {}).get("filter_list_id") == 0 for r in row.get("rules") or []):
            return "blocked"
        return "tracker"
    if reason == "FilteredSafeSearch":
        return "restricted"
    if reason.startswith("Rewrite"):
        if row.get("status") in ("NXDOMAIN", "REFUSED"):
            return "blocked"
        if any(str((a or {}).get("value")) in ("0.0.0.0", "::") for a in row.get("answer") or []):
            return "blocked"
    return "allowed"


def hint_for(host: str) -> Optional[str]:
    if any(host == d or host.endswith("." + d) for d in _ENCRYPTED_DNS_HOSTS):
        return ENCRYPTED_DNS
    for label, _w, needles in LOOKS_LIKE:
        if any(n in host for n in needles):
            return label
    return None


def canonical_ip(value: str) -> Optional[str]:
    try:
        return str(ipaddress.ip_address(value))
    except ValueError:
        return None


class ServiceMatcher:
    """Hostname → AdGuard blocked-service id, the way AdGuard matches the same rules.

    A port of urlfilter's pattern rules as they apply to a bare hostname:
      ||d^  d or any subdomain        |d^   exactly d        *  any run of characters
      ^     end of name (for a host)  ||d   d as a prefix at a label boundary (so
      `||espn.in` also takes espn.info — faithfully, since AdGuard does the same)
      /re/  a regex against the host  $denyallow=a|b  not for a, b or their subdomains
      $dnstype=A  (a positive list) never matches a plain name check; ~CNAME is ignored.
    The two plain forms, which are ~98% of the catalogue, are dictionary lookups; the
    rest are compiled once. Ties go to the more specific rule, then SERVICE_PRIORITY.
    """

    _PLAIN_SUFFIX = re.compile(r"^\|\|([a-z0-9.-]+)\^$")
    _PLAIN_EXACT = re.compile(r"^\|([a-z0-9.-]+)\^$")
    _PLAIN_PREFIX = re.compile(r"^\|\|([a-z0-9.-]+)$")
    _MEMO_MAX = 50_000

    def __init__(self, catalog: list[dict], watched) -> None:
        self.names: dict[str, str] = {}
        self.groups: dict[str, str] = {}
        self._exact: dict[str, list[str]] = {}
        self._suffix: dict[str, list[str]] = {}
        self._patterns: list[tuple[re.Pattern, bool, str, tuple[int, int], tuple[str, ...]]] = []
        self._memo: dict[str, Optional[str]] = {}
        for svc in catalog:
            sid = svc.get("id")
            if not sid:
                continue
            self.names[sid] = svc.get("name") or sid
            self.groups[sid] = svc.get("group_id") or ""
            if not watched(sid, self.groups[sid]):
                continue
            for rule in svc.get("rules") or []:
                self._add(sid, rule)

    def _add(self, sid: str, rule: str) -> None:
        rule = rule.strip()
        if not rule or rule.startswith("@@") or any(c.isspace() for c in rule):
            return                       # allow rules; `||slack-files.com ^` never matches
        if len(rule) > 2 and rule.startswith("/") and rule.endswith("/"):
            try:
                rx = re.compile(rule[1:-1], re.IGNORECASE)
            except re.error:
                return
            self._patterns.append((rx, False, sid, (1, len(rule)), ()))
            return
        pattern, opts = self._split_options(rule)
        denyallow: tuple[str, ...] = ()
        for opt in filter(None, opts.split(",")) if opts else ():
            name, _, value = opt.partition("=")
            if name == "dnstype":
                if any(not v.startswith("~") for v in value.split("|") if v):
                    return               # a positive type list never matches a name check
            elif name == "denyallow":
                denyallow = tuple(v.lower() for v in value.split("|") if v)
        if not opts:
            m = self._PLAIN_SUFFIX.match(pattern)
            if m:
                self._suffix.setdefault(m.group(1), []).append(sid)
                return
            m = self._PLAIN_EXACT.match(pattern)
            if m:
                self._exact.setdefault(m.group(1), []).append(sid)
                return
            m = self._PLAIN_PREFIX.match(pattern)
            if m:
                # `||valorant.scd.riotcdn.net` (no ^) is as specific as the ^ form for
                # the name itself and its subdomains, so it ranks as a suffix there —
                # else riot_games' broader `||riotcdn.net^` would take Valorant's own
                # CDN. The pattern added below keeps AdGuard's label-prefix reach.
                self._suffix.setdefault(m.group(1), []).append(sid)
        rx, url = self._to_regex(pattern)
        literal = len(re.sub(r"[|^*]", "", pattern))
        tier = 0 if opts else 1          # a rule with options is a catch-all ($dnstype=~CNAME)
        self._patterns.append((rx, url, sid, (tier, literal), denyallow))

    @staticmethod
    def _split_options(rule: str) -> tuple[str, str]:
        """Pattern and options, split at the last unescaped `$`."""
        for i in range(len(rule) - 1, -1, -1):
            if rule[i] == "$" and (i == 0 or rule[i - 1] != "\\"):
                return rule[:i], rule[i + 1:]
        return rule, ""

    @staticmethod
    def _to_regex(pattern: str) -> tuple[re.Pattern, bool]:
        domain_anchor = pattern.startswith("||")
        start_anchor = not domain_anchor and pattern.startswith("|")
        body = pattern[2:] if domain_anchor else pattern[1:] if start_anchor else pattern
        end_anchor = body.endswith("|")
        if end_anchor:
            body = body[:-1]
        out = []
        for ch in body:
            if ch == "*":
                out.append(".*")
            elif ch == "^":
                out.append(r"([^ a-zA-Z0-9.%_-]|$)")
            elif ch in ".+?${}()[]/\\|":
                out.append("\\" + ch)
            else:
                out.append(ch)
        prefix = r"^(http|https|ws|wss)://([a-z0-9_.-]+\.)?" if domain_anchor else (
            "^" if start_anchor else "")
        return re.compile(prefix + "".join(out) + ("$" if end_anchor else ""),
                          re.IGNORECASE), domain_anchor

    def match(self, host: str) -> Optional[str]:
        host = (host or "").strip().lower().rstrip(".")
        if not host:
            return None
        if host in self._memo:
            return self._memo[host]
        found: list[tuple[tuple[int, int], int, str]] = []
        for sid in self._exact.get(host, ()):
            found.append(((3, len(host)), SERVICE_PRIORITY.get(sid, 0), sid))
        labels = host.split(".")
        for i in range(len(labels)):             # longest suffix first
            sids = self._suffix.get(".".join(labels[i:]))
            if sids:
                n = len(".".join(labels[i:]))
                found.extend(((2, n), SERVICE_PRIORITY.get(s, 0), s) for s in sids)
                break
        is_ip = canonical_ip(host) is not None
        for rx, url, sid, rank, deny in self._patterns:
            if deny and (is_ip or any(host == d or host.endswith("." + d) for d in deny)):
                continue
            if rx.search("http://" + host if url else host):
                found.append((rank, SERVICE_PRIORITY.get(sid, 0), sid))
        best = max(found, key=lambda f: (f[0], f[1], f[2]))[2] if found else None
        if len(self._memo) >= self._MEMO_MAX:
            self._memo.clear()
        self._memo[host] = best
        return best


def build_index(directory: dict) -> dict[str, dict]:
    """Address → how to name it: a persistent client with THAT exact address first,
    then the name AdGuard found for itself (rDNS, ARP, DHCP, hosts), then nothing.

    CIDR, MAC and ClientID ids never name a device here. AdGuard's own answer
    (`client_info.name`, clients/find) would name everything in 10.7.11.0/26 after the
    catch-all — which is precisely the answer this page exists to improve on.
    """
    groups = directory.get("groups") or {}
    idx: dict[str, dict] = {}
    for a in directory.get("auto_clients") or []:
        ip = canonical_ip(a.get("ip") or "")
        if ip:
            # An ARP entry often has no name at all — kept anyway: it is still proof
            # something is on the network, which is what the silent list is made of.
            idx[ip] = {"name": (a.get("name") or "").strip() or None,
                       "source": a.get("source") or "auto",
                       "adguard_client": None, "group": None}
    for c in directory.get("clients") or []:
        for cid in c.get("ids") or []:
            ip = canonical_ip(cid)
            if ip:
                idx[ip] = {"name": c.get("name"), "source": "client",
                           "adguard_client": c.get("name"), "group": groups.get(c.get("name"))}
    return idx


def _floor_hour(dt: datetime) -> datetime:
    return dt.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0)


class _QuietPolls(logging.Filter):
    """Keep the poller's own requests out of the log: httpx logs every request at INFO,
    and 5,760 identical lines a day would bury everything else (and the docker log cap)."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
        except Exception:
            return True
        return "/control/querylog" not in msg and "/control/stats" not in msg


class QueryLogCollector:
    def __init__(self, ctx) -> None:
        # Built at import (main.build_app) and again by every test: no tasks, no I/O here.
        self.ctx = ctx
        self.cfg = ctx.config.querylog
        self._task: Optional[asyncio.Task] = None
        self._overlap = timedelta(seconds=max(120, 3 * self.cfg.poll_seconds))
        self._managed_ids = {s.id for s in ctx.config.services}
        self._background = BACKGROUND_HOSTS + tuple(self.cfg.ignore_hosts)
        self._matcher: Optional[ServiceMatcher] = None
        self._matcher_at: Optional[datetime] = None
        self._directory: Optional[dict] = None
        self._index: dict[str, dict] = {}
        self._directory_at: Optional[datetime] = None
        self._agh_config: Optional[dict] = None
        self._agh_config_at: Optional[datetime] = None
        self._stats: Optional[dict] = None
        self._stats_at: Optional[datetime] = None
        # cursor — loaded from kv on first use, written with every flush
        self._loaded = False
        self._max_seen: Optional[datetime] = None
        self._newest_key: Optional[str] = None
        self._seen: dict[str, datetime] = {}
        self._strict_before: Optional[datetime] = None
        self._since: Optional[str] = None
        self._gaps: list[dict] = []           # the last few, to list
        # Seconds never seen, per UTC hour — what "missed N min in the last 24h" adds up.
        # A tally rather than the gap list: while AdGuard's writes fail it drops a buffer
        # every couple of minutes, ~600 gaps a day, and any capped list forgets most of them.
        self._missed: dict[str, float] = {}
        # counts not yet flushed
        self._hits: dict[tuple[str, str, str], dict] = {}
        self._devices: dict[str, dict] = {}
        self._limit = FIRST_LIMIT
        self._last_flush: Optional[datetime] = None
        self._last_prune: Optional[datetime] = None
        self._stale_tail: Optional[str] = None
        self._stale_probe_at: Optional[datetime] = None
        # status for the page
        self.last_poll_at: Optional[str] = None
        self.last_ok_at: Optional[str] = None
        self.last_error: str = ""
        self.failures = 0
        self.polls = 0
        self.rows_counted = 0

    def address_book(self) -> dict[str, dict]:
        """Every address seen, stored tallies with the unflushed ones merged in:
        {ip: {client, lookups, hints, first_seen, last_seen, name, name_source}}.
        Also what devicewatch.py reads to tell whether a device is still where
        AdGuard thinks it is."""
        stored_devices = {d["client"]: d for d in self.ctx.db.lookup_devices()}
        for c, d in self._devices.items():         # merge the unflushed tallies in
            s = stored_devices.setdefault(c, {"client": c, "lookups": 0, "hints": {},
                                              "first_seen": d["first_seen"],
                                              "last_seen": d["last_seen"],
                                              "name": None, "name_source": None})
            s["lookups"] = (s.get("lookups") or 0) + d["lookups"]
            hints = dict(s.get("hints") or {})
            for label, n in d["hints"].items():
                hints[label] = hints.get(label, 0) + n
            s["hints"] = hints
            s["last_seen"] = max(filter(None, (s.get("last_seen"), d["last_seen"])))
        return stored_devices

    # ── lifecycle (same shape as the device unblock keeper) ──────────────────
    async def start(self) -> None:
        if not self.cfg.enabled:
            log.info("query-log collector disabled (querylog.enabled: false)")
            return
        if self._task is None:
            httpx_log = logging.getLogger("httpx")
            if not any(isinstance(f, _QuietPolls) for f in httpx_log.filters):
                httpx_log.addFilter(_QuietPolls())
            self._task = asyncio.create_task(self._loop())
            log.info("query-log collector started (every %ds)", self.cfg.poll_seconds)

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        try:
            self.flush()
        except Exception as e:            # a failed last write must not stop shutdown
            log.warning("query-log final flush failed: %s", e)

    async def _loop(self) -> None:
        while True:
            try:
                await self.poll_once()
            except asyncio.CancelledError:
                raise
            except Exception as e:        # a bad poll must not kill the loop
                self._note_failure(e)
            await asyncio.sleep(self.cfg.poll_seconds)

    def _note_failure(self, e: Exception) -> None:
        # Log on the transition only: a dead AdGuard would otherwise write a warning
        # every 15 seconds for as long as it stays dead.
        if self.failures == 0:
            log.warning("query-log poll failing: %s", e)
        self.failures += 1
        self.last_error = str(e) or e.__class__.__name__

    # ── one poll ─────────────────────────────────────────────────────────────
    async def poll_once(self) -> int:
        """Read the newest rows, count what is new. Returns how many rows were new."""
        if not self.cfg.enabled or self.ctx.adguard.mode != "live":
            return 0
        now = utcnow()
        self.last_poll_at = now.isoformat()
        self.polls += 1
        self._load_cursor()
        await self._refresh(now)
        if self._matcher is None:
            # Without the catalogue an allowed YouTube lookup can't be recognised, and a
            # row consumed now is never read again — so read nothing until it loads. The
            # rows wait in AdGuard's buffer; an outage longer than that becomes a gap.
            raise RuntimeError("AdGuard's service catalogue could not be read")
        rows, gap = await self._fetch()
        new = self._ingest(rows, now, gap)
        await self._probe_saved_log(now)
        if self._last_flush is None or (now - self._last_flush).total_seconds() >= FLUSH_SECONDS:
            self.flush(now)
        if self._last_prune is None or (now - self._last_prune).total_seconds() >= PRUNE_SECONDS:
            self.ctx.db.prune_querylog((now - timedelta(days=self.cfg.keep_days)).isoformat())
            self._last_prune = now
        if self.failures:
            log.info("query-log poll recovered after %d failure(s)", self.failures)
        self.failures, self.last_error = 0, ""
        self.last_ok_at = now.isoformat()
        return new

    async def _refresh(self, now: datetime) -> None:
        """Catalogue, names and AdGuard's log settings, each on its own slow clock.
        A failure keeps the last good copy — a poll can still count without them."""
        def stale(at: Optional[datetime], age: int) -> bool:
            return at is None or (now - at).total_seconds() >= age
        if stale(self._matcher_at, CATALOG_MAX_AGE):
            try:
                catalog = await self.ctx.adguard.blocked_services_catalog()
                self._matcher = ServiceMatcher(catalog, self._watched)
                self._matcher_at = now
            except Exception as e:
                log.debug("catalogue refresh failed: %s", e)
        if stale(self._directory_at, DIRECTORY_MAX_AGE):
            await self._refresh_directory(now)
        if stale(self._agh_config_at, AGH_CONFIG_MAX_AGE):
            try:
                self._agh_config = await self.ctx.adguard.query_log_config()
                self._agh_config_at = now
            except Exception as e:
                log.debug("querylog config read failed: %s", e)

    async def _refresh_directory(self, now: datetime) -> None:
        try:
            self._directory = await self.ctx.adguard.directory()
            self._index = build_index(self._directory)
            self._directory_at = now
        except Exception as e:
            log.debug("client directory refresh failed: %s", e)

    def _watched(self, sid: str, group: str) -> bool:
        if sid in self.cfg.ignore_services:
            return False
        return (sid in self._managed_ids or sid in self.cfg.watch_services
                or group in self.cfg.watch_groups)

    async def _fetch(self) -> tuple[list[dict], bool]:
        """The newest rows, paging back only if our last-seen row fell off the page.

        Returns (rows, gap). `gap` means rows we have never seen are gone: the previous
        newest row is no longer anywhere AdGuard will show us, so the stretch between
        it and the oldest row we do have was never seen by anyone.
        """
        limit = self._limit
        resp = await self.ctx.adguard.query_log(limit)
        rows = list(resp.get("data") or [])
        if self._newest_key is None or any(row_key(r) == self._newest_key for r in rows):
            return rows, False
        if len(rows) >= limit and limit < BEYOND_MEMORY:
            # A full page without our last row: a burst, or a restart. Re-read past the
            # end of the memory buffer first, so the page ends in the saved file and its
            # `oldest` is a timestamp AdGuard's file seek can actually land on.
            limit = BEYOND_MEMORY
            resp = await self.ctx.adguard.query_log(limit)
            rows = list(resp.get("data") or [])
            if any(row_key(r) == self._newest_key for r in rows):
                return rows, False
        page, pages = rows, 1
        while (len(page) >= limit and resp.get("oldest") and pages < CATCHUP_PAGES
               and self._max_seen is not None
               and (parse_time(page[-1].get("time", "")) or self._max_seen) > self._max_seen):
            limit = FIRST_LIMIT
            resp = await self.ctx.adguard.query_log(limit, resp["oldest"])
            page = list(resp.get("data") or [])
            rows.extend(page)
            pages += 1
            if any(row_key(r) == self._newest_key for r in page):
                return rows, False
        return rows, True

    async def _probe_saved_log(self, now: datetime) -> None:
        """Every ten minutes, read past the memory buffer to see whether AdGuard's saved
        log is current. On its own clock because a poll's page is sized to the new rows
        and usually never reaches the file — judged from that, the warning would come and
        go with the buffer's fill level."""
        if self._stale_probe_at is not None and (
                now - self._stale_probe_at).total_seconds() < AGH_CONFIG_MAX_AGE:
            return
        try:
            resp = await self.ctx.adguard.query_log(BEYOND_MEMORY)
        except Exception as e:
            log.debug("saved-log probe failed: %s", e)
            return
        self._stale_tail = self._find_stale_tail(list(resp.get("data") or []))
        self._stale_probe_at = now

    @staticmethod
    def _find_stale_tail(rows: list[dict]) -> Optional[str]:
        """If the page runs from now into rows hours older, AdGuard's saved log is old —
        it is not writing to disk — and this is the newest thing it did save."""
        prev = None
        for r in rows:
            t = parse_time(r.get("time", ""))
            if t is None:
                continue
            if prev is not None and prev - t > STALE_JUMP:
                return t.isoformat()
            prev = t
        return None

    def _ingest(self, rows: list[dict], now: datetime, gap: bool) -> int:
        # A high-water mark in the future (AdGuard's clock stepped back, or a bad saved
        # cursor) would skip every real row until the clock caught up, silently.
        ceiling = now + CLOCK_SLACK
        if self._max_seen is not None and self._max_seen > ceiling:
            self._max_seen = ceiling
        if self._strict_before is not None and self._strict_before > ceiling:
            self._strict_before = ceiling
        horizon = (self._max_seen - self._overlap) if self._max_seen else now - FIRST_RUN_LOOKBACK
        ignore = {canonical_ip(c) or c for c in self.cfg.ignore_clients}
        fresh: list[tuple[datetime, str, dict]] = []
        newest: Optional[tuple[datetime, str]] = None
        for r in rows:
            t = parse_time(r.get("time", ""))
            if t is None:
                continue
            k = row_key(r)
            if t < horizon:
                continue            # counted already, or a stale file tail — never the mark
            if newest is None or t > newest[0]:
                newest = (t, k)
            if k in self._seen:
                continue
            # Just restarted: the keys seen before the restart are not kept, so the
            # saved high-water mark stands in for them until the overlap has passed.
            if self._strict_before is not None and t <= self._strict_before:
                continue
            self._seen[k] = t
            fresh.append((t, k, r))
        # A gap is only known once something newer turns up: an empty page after the
        # last row vanished is as likely a quiet minute as a lost one.
        if gap and self._max_seen is not None and fresh:
            until = min(t for t, _, _ in fresh)
            if until > self._max_seen:
                self._record_gap(self._max_seen, until, now)
        for t, _k, r in fresh:
            client = canonical_ip(r.get("client") or "") or (r.get("client") or "")
            if not client or client in ignore:
                continue
            self._count(client, t, r)
        if fresh:
            self.rows_counted += len(fresh)
            if self._since is None:
                self._since = min(t for t, _, _ in fresh).isoformat()
        if newest is not None and (self._max_seen is None or newest[0] >= self._max_seen):
            self._max_seen, self._newest_key = min(newest[0], ceiling), newest[1]
        if self._max_seen is not None:
            edge = self._max_seen - self._overlap
            self._seen = {k: t for k, t in self._seen.items() if t >= edge}
            if self._strict_before is not None and edge > self._strict_before:
                self._strict_before = None
        # next read: room for three polls' worth of new rows, inside AdGuard's buffer
        self._limit = max(MIN_LIMIT, min(MAX_LIMIT, 3 * len(fresh)))
        return len(fresh)

    def _record_gap(self, start: datetime, end: datetime, now: datetime) -> None:
        self._gaps = (self._gaps + [{"from": start.isoformat(), "to": end.isoformat(),
                                     "reason": "rows left AdGuard's log before Warden read them"}]
                      )[-GAPS_SHOWN:]
        t = max(start, now - MISSED_KEEP)
        while t < end:                              # spread over the hours it covers
            hour = _floor_hour(t)
            upto = min(end, hour + timedelta(hours=1))
            key = hour.isoformat()
            self._missed[key] = self._missed.get(key, 0.0) + (upto - t).total_seconds()
            t = upto
        edge = _floor_hour(now - MISSED_KEEP).isoformat()
        self._missed = {k: v for k, v in self._missed.items() if k >= edge}

    def _missed_seconds(self, now: datetime, hours: int = 24) -> int:
        """Seconds unseen in the last `hours`; the hour straddling the edge counts pro rata."""
        start = now - timedelta(hours=hours)
        total = 0.0
        for key, secs in self._missed.items():
            hour = parse_time(key)
            if hour is None or hour + timedelta(hours=1) <= start:
                continue
            inside = min(1.0, (hour + timedelta(hours=1) - start).total_seconds() / 3600)
            total += secs * inside
        return int(total)

    def _count(self, client: str, t: datetime, r: dict) -> None:
        host = ((r.get("question") or {}).get("name") or "").strip().lower().rstrip(".")
        iso = t.isoformat()
        dev = self._devices.setdefault(client, {"client": client, "lookups": 0, "hints": Counter(),
                                                "first_seen": iso, "last_seen": iso})
        dev["lookups"] += 1
        dev["first_seen"] = min(dev["first_seen"], iso)
        dev["last_seen"] = max(dev["last_seen"], iso)
        hint = hint_for(host)
        if hint:
            dev["hints"][hint] += 1
        sid = None
        if (r.get("reason") == "FilteredBlockedService" and r.get("service_name")
                and r["service_name"] not in self.cfg.ignore_services):
            sid = r["service_name"]          # AdGuard's own verdict — it blocked it as this
        elif self._matcher is not None and not any(fnmatch(host, p) for p in self._background):
            sid = self._matcher.match(host)
        if not sid:
            return
        key = (_floor_hour(t).isoformat(), client, sid)
        h = self._hits.setdefault(key, {"hour": key[0], "client": client, "service": sid,
                                        "allowed": 0, "blocked": 0, "tracker": 0,
                                        "restricted": 0, "first_seen": iso, "last_seen": iso,
                                        "domains": Counter()})
        h[outcome(r)] += 1
        h["first_seen"] = min(h["first_seen"], iso)
        h["last_seen"] = max(h["last_seen"], iso)
        h["domains"][host] += 1

    # ── cursor + flush ───────────────────────────────────────────────────────
    def _load_cursor(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        raw = self.ctx.db.get_kv("querylog:cursor")
        if not raw:
            return
        try:
            cur = json.loads(raw)
            self._max_seen = parse_time(cur.get("max_seen") or "")
            self._newest_key = cur.get("newest_key")
            # Only the high-water mark is saved, not the seen-row keys (a minute's worth
            # at 7 q/s is ~30 KB rewritten every flush). Everything at or before it was
            # counted; the cost is the odd row stamped a millisecond early and read late.
            self._strict_before = self._max_seen
            self._since = cur.get("since")
            self._gaps = list(cur.get("gaps") or [])[-GAPS_SHOWN:]
            self._missed = {k: float(v) for k, v in (cur.get("missed") or {}).items()}
        except Exception as e:            # a bad cursor costs one overlap, not the loop
            log.warning("query-log cursor unreadable, starting afresh: %s", e)

    def flush(self, now: Optional[datetime] = None) -> int:
        """Write pending counts and the cursor that covers them, in one transaction."""
        if not self._loaded:
            return 0
        now = now or utcnow()
        hits = []
        for h in self._hits.values():
            who = self._index.get(h["client"]) or {}
            hits.append({**h, "domains": dict(h["domains"]), "name": who.get("name")})
        devices = []
        for d in self._devices.values():
            who = self._index.get(d["client"]) or {}
            devices.append({**d, "hints": dict(d["hints"]), "name": who.get("name"),
                            "name_source": who.get("source")})
        cursor = {
            "max_seen": self._max_seen.isoformat() if self._max_seen else None,
            "newest_key": self._newest_key,
            "since": self._since,
            "gaps": self._gaps,
            "missed": self._missed,
        }
        n = self.ctx.db.querylog_flush(hits, devices, {"querylog:cursor": json.dumps(cursor)})
        self._hits.clear()
        self._devices.clear()
        self._last_flush = now
        return n

    # ── status + report (the API) ────────────────────────────────────────────
    def status(self) -> dict[str, Any]:
        now = utcnow()
        day_ago = (now - timedelta(hours=24)).isoformat()
        gaps = [g for g in self._gaps if (g.get("to") or "") >= day_ago]
        gap_secs = self._missed_seconds(now)
        mode = getattr(self.ctx.adguard, "mode", "fake")
        if not self.cfg.enabled:
            state = "disabled"
        elif mode != "live":
            state = "fake"
        elif self.failures:
            state = "failing"
        elif self.last_ok_at:
            state = "collecting"
        else:
            state = "starting"
        agh = self._agh_config or {}
        return {
            "state": state, "mode": mode, "enabled": self.cfg.enabled,
            "poll_seconds": self.cfg.poll_seconds, "keep_days": self.cfg.keep_days,
            "since": self._since,
            "last_poll_at": self.last_poll_at, "last_ok_at": self.last_ok_at,
            "last_error": self.last_error, "failures": self.failures,
            "rows_counted": self.rows_counted,
            "gaps": gaps, "gap_seconds_24h": gap_secs,
            "watching": {"groups": list(self.cfg.watch_groups),
                         "extra": sorted(set(self.cfg.watch_services) | self._managed_ids),
                         "ignored": list(self.cfg.ignore_services)},
            "adguard_log": {
                "read": self._agh_config is not None,
                "enabled": agh.get("enabled"),
                "interval_days": round((agh.get("interval") or 0) / 86_400_000, 1) or None,
                "anonymised": agh.get("anonymize_client_ip"),
                "ignored": list(agh.get("ignored") or []),
                "ignored_enabled": agh.get("ignored_enabled"),
                "saved_log_newest": self._stale_tail,
            },
        }

    async def _stats_window(self, now: datetime) -> tuple[Optional[dict[str, int]], Optional[int]]:
        """Lookups per address from AdGuard's statistics, and the hours they cover.

        The span is AdGuard's own setting (24h by default, 7/30/90 days if someone
        changed it), read from the answer rather than assumed — otherwise a week's total
        would be labelled "today" and a device quiet for a day but busy on Tuesday would
        never make the silent list."""
        if self.ctx.adguard.mode != "live":
            return None, None
        if self._stats_at is None or (now - self._stats_at).total_seconds() >= STATS_MAX_AGE:
            try:
                self._stats = await self.ctx.adguard.stats()
                self._stats_at = now
            except Exception as e:
                log.debug("stats read failed: %s", e)
        if self._stats is None:
            return None, None
        out: dict[str, int] = {}
        for entry in self._stats.get("top_clients") or []:
            for ip, n in (entry or {}).items():
                key = canonical_ip(ip) or ip
                out[key] = out.get(key, 0) + int(n or 0)
        units = len(self._stats.get("dns_queries") or [])
        span = units * 24 if self._stats.get("time_units") == "days" else units
        return out, (span or 24)

    def _adguard_host(self) -> Optional[str]:
        try:
            return canonical_ip(urlparse(self.ctx.settings.adguard_url).hostname or "")
        except Exception:
            return None

    async def report(self, hours: int = 24) -> dict[str, Any]:
        """The Attempts page: every address × service in the window, and every address.

        Reads the DB plus whatever has not been flushed yet, so the page is never a
        minute behind the poller. Names are resolved now, not when the row was written.
        """
        now = utcnow()
        since = _floor_hour(now - timedelta(hours=hours))
        if self.ctx.adguard.mode == "live" and (
                self._directory_at is None
                or (now - self._directory_at).total_seconds() >= DIRECTORY_MAX_AGE):
            await self._refresh_directory(now)
        if self._matcher is None and self.ctx.adguard.mode == "live":
            await self._refresh(now)
        tz = ZoneInfo(self.ctx.settings.tz)
        by_day = hours > 48
        # Every slot the strip should draw, in order: UTC hours, or local dates. Sent
        # rather than rebuilt in the browser — stepping wall-clock days across the
        # October clock change lands past `now` and loses today's cell for weeks.
        if by_day:
            first, last = since.astimezone(tz).date(), now.astimezone(tz).date()
            slots = [(first + timedelta(days=i)).isoformat()
                     for i in range((last - first).days + 1)]
        else:
            slots, h = [], since
            while h <= _floor_hour(now):
                slots.append(h.isoformat())
                h += timedelta(hours=1)

        stored = self.ctx.db.service_hits_since(since.isoformat())
        pending = [{**h, "domains": dict(h["domains"]), "name": None}
                   for h in self._hits.values() if h["hour"] >= since.isoformat()]
        rows: dict[tuple[str, str], dict] = {}
        for h in stored + pending:
            k = (h["client"], h["service"])
            r = rows.setdefault(k, {"client": h["client"], "service": h["service"],
                                    "allowed": 0, "blocked": 0, "tracker": 0, "restricted": 0,
                                    "first_seen": h["first_seen"], "last_seen": h["last_seen"],
                                    "domains": Counter(), "hours": set(), "timeline": {},
                                    "stored_name": None})
            for f in ("allowed", "blocked", "tracker", "restricted"):
                r[f] += h.get(f) or 0
            r["first_seen"] = min(filter(None, (r["first_seen"], h["first_seen"])))
            r["last_seen"] = max(filter(None, (r["last_seen"], h["last_seen"])))
            r["domains"].update(h.get("domains") or {})
            r["hours"].add(h["hour"])
            r["stored_name"] = h.get("name") or r["stored_name"]
            hour = parse_time(h["hour"])
            slot = hour.astimezone(tz).date().isoformat() if (by_day and hour) else h["hour"]
            t = r["timeline"].setdefault(slot, [0, 0])
            t[0] += (h.get("allowed") or 0) + (h.get("restricted") or 0)
            t[1] += h.get("blocked") or 0

        stored_devices = self.address_book()

        def who(client: str, fallback: Optional[str] = None) -> dict:
            idx = self._index.get(client)
            if idx is not None:
                if idx["name"]:
                    group = idx.get("group")
                    return {"name": idx["name"], "name_source": idx["source"],
                            "adguard_client": idx["adguard_client"], "group": group,
                            "managed": group is not None}
                # AdGuard knows the address but has no name for it now. Say so, rather
                # than borrow what it was called when some other device had it.
                return {"name": None, "name_source": "ip", "adguard_client": None,
                        "group": None, "managed": False}
            d = stored_devices.get(client) or {}
            name = fallback or d.get("name")
            return {"name": name, "name_source": d.get("name_source") if name else "ip",
                    "adguard_client": None, "group": None,
                    # AdGuard's client list unread (down since boot): whether Warden
                    # manages this device is unknown, not "no"
                    "managed": False if self._directory is not None else None}

        names = self._matcher.names if self._matcher else {}
        groups = self._matcher.groups if self._matcher else {}
        cfg_names = {s.id: s.name for s in self.ctx.config.services}

        out_rows = []
        for r in rows.values():
            dev = stored_devices.get(r["client"]) or {}
            out_rows.append({
                "client": r["client"], **who(r["client"], r["stored_name"]),
                "looks_like": looks_like(dev.get("hints") or {}),
                "service": r["service"],
                "service_name": names.get(r["service"]) or cfg_names.get(r["service"]) or r["service"],
                "allowed": r["allowed"] + r["restricted"], "blocked": r["blocked"],
                "tracker": r["tracker"], "restricted": r["restricted"],
                "first_seen": r["first_seen"], "last_seen": r["last_seen"],
                "hours_active": len(r["hours"]),
                "top_domains": [d for d, _ in r["domains"].most_common(3)],
                # tracker-only hours are left out: telemetry dropped by an ad list is
                # neither "got through" nor "blocked", and a cell would have to be one
                "timeline": sorted([k, a, b] for k, (a, b) in r["timeline"].items() if a or b),
            })
        out_rows.sort(key=lambda x: x["last_seen"] or "", reverse=True)

        services: dict[str, dict] = {}
        for r in out_rows:
            s = services.setdefault(r["service"], {
                "id": r["service"], "name": r["service_name"], "group": groups.get(r["service"]),
                "warden_switch": r["service"] in self._managed_ids,
                "devices": 0, "allowed": 0, "blocked": 0, "unmanaged_allowed": 0})
            s["devices"] += 1
            s["allowed"] += r["allowed"]
            s["blocked"] += r["blocked"]
            if r["allowed"] and r["managed"] is False:
                s["unmanaged_allowed"] += 1

        # every address: seen by Warden in the window, or counted by AdGuard today
        stats, stats_hours = await self._stats_window(now)
        window_start = since.isoformat()
        tried: dict[str, set[str]] = {}
        for r in out_rows:
            tried.setdefault(r["client"], set()).add(r["service"])
        addrs = {c for c, d in stored_devices.items() if (d.get("last_seen") or "") >= window_start}
        addrs |= set(stats or {})
        devices = []
        for c in addrs:
            d = stored_devices.get(c) or {}
            devices.append({
                "client": c, **who(c),
                "looks_like": looks_like(d.get("hints") or {}),
                "hints": dict(sorted(((k, v) for k, v in (d.get("hints") or {}).items()
                                      if k != ENCRYPTED_DNS), key=lambda kv: -kv[1])[:4]),
                "encrypted_dns": (d.get("hints") or {}).get(ENCRYPTED_DNS, 0),
                "lookups_24h": (stats or {}).get(c),
                "lookups_seen": d.get("lookups") or 0,
                "last_seen": d.get("last_seen"),
                "services": sorted(tried.get(c, ())),
            })
        devices.sort(key=lambda x: (-(x["lookups_24h"] or 0), -(x["lookups_seen"] or 0)))

        # on the network (AdGuard has a name or a client for it) but silent all day
        silent = []
        if stats is not None and self._directory is not None:
            skip = {self._adguard_host()}
            day_ago = (now - timedelta(hours=24)).isoformat()
            for ip, meta in self._index.items():
                try:
                    addr = ipaddress.ip_address(ip)
                except ValueError:
                    continue
                if (addr.is_loopback or addr.is_multicast or addr.is_link_local
                        or not addr.is_private or ip in skip):
                    continue
                seen = (stored_devices.get(ip) or {}).get("last_seen") or ""
                if ip in stats or seen >= day_ago:       # asked within AdGuard's span, or ours
                    continue
                silent.append({"client": ip, **who(ip),
                               "looks_like": looks_like((stored_devices.get(ip) or {}).get("hints") or {}),
                               "last_seen": seen or None})
            silent.sort(key=lambda x: (ipaddress.ip_address(x["client"]).version,
                                       int(ipaddress.ip_address(x["client"]))))

        return {
            "window_hours": hours, "since": window_start, "now": now.isoformat(),
            "timeline_unit": "day" if by_day else "hour", "slots": slots,
            "collector": self.status(),
            "services": sorted(services.values(), key=lambda s: (-s["devices"], s["name"].lower())),
            "rows": out_rows,
            "devices": devices,
            "silent": silent,
            "stats_available": stats is not None, "stats_hours": stats_hours,
        }
