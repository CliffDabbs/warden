"""Who has which address — read from the DHCP server, so devices can be known by MAC.

AdGuard identifies a device only by the IP it asks from, and DHCP moves IPs. Warden
needs something that doesn't move, and the DHCP server has it: every lease pairs an IP
with the MAC address that holds it (and usually the hostname the device announced).
The router's ARP table adds the devices that are on the network right now, including
any with a fixed address that never asks DHCP for one.

This module only READS. One SSH command, run through the existing `hosts:` plumbing
(hosts.py), prints pfSense's lease files, the names its DNS resolver has registered for
each lease, and its ARP table; the parsers below turn that into `Lease`s and a name per
address. Both of pfSense's DHCP servers are understood — ISC dhcpd (the default up to
2.7) and Kea (the default since) — so a pfSense upgrade doesn't silently blind it.

**The registered names are what's live.** On this pfSense (2.9.0) Kea's lease file has
not been written since 2026-10-22, but `/var/unbound/leases/leases4.conf` — the name
each DHCP client announced, registered in the resolver — is rewritten on every lease.
A name matters more than a MAC for anything that docks: a Surface Dock has its own
network adapter, so a laptop plugged into it shows up with the DOCK's MAC and the
dock's address, and only the name it gives DHCP (`surface`) says which laptop it is.
On 2026-11-06 Luke's laptop sat on Asta's dock as "a stranger at .170" for an hour and
a half of YouTube. See devicewatch.py for how names decide who holds an address.

    pfSense:  System > User Manager — a user (e.g. `warden`) with the privilege
              "User - System: Shell account access"; System > Advanced: Secure Shell on.
    .env:     PFSENSE_SSH_USER / PFSENSE_SSH_PASS
    yaml:     hosts: { pfsense: { address: 10.7.11.2, user_env: PFSENSE_SSH_USER,
                                  password_env: PFSENSE_SSH_PASS } }
              network: { leases_host: pfsense }
"""
from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional

ISC_FILE = "/var/dhcpd/var/db/dhcpd.leases"
KEA_FILE = "/var/lib/kea/dhcp4.leases"
NAMES_FILE = "/var/unbound/leases/leases4.conf"
_ISC_MARK, _KEA_MARK, _ARP_MARK = "#==WARDEN-ISC==#", "#==WARDEN-KEA==#", "#==WARDEN-ARP==#"
_NAMES_MARK = "#==WARDEN-NAMES==#"
_MARKS = (_ISC_MARK, _KEA_MARK, _NAMES_MARK, _ARP_MARK)

# /bin/sh explicitly: a pfSense shell account's login shell is tcsh, where `2>/dev/null`
# is a syntax error. -n: no reverse lookups, so the ARP read is instant.
COMMAND = ("/bin/sh -c '"
           f"echo \"{_ISC_MARK}\"; cat {ISC_FILE} 2>/dev/null; "
           f"echo \"{_KEA_MARK}\"; cat {KEA_FILE} 2>/dev/null; "
           f"echo \"{_NAMES_MARK}\"; cat {NAMES_FILE} 2>/dev/null; "
           f"echo \"{_ARP_MARK}\"; arp -an 2>/dev/null'")

_MAC = re.compile(r"^([0-9a-f]{1,2}[:-]){5}[0-9a-f]{1,2}$", re.I)


def norm_mac(raw: str) -> Optional[str]:
    """`AA-BB-CC-1-2-3` → `aa:bb:cc:01:02:03`; None for anything that isn't a MAC."""
    s = (raw or "").strip().lower()
    if not _MAC.match(s):
        return None
    return ":".join(p.zfill(2) for p in re.split(r"[:-]", s))


def randomised(mac: str) -> bool:
    """A locally-administered MAC — a phone/tablet's "private Wi-Fi address". Stable per
    network unless the device is set to rotate it, so worth saying out loud."""
    try:
        return bool(int(mac.split(":")[0], 16) & 0x02)
    except (ValueError, IndexError):
        return False


@dataclass
class Lease:
    ip: str
    mac: str
    hostname: str = ""
    active: bool = True
    ends: Optional[datetime] = None      # UTC; None = never / unknown
    starts: Optional[datetime] = None
    source: str = "dhcp"                 # dhcp | arp
    extra: dict = field(default_factory=dict)


def _isc_time(raw: str) -> Optional[datetime]:
    """`3 2026/11/04 08:00:00` (weekday, UTC date and time) → aware UTC; `never` → None."""
    parts = raw.strip().rstrip(";").split()
    if len(parts) < 3 or parts[0] == "never":
        return None
    try:
        return datetime.strptime(f"{parts[1]} {parts[2]}", "%Y/%m/%d %H:%M:%S").replace(
            tzinfo=timezone.utc)
    except ValueError:
        return None


def parse_isc(text: str, now: Optional[datetime] = None) -> list[Lease]:
    """ISC dhcpd.leases. The file is an append log: the LAST block for an IP is the
    current one, and a lease whose binding state isn't `active` (or has ended) is not
    holding the address any more."""
    now = now or datetime.now(timezone.utc)
    by_ip: dict[str, Lease] = {}
    for m in re.finditer(r"lease\s+(\d+\.\d+\.\d+\.\d+)\s*\{(.*?)\}", text or "", re.S):
        ip, body = m.group(1), m.group(2)
        mac = hostname = ""
        state = "active"
        starts = ends = None
        for line in body.splitlines():
            line = line.strip()
            if line.startswith("hardware ethernet"):
                mac = norm_mac(line.split()[-1].rstrip(";")) or ""
            elif line.startswith("client-hostname"):
                hostname = line.split(None, 1)[1].strip().rstrip(";").strip('"')
            elif line.startswith("binding state"):
                state = line.split()[-1].rstrip(";")
            elif line.startswith("starts"):
                starts = _isc_time(line.split(None, 1)[1])
            elif line.startswith("ends"):
                ends = _isc_time(line.split(None, 1)[1])
        if not mac:
            continue
        active = state == "active" and (ends is None or ends > now)
        by_ip[ip] = Lease(ip, mac, hostname, active, ends, starts)
    return list(by_ip.values())


def parse_kea(text: str, now: Optional[datetime] = None) -> list[Lease]:
    """Kea's memfile CSV (`address,hwaddr,client_id,valid_lifetime,expire,…,hostname,
    state,…`). Also an append log — last row per address wins. State 0 is a live lease;
    1 declined, 2 expired-reclaimed."""
    now = now or datetime.now(timezone.utc)
    rows = [ln for ln in (text or "").splitlines() if ln.strip()]
    if not rows or not rows[0].startswith("address"):
        return []
    by_ip: dict[str, Lease] = {}
    for r in csv.DictReader(io.StringIO("\n".join(rows))):
        ip, mac = (r.get("address") or "").strip(), norm_mac(r.get("hwaddr") or "")
        if not ip or not mac:
            continue
        try:
            ends = datetime.fromtimestamp(int(r.get("expire") or 0), timezone.utc)
        except (ValueError, OverflowError, OSError):
            ends = None
        try:
            life = int(r.get("valid_lifetime") or 0)
        except ValueError:
            life = 0
        starts = (datetime.fromtimestamp(ends.timestamp() - life, timezone.utc)
                  if ends and life else None)
        state = (r.get("state") or "0").strip()
        hostname = (r.get("hostname") or "").strip().rstrip(".")
        active = state == "0" and (ends is None or ends > now)
        by_ip[ip] = Lease(ip, mac, hostname.split(".")[0] if hostname else "", active,
                          ends, starts)
    return list(by_ip.values())


def parse_arp(text: str) -> list[Lease]:
    """FreeBSD `arp -an`: `? (10.7.11.151) at aa:bb:cc:dd:ee:ff on igb1 expires in 1135
    seconds [ethernet]`. Incomplete entries and the router's own (`permanent`) skipped."""
    out = []
    for m in re.finditer(r"\((\d+\.\d+\.\d+\.\d+)\)\s+at\s+(\S+)(.*)", text or ""):
        mac = norm_mac(m.group(2))
        if not mac or "permanent" in m.group(3):
            continue
        out.append(Lease(m.group(1), mac, "", True, source="arp"))
    return out


_LOCAL_DATA = re.compile(r'local-data:\s*"(\S+)\s+\d+\s+IN\s+(A|PTR)\s+(\S+)"', re.I)


def parse_names(text: str) -> dict[str, str]:
    """pfSense's resolver registrations (`leases4.conf`) → {ip: short hostname}.

        local-data: "surface.home.arpa. 240000 IN A 10.7.11.170"
        local-data: "170.11.7.10.in-addr.arpa. 240000 IN PTR surface.home.arpa."

    The PTR line is the answer for an address (one per address); an A line fills in an
    address with no PTR. Names are lower-cased and cut to their first label, like
    every other hostname in Warden.
    """
    ptr: dict[str, str] = {}
    a: dict[str, str] = {}
    for m in _LOCAL_DATA.finditer(text or ""):
        owner, kind, value = m.group(1).rstrip("."), m.group(2).upper(), m.group(3).rstrip(".")
        if kind == "PTR":
            octets = owner.lower().removesuffix(".in-addr.arpa").split(".")
            if len(octets) == 4 and all(o.isdigit() for o in octets):
                ptr[".".join(reversed(octets))] = value.split(".")[0].lower()
        elif re.fullmatch(r"\d+\.\d+\.\d+\.\d+", value):
            a.setdefault(value, owner.split(".")[0].lower())
    return {**a, **ptr}


def _sections(text: str) -> dict[str, str]:
    """Cut the command's output at its marks. A mark that's missing (an older command,
    a test) just means an empty section; each section runs to the next mark present."""
    found = sorted((i, m) for m in _MARKS if (i := (text or "").find(m)) >= 0)
    out = {m: "" for m in _MARKS}
    for n, (i, m) in enumerate(found):
        end = found[n + 1][0] if n + 1 < len(found) else None
        out[m] = text[i + len(m): end]
    return out


def parse_output(text: str, now: Optional[datetime] = None) -> tuple[list[Lease], str]:
    """The SSH command's whole output → (leases, which DHCP server it came from).

    Kea wins when both files hold a live lease (a migrated box keeps the old ISC file
    around); a file with nothing live in it — Kea's here since 2026-10-22 — doesn't
    count. ARP entries are added for addresses no live lease covers, so a fixed-address
    device is still known by its MAC; each carries the name pfSense has registered for
    its address, if any (see read_names / parse_names for the names themselves).
    """
    sec = _sections(text)
    isc = parse_isc(sec[_ISC_MARK], now)
    kea = parse_kea(sec[_KEA_MARK].strip(), now)
    arp = parse_arp(sec[_ARP_MARK])
    names = parse_names(sec[_NAMES_MARK])
    if any(l.active for l in kea):
        leases, server = kea, "kea"
    elif any(l.active for l in isc):
        leases, server = isc, "isc"
    else:
        leases, server = [], ""
    live = {l.ip for l in leases if l.active}
    for a in arp:
        if a.ip not in live:
            a.hostname = names.get(a.ip, "")
            leases.append(a)
    return leases, server or ("arp" if arp else "")


async def read_leases(ctx) -> tuple[list[Lease], str, dict[str, str]]:
    """Run the command on `network.leases_host` → (leases, server, registered names).
    Raises with a reason a parent can act on."""
    name = ctx.config.network.leases_host
    host = ctx.config.host(name) if name else None
    if host is None:
        raise RuntimeError(f"network.leases_host {name!r} is not one of the `hosts:`")
    hosts = getattr(ctx, "hosts", None)
    if hosts is None:
        raise RuntimeError("host control is not available")
    status, out, err = await hosts.run(host, COMMAND)
    leases, server = parse_output(out)
    if not leases:
        raise RuntimeError(f"no leases or ARP entries readable on {host.address}"
                           + (f": {err[:200]}" if err else f" (exit {status})"))
    return leases, server, parse_names(_sections(out)[_NAMES_MARK])
