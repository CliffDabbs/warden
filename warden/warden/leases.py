"""Who has which address — read from the DHCP server, so devices can be known by MAC.

AdGuard identifies a device only by the IP it asks from, and DHCP moves IPs. Warden
needs something that doesn't move, and the DHCP server has it: every lease pairs an IP
with the MAC address that holds it (and usually the hostname the device announced).
The router's ARP table adds the devices that are on the network right now, including
any with a fixed address that never asks DHCP for one.

This module only READS. One SSH command, run through the existing `hosts:` plumbing
(hosts.py), prints pfSense's lease files and its ARP table; the parsers below turn that
into `Lease`s. Both of pfSense's DHCP servers are understood — ISC dhcpd (the default up
to 2.7) and Kea (the default since) — so a pfSense upgrade doesn't silently blind it.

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
_ISC_MARK, _KEA_MARK, _ARP_MARK = "#==WARDEN-ISC==#", "#==WARDEN-KEA==#", "#==WARDEN-ARP==#"

# /bin/sh explicitly: a pfSense shell account's login shell is tcsh, where `2>/dev/null`
# is a syntax error. -n: no reverse lookups, so the ARP read is instant.
COMMAND = ("/bin/sh -c '"
           f"echo \"{_ISC_MARK}\"; cat {ISC_FILE} 2>/dev/null; "
           f"echo \"{_KEA_MARK}\"; cat {KEA_FILE} 2>/dev/null; "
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


def parse_output(text: str, now: Optional[datetime] = None) -> tuple[list[Lease], str]:
    """The SSH command's whole output → (leases, which DHCP server it came from).

    Kea wins when both files exist (a migrated box keeps the old ISC file around).
    ARP entries are added for addresses no live lease covers, so a fixed-address
    device is still known by its MAC.
    """
    def section(mark: str, nxt: Optional[str]) -> str:
        i = text.find(mark)
        if i < 0:
            return ""
        j = text.find(nxt, i) if nxt else -1
        return text[i + len(mark): j if j >= 0 else None]

    isc = parse_isc(section(_ISC_MARK, _KEA_MARK), now)
    kea = parse_kea(section(_KEA_MARK, _ARP_MARK).strip(), now)
    arp = parse_arp(section(_ARP_MARK, None))
    leases, server = (kea, "kea") if kea else (isc, "isc" if isc else "")
    live = {l.ip for l in leases if l.active}
    for a in arp:
        if a.ip not in live:
            leases.append(a)
    return leases, server or ("arp" if arp else "")


async def read_leases(ctx) -> tuple[list[Lease], str]:
    """Run the command on `network.leases_host`. Raises with a reason a parent can act on."""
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
    return leases, server
