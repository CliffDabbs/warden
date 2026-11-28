# Network page and the end of warden.yaml — plan

2026-11-06. Agreed with Cliff in conversation; nothing below is built yet.

## Why

- **Groups can't say who uses a device.** Asta's iPad is in `kids` because Luke can use
  it. The TV is its own `tv` group although all four of us watch it. A device belongs
  to exactly one group, so "the iPad is Asta's, and Luke could pick it up" can't be
  written down.
- **IP addresses aren't devices.** On 2026-10-22 the TV took the laptop's address and
  for two weeks the wrong rules applied to both. MAC following (devicewatch.py) fixed
  that. pfSense is now readable (the `warden` shell user, since 2026-11-05), so Warden
  can know every device by its MAC.
- **The yaml is too rigid.** Every change is a file edit plus a restart, and half of it
  (devices, groups, who's who) changes with the household, not with the code.

## The household model

**People.** Cliff and Asta are adults, with no restrictions and their own Warden logins.
Luke and Sofia are kids. People can be grouped, so "the kids" is a group of people and
not a group of devices.

**Devices.** One device per physical thing, known by its MAC address(es), with:

- a name and a kind (TV, tablet, laptop, console…),
- **everyone who could use it** (Asta's iPad: Asta, Luke; the TV: everyone),
- free **labels** ("TV", "bedroom") so a rule can say "the TVs",
- *always open* for things nobody restricts (the Shield, today's `unmanaged`),
- its current IP from the leases and its pfSense reservation, if it has one.

**Docks are not devices.** A Surface Dock has its own network adapter, so a docked
laptop shows up with the *dock's* MAC and the dock's address. On 2026-11-06 Luke
plugged his laptop into Asta's desk dock, came up as .170 (her dock's address), and
watched YouTube for an hour and a half. AdGuard knew his laptop only as .54, its
Wi-Fi address, and Windows sends traffic over the wired dock when one is plugged in.
At 19:25 he came off the dock, went back to .54, and YouTube was blocked. So a laptop is identified by the name it gives DHCP (`surface`), which pfSense
keeps current in `/var/unbound/leases/leases4.conf`. ARP gives the MAC behind each
address. A dock is recorded as a **port** ("Asta's desk") and takes on the rules of
whichever laptop is in it, within one poll of that laptop plugging in. A port with
nothing recognised in it falls back to the strictest of the people who use that desk.
(The Kea lease file Warden reads today hasn't been written since 2026-10-22, so the
lease reader moves to `leases4.conf` + ARP regardless.)

A device that lists no kids is never restricted. Devices nobody has sorted yet stay
open and listed "to sort", as they are today.

**Switches** move from *group × service* to:

- **person × service**: "YouTube for Luke", "Netflix for Sofia";
- **label × service**: "Disney+ on the TVs" (for rules about places or kinds of screen).

**What a device actually gets is the strictest of its kids:** a service is open on a
device only if every kid who could use it, and every label it carries, has it open.
Luke can't get round his blocks on Asta's iPad or the TV.

**Adults open a device.** Signed in as themselves, Cliff or Asta opens one device, or
one service on it, until the 8pm reset or for 2 hours. This is today's per-device
unblock, audited with their name, and made easy to find on the device itself.

Safe search, parental and safe-browsing follow the same strictest rule: on for any
device a kid could use.

## Warden holds the state, AdGuard carries it out

Today the switch state *is* AdGuard: Warden writes blocked services per group and reads
them back. With people on several devices that stops working, because one AdGuard
client's list is now the sum of several people's switches. So:

- switches (person × service, label × service), adult unblocks and pins live in
  Warden's database;
- a **reconciler** works out each managed device's blocked list (strictest kid + labels
  − adult unblocks) and writes it to that device's AdGuard client, touching only the
  services Warden manages, as now;
- the reconciler runs whenever a switch changes and on a slow timer. A device whose
  AdGuard list has been changed behind Warden's back is put right and the change is
  reported in the Activity feed.

The dashboard switches become per person ("Luke: YouTube ●"), with a line under each
naming the devices that follow it.

## Rules

The rules stay as they are: model-driven at runtime, written parts re-read at every
firing, and no compiling. Only the **catalogue** the resolver picks from changes:

| today | becomes |
|---|---|
| `set_service(group, service)` | `set_person_service(person, service)`, `set_label_service(label, service)` |
| `set_group(group)` | `set_people(people group or person)`, `set_label(label)` |
| `set_client` / `set_client_service` | `set_device` / `set_device_service` (by device, not AdGuard name) |

"Block YouTube for the kids at 8pm" resolves to the kids people group. "Allow YouTube
when Luke has done his Atom" resolves to Luke alone, which is *better* than today:
Sofia's YouTube no longer opens because Luke finished his work. The text of the five
live rules doesn't change. The stored "last word per switch" that Reset replays is
mapped across once: `kids/x` becomes each kid's `x`, and `tv/x` becomes the label
TV's `x`.

## Config moves into the database

- New table `config_sections(section, json, version, updated_by, updated_at)`, one row
  per section (people, devices, labels, services, sources, practice, handwriting,
  querylog, network, quick_actions, hosts, managed_services, signals).
- `WardenConfig` stays the in-memory shape, so the 14 modules that read `ctx.config`
  keep working. Saving a section validates it with the same pydantic models, swaps
  `ctx.config` in place (no restart), audits the change and pushes it to open pages.
- **One import** at the first start: `warden.yaml` is read into the sections and set
  aside as `warden.yaml.imported`. After that the yaml is never read. Secrets stay in
  `.env`.

**The import keeps today's behaviour exactly.** Warden can't know who could use each
device, so every device in `kids` imports as usable by "the kids" (Luke and Sofia),
and every `tv` device gets the TV label plus "the kids". Nothing opens or closes at
cut-over. Cliff then sets the real people on the Network page.

## pfSense

- **Now (read-only, no new access):** reservations from `config.xml` (29 static
  mappings; the file is readable by the `warden` shell user) and leases from Kea and
  ARP. Each device shows its reservation. Warden flags conflicts: a reservation for a
  MAC that belongs to another device, two devices on one address, or a device moving
  off its reservation.
- **Later (writes):** add, change or remove a reservation from the device's own page.
  This waits for **pfSense 26.10**, due before the end of November 2026, which brings a
  built-in API to CE and is a free in-place upgrade from 2.9. Warden gets a small router
  interface now (read today, write once 26.10 is in) so the page doesn't change when
  writes arrive. Not the pfrest package: no confirmed 2.9 build, and its static-mapping
  endpoint has a known config.xml bug (#787).
- Worth knowing: `config.xml` is world-readable on pfSense, so the `warden` login can
  see the whole firewall config. Keep its password strong and unique.

## The Network page

One page in place of today's Devices tab:

- **People**: each person, adult or kid, their groups, and the devices that list them.
- **Devices**: name, kind, who could use it, labels, MACs, IP now, reservation, last
  seen, and what it's getting right now with why ("YouTube blocked: Luke").
  Open / close per service for adults.
- **To sort**: unknown MACs (vendor, hostname, what they look like), with "this is…"
  turning one into a device in one step.
- **Labels and services**: which services Warden manages and which people or labels
  each applies to.

## Build order

1. **Database config + import.** `config_sections`, loader, one-time import, and a test
   that the import gives an identical `WardenConfig`. Nothing visible changes.
2. **People and devices model + reconciler.** person/label switches, strictest-kid
   evaluation, adult unblocks. The import preserves today's state, checked by
   comparing every AdGuard client's blocked list before and after on a copy of the
   live db.
3. **Rules catalogue** switched to people/labels/devices, plus the one-time remap of the
   last word per switch.
4. **Network page** (people, devices, to sort, reservations read-only).
5. **Edit pages for the rest** (sources, practice and handwriting, quick actions, hosts,
   querylog, signals), then delete `warden.yaml` and its loader.
6. **pfSense writes**, after 26.10.

Each step is tested offline and on a throwaway instance (fake AdGuard, a copy of the
db), then cut over live, never near 19:00 UTC, with an image tag and db backup taken
first.

## Still to decide

- Sofia's devices: none are in Warden yet. They'll appear in "to sort".
- Whether a kid's switches start blocked or open the first time a new kid is added.
  Suggest blocked, matching today's `default_blocked`.
