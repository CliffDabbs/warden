"""DeviceWatch — know each device by what it is, not by the address it had last week.

Why this exists. AdGuard tells devices apart only by IP address, and DHCP moves IPs.
On 2026-10-22 the Samsung TV was handed the address AdGuard had down as Luke's laptop's
WiFi. From then on the TV got the kids' rules, the "Living Room TV" entry pointed at an
address nobody used, and for two weeks unblocking the TV did nothing — while the
household tried switch after switch to make it work. Nothing in Warden noticed.

Three jobs, every `network.poll_seconds`:

1. **Follow** (needs `network.leases_host`). The router says, right now, which MAC is
   at which address (ARP) and which NAME each address registered when it took its
   lease (leases.py). Each managed device is bound to its MAC(s) and hostname the
   first time it is seen; Warden then keeps that device's addresses in AdGuard exactly
   where it is, and says so in the Activity feed — no static IPs needed.

   **The name an address registered decides who it belongs to.** A Surface Dock has
   its own network adapter: a laptop plugged into one shows up with the DOCK's MAC at
   the dock's address, and only the name it gave DHCP says which laptop it is. On
   2026-11-06 Luke's laptop (`surface`) sat on Asta's desk dock as an unknown .170 and
   watched YouTube for an hour and a half. So:
     * a device with a distinctive hostname is followed to every address registered
       under that name — Wi-Fi, its own dock, anyone else's dock;
     * an address registered under ANOTHER name is never taken, and is given up if
       held — when Asta's work laptop goes back on her dock, .170 leaves Luke's laptop
       within one poll, whatever MAC is behind it. Her laptop is never given his rules;
     * MACs are no longer "adopted" by hostname: a dock's MAC would stick to whoever
       docked first.
   An address another AdGuard client still claims is taken from it only when that
   client is one Warden follows itself; anything else is reported, not overwritten.

2. **Warn** (works without leases). From the query-log tally (querylog.py): a managed
   device with no DNS at any of its addresses for `network.silent_hours`, or an address
   that has started to look like a different kind of device from the one bound there
   (a Windows laptop's address now phoning Samsung's TV servers). Where the device's
   hostname shows up at another address, the warning offers the move.

3. **To sort**. Every address on the network that no AdGuard client names: what it
   looks like, its hostname, what it streams, when it was last seen — so a new tablet,
   or a TV nobody ever set up, can be brought under control in one click (`manage`)
   or marked as fine to leave alone (`ignore`). Unknown devices stay open meanwhile
   (the household's choice, 2026-11-04): listed, not blocked.
"""
from __future__ import annotations

import asyncio
import ipaddress
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from .leases import Lease, randomised, read_leases
from .models import ServiceState, utcnow

log = logging.getLogger("warden.devicewatch")

STREAM_DAYS = 7
# What looks_like() labels belong together: a laptop whose address starts looking like
# "Windows PC" from "Xbox" (the Xbox app) is still a laptop; one that starts looking
# like a Samsung TV is not.
FAMILY = {
    "Samsung TV": "tv", "LG TV": "tv", "Android TV / Google TV": "tv", "Chromecast": "tv",
    "Roku": "tv", "Fire TV / Fire tablet": "tv", "TV or streaming box": "tv",
    "Windows PC": "pc", "Xbox": "pc", "Apple device": "apple", "Android device": "android",
    "Amazon Echo": "speaker", "Sonos": "speaker", "Meta Quest": "headset",
    "PlayStation": "console", "Nintendo Switch": "console", "Printer": "printer",
    "Home Assistant": "server", "Smart plug (Tuya)": "plug",
}
# What a device that could stream looks like — the ones worth listing first in "to sort".
WATCHABLE = {"tv", "pc", "apple", "android", "headset", "console"}


def _ipv4(s: str) -> bool:
    try:
        return isinstance(ipaddress.ip_address(s), ipaddress.IPv4Address)
    except ValueError:
        return False


def short_host(name: str) -> str:
    """`samsung.home.arpa` → `samsung`; '' for nothing useful."""
    return (name or "").strip().rstrip(".").split(".")[0].lower()


def _parse(iso: str) -> Optional[datetime]:
    try:
        d = datetime.fromisoformat(iso)
    except (TypeError, ValueError):
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


class DeviceWatch:
    def __init__(self, ctx) -> None:
        self.ctx = ctx
        self._task: Optional[asyncio.Task] = None
        self._lock = asyncio.Lock()
        self.leases: list[Lease] = []
        self.names: dict[str, str] = {}         # ip -> name registered with pfSense
        self.lease_status: dict[str, Any] = {"configured": False, "ok": None, "server": "",
                                             "count": 0, "names": 0, "at": None, "error": ""}
        self.issues: list[dict] = []
        self.moves: list[dict] = []             # the last few moves, for the page
        self.last_run: Optional[str] = None

    @property
    def cfg(self):
        return self.ctx.config.network

    # ── lifecycle ────────────────────────────────────────────────────────────
    async def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    async def _loop(self) -> None:
        await asyncio.sleep(20)                 # let AdGuard and the query log settle
        while True:
            try:
                await self.run()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("device watch failed")
            # Short: the gap between a laptop docking somewhere new and its rules
            # following it is one poll.
            await asyncio.sleep(max(15, int(self.cfg.poll_seconds or 30)))

    # ── one look ─────────────────────────────────────────────────────────────
    async def run(self) -> dict[str, Any]:
        async with self._lock:
            await self._read_leases()
            directory = await self.ctx.adguard.directory()
            book = self._address_book()
            self._bind(directory, book)
            moves = await self._follow(directory) if self.leases else []
            if moves:
                directory = await self.ctx.adguard.directory()
            self.issues = self._find_issues(directory, book)
            self.last_run = utcnow().isoformat()
        if moves:
            await self.ctx.after_change("devicewatch")
        return {"moves": moves, "issues": self.issues, "leases": self.lease_status}

    async def _read_leases(self) -> None:
        st = self.lease_status
        st["configured"] = bool(self.cfg.leases_host)
        if not st["configured"]:
            self.leases, self.names = [], {}
            st.update(ok=None, error="", count=0, names=0, server="")
            return
        try:
            self.leases, st["server"], self.names = await read_leases(self.ctx)
            st.update(ok=True, error="", count=len(self.leases), names=len(self.names),
                      at=utcnow().isoformat())
        except Exception as e:
            # keep the last good leases: a pfSense reboot must not undo every binding
            st.update(ok=False, error=f"{type(e).__name__}: {e}"[:300], at=utcnow().isoformat())
            log.warning("could not read DHCP leases: %s", e)

    def _address_book(self) -> dict[str, dict]:
        ql = getattr(self.ctx, "querylog", None)
        try:
            return ql.address_book() if ql is not None else {
                d["client"]: d for d in self.ctx.db.lookup_devices()}
        except Exception:
            log.exception("could not read the query-log tally")
            return {}

    # ── who is where ─────────────────────────────────────────────────────────
    def _lease_by_ip(self) -> dict[str, Lease]:
        out: dict[str, Lease] = {}
        for l in self.leases:
            if l.active and (l.ip not in out or l.source == "dhcp"):
                out[l.ip] = l
        return out

    @staticmethod
    def _rdns(directory: dict) -> dict[str, str]:
        return {a.get("ip"): short_host(a.get("name") or "")
                for a in directory.get("auto_clients") or []
                if a.get("ip") and a.get("source") == "rDNS" and a.get("name")}

    def _managed(self, directory: dict) -> list[dict]:
        groups = directory.get("groups") or {}
        return [c for c in directory.get("clients") or []
                if c.get("name") in groups and c.get("name") not in self.ctx.config.unmanaged]

    def _registered(self) -> dict[str, str]:
        """{ip: the name the device at that address gave DHCP}. pfSense's resolver
        registrations are the live answer; a live DHCP lease's own hostname fills any
        address they don't cover."""
        out = {l.ip: short_host(l.hostname) for l in self.leases
               if l.active and l.source == "dhcp" and short_host(l.hostname)}
        out.update({ip: short_host(h) for ip, h in self.names.items() if short_host(h)})
        return out

    def _hostname_of(self, ip: str, rdns: dict[str, str]) -> str:
        return self._registered().get(ip) or rdns.get(ip, "")

    def _generic(self, hostname: str) -> bool:
        return not hostname or hostname in {h.lower() for h in self.cfg.generic_hostnames}

    def _bind(self, directory: dict, book: dict[str, dict]) -> None:
        """Remember what each managed device is, the first time it's seen — and add its
        MAC once leases become readable."""
        from .querylog import looks_like
        rdns = self._rdns(directory)
        by_ip = self._lease_by_ip()
        known = self.ctx.db.list_identities()
        for c in self._managed(directory):
            name = c["name"]
            ips = [i for i in c.get("ids") or [] if _ipv4(i)]
            macs = sorted({by_ip[i].mac for i in ips if i in by_ip})
            ident = known.get(name)
            if ident is None:
                host = next((self._hostname_of(i, rdns) for i in ips
                             if self._hostname_of(i, rdns)), "")
                kind = next((looks_like((book.get(i) or {}).get("hints") or {})
                             for i in ips if looks_like((book.get(i) or {}).get("hints") or {})),
                            None)
                self.ctx.db.set_identity(name, macs=macs, hostname=host or None, kind=kind)
            elif macs and not ident["macs"]:         # leases have just become readable
                self.ctx.db.set_identity(name, macs=macs, hostname=ident.get("hostname"),
                                         kind=ident.get("kind"))

    # ── following ────────────────────────────────────────────────────────────
    async def _follow(self, directory: dict) -> list[dict]:
        """Keep AdGuard's addresses for each managed device exactly where it is now:
        every address registered under its (distinctive) name, plus wherever its own
        MACs are — and never an address registered under someone else's name."""
        idents = self.ctx.db.list_identities()
        clients = {c["name"]: c for c in directory.get("clients") or []}
        managed = {c["name"] for c in self._managed(directory)}
        holder = {i: c["name"] for c in clients.values() for i in c.get("ids") or []}
        names = self._registered()
        moves: list[dict] = []

        # Two followed devices claiming one distinctive name: follow neither by it.
        host_owner: dict[str, Optional[str]] = {}
        for n in managed:
            h = short_host((idents.get(n) or {}).get("hostname") or "")
            if h and not self._generic(h):
                host_owner[h] = None if h in host_owner else n

        for name in sorted(managed):
            d = idents.get(name)
            if not d:
                continue
            host = short_host(d.get("hostname") or "")
            by_name_ok = bool(host) and host_owner.get(host) == name
            if not d["macs"] and not by_name_ok:
                continue

            def foreign(ip: str) -> bool:
                # pfSense says a device with a different name took this address
                reg = names.get(ip)
                return bool(host and reg and reg != host)

            by_mac = {l.ip for l in self.leases
                      if l.active and l.mac in d["macs"] and not foreign(l.ip)}
            by_name = {ip for ip, h in names.items() if by_name_ok and h == host}
            cur = list(clients[name].get("ids") or [])
            cur_ips = [i for i in cur if _ipv4(i)]
            gone = [i for i in cur_ips if foreign(i)]
            # Exactly where it is now. An old address nobody holds is not kept "just in
            # case": a stale address is what handed the TV the kids' rules — whoever
            # DHCP gives it to next inherits this device's.
            now_ips = by_mac | by_name
            if not now_ips:
                # switched off: leave its addresses be — except one another device
                # has registered since, which is that device's now
                now_ips = {i for i in cur_ips if i not in gone}
                if not now_ips:
                    if gone:
                        moves.append(await self._release_all(name, cur, gone, d, names))
                    continue
            want = sorted(now_ips)
            if set(want) == set(cur_ips):
                continue
            blocked = []
            for ip in set(want) - set(cur_ips):
                other = holder.get(ip)
                if not other or other == name:
                    continue
                if other in idents and other in managed:
                    # one Warden follows itself: the lease says the address moved on
                    rest = [i for i in clients[other].get("ids") or [] if i != ip]
                    try:
                        await self.ctx.adguard.set_client_ids(other, rest)
                        clients[other]["ids"] = rest
                        holder.pop(ip, None)
                    except Exception as e:
                        blocked.append(f"{ip} (held by {other}: {e})")
                else:
                    blocked.append(f"{ip} (AdGuard client “{other}” still claims it)")
            want = [i for i in want if not any(b.startswith(i + " ") for b in blocked)]
            if blocked:
                self._note_blocked(name, blocked)
            if not want:
                # Never leave a device with no address at all: unrecognised, it would
                # fall out of every rule. Keep what it has and let the warning say why —
                # but still give up any address another device has registered since.
                want = [i for i in cur_ips if i not in gone]
                if not want and gone:
                    moves.append(await self._release_all(name, cur, gone, d, names))
                    continue
                if not want or set(want) == set(cur_ips):
                    continue
            new_ids = [i for i in cur if not _ipv4(i)] + want
            if set(new_ids) == set(cur):
                continue
            try:
                await self.ctx.adguard.set_client_ids(name, new_ids)
            except Exception as e:
                self._note_blocked(name, [f"AdGuard refused: {e}"])
                continue
            clients[name]["ids"] = new_ids
            for ip in want:
                holder[ip] = name
            how = []
            if by_name & set(want):
                how.append(f"by name “{host}”")
            if by_mac & set(want):
                how.append(f"by MAC {', '.join(d['macs'])}")
            gave_up = [i for i in gone if i not in want]
            move = {"device": name, "from": cur_ips, "to": want, "at": utcnow().isoformat(),
                    "macs": d["macs"], "blocked": blocked,
                    "released": [{"ip": i, "now": names.get(i)} for i in gave_up]}
            moves.append(move)
            self.moves = ([move] + self.moves)[:20]
            await self.ctx.audit(
                "devicewatch", "device.moved", name,
                f"{', '.join(cur_ips) or 'no address'} → {', '.join(want)}"
                + (f" (followed {' and '.join(how)})" if how else "")
                + (f" · gave up {', '.join(f'{i} (now “{names.get(i)}”)' for i in gave_up)}"
                   if gave_up else "")
                + (f" · couldn't take {'; '.join(blocked)}" if blocked else ""))
        return moves

    async def _release_all(self, name: str, cur: list[str], gone: list[str], d: dict,
                           names: dict[str, str]) -> dict:
        """Every address this device had is registered to another device now. Give them
        all up — keeping one would hand that device this one's rules (Asta's work laptop
        back on her dock must never get Luke's). AdGuard can't hold a client with no id
        at all, so it keeps its own MAC, which matches nothing while AdGuard isn't the
        DHCP server: the device is parked, and picked up again by name or MAC as soon
        as it appears."""
        keep = [i for i in cur if not _ipv4(i)]
        if not keep:
            slug = re.sub(r"[^a-z0-9-]+", "-", (d.get("hostname") or name).lower()).strip("-")
            keep = [d["macs"][0]] if d.get("macs") else [f"warden-{slug or 'device'}"[:63]]
        move = {"device": name, "from": [i for i in cur if _ipv4(i)], "to": [],
                "at": utcnow().isoformat(), "macs": d.get("macs") or [], "blocked": [],
                "released": [{"ip": i, "now": names.get(i)} for i in gone]}
        try:
            await self.ctx.adguard.set_client_ids(name, keep)
        except Exception as e:
            self._note_blocked(name, [f"couldn't give up {', '.join(gone)}, which another "
                                      f"device has registered: AdGuard refused: {e}"])
            return {**move, "to": move["from"], "blocked": [str(e)]}
        self.moves = ([move] + self.moves)[:20]
        await self.ctx.audit(
            "devicewatch", "device.moved", name,
            f"gave up {', '.join(f'{i} (now “{names.get(i)}”)' for i in gone)} — every "
            f"address it had is another device's now; parked until it's seen again")
        return move

    def _note_blocked(self, name: str, why: list[str]) -> None:
        self._pending_blocked = getattr(self, "_pending_blocked", {})
        self._pending_blocked[name] = why

    # ── warnings ─────────────────────────────────────────────────────────────
    def _find_issues(self, directory: dict, book: dict[str, dict]) -> list[dict]:
        from .querylog import looks_like
        out: list[dict] = []
        registered = self._registered()
        rdns = {**self._rdns(directory), **registered}    # pfSense's names are the live ones
        idents = self.ctx.db.list_identities()
        clients = {c["name"]: c for c in directory.get("clients") or []}
        holder = {i: c["name"] for c in clients.values() for i in c.get("ids") or []}
        ql_on = bool(self.ctx.config.querylog.enabled)
        now = utcnow()
        quiet_after = now - timedelta(hours=max(1, int(self.cfg.silent_hours)))
        blocked = getattr(self, "_pending_blocked", {})
        self._pending_blocked = {}

        for c in self._managed(directory):
            name = c["name"]
            ips = [i for i in c.get("ids") or [] if _ipv4(i)]
            d = idents.get(name) or {}
            host = d.get("hostname") or ""
            # where its hostname is now, if not where AdGuard thinks
            elsewhere = sorted(ip for ip, h in rdns.items()
                               if host and not self._generic(host) and h == host
                               and ip not in ips)
            for l in self.leases:
                reg = registered.get(l.ip)
                if (l.active and l.mac in (d.get("macs") or []) and l.ip not in ips
                        and not (host and reg and reg != host)):   # not someone else's dock
                    elsewhere.append(l.ip)
            elsewhere = sorted(set(elsewhere))

            if name in blocked:
                out.append({"kind": "cant_follow", "device": name, "severity": "warn",
                            "text": f"{name} has moved, but Warden couldn't follow it all "
                                    f"the way: {'; '.join(blocked[name])}.",
                            "move_to": elsewhere[:1]})
            if ql_on and ips:
                seen = [_parse((book.get(i) or {}).get("last_seen") or "") for i in ips]
                seen = [s for s in seen if s]
                last = max(seen) if seen else None
                if last is None or last < quiet_after:
                    when = f"{last.day} {last.strftime('%b')}" if last else None
                    txt = (f"{name} hasn't used DNS at {', '.join(ips)} since {when}."
                           if when else f"{name} has never used DNS at {', '.join(ips)}.")
                    txt += (f" Its hostname “{host}” now answers at {', '.join(elsewhere)} — "
                            f"it has probably moved there." if elsewhere else
                            " If it's still in use, it has probably moved to an address "
                            "Warden doesn't know.")
                    out.append({"kind": "silent", "device": name, "severity": "warn",
                                "since": last.isoformat() if last else None, "text": txt,
                                "move_to": elsewhere[:1]})
            fam = FAMILY.get(d.get("kind") or "")
            for ip in ips:
                now_kind = looks_like((book.get(ip) or {}).get("hints") or {})
                nf = FAMILY.get(now_kind or "")
                if fam and nf and nf != fam:
                    out.append({"kind": "looks_different", "device": name, "ip": ip,
                                "severity": "warn",
                                "text": f"{name}'s address {ip} now looks like a {now_kind}, "
                                        f"not a {d.get('kind')} as it did — another device "
                                        f"has probably been given that address.",
                                "move_to": [i for i in elsewhere if i != ip][:1]})
            if elsewhere and not any(i["device"] == name for i in out) and not self.leases:
                out.append({"kind": "hostname_elsewhere", "device": name, "severity": "info",
                            "text": f"{name} (“{host}”) also answers at "
                                    f"{', '.join(elsewhere)}, which AdGuard doesn't know "
                                    f"as {name}.", "move_to": elsewhere[:1]})
        for i in out:
            if i.get("move_to"):
                other = holder.get(i["move_to"][0])
                i["move_holder"] = other if other and other != i["device"] else None
        return out

    # ── the page ─────────────────────────────────────────────────────────────
    async def view(self) -> dict[str, Any]:
        """Identities, issues, and the "to sort" list — for GET /api/devices."""
        from .querylog import looks_like
        directory = await self.ctx.adguard.directory()
        book = self._address_book()
        rdns = {**self._rdns(directory), **self._registered()}
        by_ip = self._lease_by_ip()
        known_ids = {i for c in directory.get("clients") or [] for i in c.get("ids") or []
                     if _ipv4(i)}
        ignored = self.ctx.db.ignored_devices()
        streams = self._streams()
        cutoff = utcnow() - timedelta(days=STREAM_DAYS)

        ips = set(by_ip)
        ips |= {ip for ip, d in book.items()
                if (_parse(d.get("last_seen") or "") or cutoff) > cutoff}
        ips |= {a.get("ip") for a in directory.get("auto_clients") or []
                if a.get("source") in ("ARP", "rDNS")}
        own = {self.ctx.settings.adguard_url.split("//")[-1].split(":")[0].split("/")[0]}
        unknown, ignored_list = [], []
        for ip in sorted((i for i in ips if i and _ipv4(i)),
                         key=lambda s: tuple(int(x) for x in s.split("."))):
            if ip in known_ids or ip in own or ip.startswith("127."):
                continue
            lease = by_ip.get(ip)
            d = book.get(ip) or {}
            kind = looks_like(d.get("hints") or {})
            entry = {
                "ip": ip, "mac": lease.mac if lease else None,
                "randomised_mac": bool(lease and randomised(lease.mac)),
                "hostname": (short_host(lease.hostname) if lease and lease.hostname
                             else rdns.get(ip, "")),
                "looks_like": kind, "family": FAMILY.get(kind or ""),
                "lookups": d.get("lookups") or 0, "last_seen": d.get("last_seen"),
                "streams": streams.get(ip, {}),
            }
            key = f"mac:{entry['mac']}" if entry["mac"] else f"ip:{ip}"
            entry["key"] = key
            if key in ignored or f"ip:{ip}" in ignored:
                ignored_list.append({**entry, "ignored": ignored.get(key) or ignored.get(f"ip:{ip}")})
                continue
            entry["watchable"] = (entry["family"] in WATCHABLE) or bool(entry["streams"])
            unknown.append(entry)
        unknown.sort(key=lambda e: (not e["watchable"], -sum(
            a + b for a, b in e["streams"].values()), -(e["lookups"] or 0)))

        idents = self.ctx.db.list_identities()
        identity = {}
        for name, d in idents.items():
            identity[name] = {**d, "randomised": [m for m in d["macs"] if randomised(m)]}
        return {
            "identity": identity, "issues": self.issues, "unknown": unknown,
            "ignored": ignored_list, "moves": self.moves[:10],
            "watch": {"last_run": self.last_run, "leases": dict(self.lease_status),
                      "following": bool(self.leases),
                      "querylog": bool(self.ctx.config.querylog.enabled)},
        }

    def _streams(self) -> dict[str, dict[str, list[int]]]:
        """{ip: {service: [allowed, blocked]}} over the last week, from the tally."""
        since = (utcnow() - timedelta(days=STREAM_DAYS)).isoformat()
        out: dict[str, dict[str, list[int]]] = {}
        try:
            rows = self.ctx.db.service_hits_since(since)
        except Exception:
            return out
        for r in rows:
            s = out.setdefault(r["client"], {}).setdefault(r["service"], [0, 0])
            s[0] += (r.get("allowed") or 0) + (r.get("restricted") or 0)
            s[1] += r.get("blocked") or 0
        return out

    # ── a parent's hand ──────────────────────────────────────────────────────
    async def manage(self, *, ip: str, group: str, name: str = "", client: str = "",
                     who: str) -> dict[str, Any]:
        """Bring a device under control: an existing AdGuard client gets the group's
        tags; an unknown address becomes a new client. Either way it is bound by MAC
        (if leases are readable) and set in line with its group straight away."""
        g = self.ctx.config.group(group)
        if g is None:
            raise ValueError(f"unknown group: {group!r}")
        if not g.match_tags:
            raise ValueError(f"the {group} group has no match_tags, so a device can't join "
                             f"it from here — add it under clients: in warden.yaml")
        directory = await self.ctx.adguard.directory()
        clients = {c["name"]: c for c in directory.get("clients") or []}
        if client:
            if client not in clients:
                raise ValueError(f"no AdGuard client called {client!r}")
            if client in self.ctx.config.unmanaged:
                raise ValueError(f"{client} is listed under unmanaged: in warden.yaml")
            await self.ctx.adguard.add_client_tags(client, g.match_tags)
            target = client
            ips = [i for i in clients[client].get("ids") or [] if _ipv4(i)]
        else:
            if not _ipv4(ip):
                raise ValueError(f"not an address: {ip!r}")
            holder = next((c["name"] for c in clients.values() if ip in (c.get("ids") or [])),
                          None)
            if holder:
                raise ValueError(f"{ip} already belongs to the AdGuard client “{holder}”")
            target = " ".join((name or "").split())[:60]
            if not target:
                raise ValueError("give the device a name")
            if target in clients:
                raise ValueError(f"there is already an AdGuard client called {target!r}")
            blocked = [s.id for s in self.ctx.config.services_for_group(group)]
            await self.ctx.adguard.add_client(target, [ip], g.match_tags, blocked)
            ips = [ip]
        # line it up with the group, whatever it was created with
        keeper = getattr(self.ctx, "unblocks", None)
        changed = []
        if keeper is not None:
            changed = await keeper.realign(
                target, group, [s.id for s in self.ctx.config.services_for_group(group)])
        from .querylog import looks_like
        book = self._address_book()
        by_ip = self._lease_by_ip()
        macs = sorted({by_ip[i].mac for i in ips if i in by_ip})
        host = next((self._hostname_of(i, self._rdns(directory)) for i in ips
                     if self._hostname_of(i, self._rdns(directory))), "")
        kind = next((looks_like((book.get(i) or {}).get("hints") or {}) for i in ips
                     if looks_like((book.get(i) or {}).get("hints") or {})), None)
        self.ctx.db.set_identity(target, macs=macs, hostname=host or None, kind=kind)
        for m in macs:
            self.ctx.db.unignore_device(f"mac:{m}")
        for i in ips:
            self.ctx.db.unignore_device(f"ip:{i}")
        await self.ctx.audit(who, "device.manage", target,
                             f"brought under control in {group} ({', '.join(ips)}"
                             + (f", MAC {', '.join(macs)}" if macs else ", no MAC yet")
                             + (f", looks like a {kind}" if kind else "") + ")")
        await self.ctx.after_change("device.manage")
        await self.run()
        return {"device": target, "group": group, "ips": ips, "macs": macs,
                "changed": changed}

    async def ignore(self, key: str, note: str, who: str) -> None:
        if not (key.startswith("mac:") or key.startswith("ip:")):
            raise ValueError("key must be mac:… or ip:…")
        self.ctx.db.ignore_device(key, note[:200], who)
        await self.ctx.audit(who, "device.ignore", key[4:], f"left alone — {note or 'no note'}")

    async def unignore(self, key: str, who: str) -> None:
        self.ctx.db.unignore_device(key)
        await self.ctx.audit(who, "device.unignore", key[4:], "back on the to-sort list")

    async def move(self, client: str, ip: str, who: str) -> dict[str, Any]:
        """A parent's one-click fix for a warning: this device is now at `ip`."""
        if not _ipv4(ip):
            raise ValueError(f"not an address: {ip!r}")
        directory = await self.ctx.adguard.directory()
        clients = {c["name"]: c for c in directory.get("clients") or []}
        if client not in clients:
            raise ValueError(f"no AdGuard client called {client!r}")
        other = next((c["name"] for c in clients.values()
                      if c["name"] != client and ip in (c.get("ids") or [])), None)
        if other:
            rest = [i for i in clients[other].get("ids") or [] if i != ip]
            await self.ctx.adguard.set_client_ids(other, rest)
        cur = clients[client].get("ids") or []
        new_ids = [i for i in cur if not _ipv4(i)] + [ip]
        await self.ctx.adguard.set_client_ids(client, new_ids)
        from .querylog import looks_like
        lease = self._lease_by_ip().get(ip)
        d = self.ctx.db.get_identity(client) or {"macs": [], "hostname": None, "kind": None}
        macs = [lease.mac] if lease else d["macs"]
        # what it looks like is learnt afresh at its new address
        kind = looks_like((self._address_book().get(ip) or {}).get("hints") or {})
        host = (short_host(lease.hostname) if lease and lease.hostname
                else self._rdns(directory).get(ip) or d.get("hostname"))
        self.ctx.db.set_identity(client, macs=macs, hostname=host or None, kind=kind)
        await self.ctx.audit(who, "device.moved", client,
                             f"{', '.join(i for i in cur if _ipv4(i)) or 'no address'} → {ip}"
                             + (f" (taken from {other})" if other else "") + " · by hand")
        await self.ctx.after_change("device.moved")
        await self.run()
        return {"device": client, "ids": new_ids, "taken_from": other}
