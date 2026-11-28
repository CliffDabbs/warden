"""Domain models — the shared vocabulary every module speaks.

Split into three groups:
  * config models   — parsed from config/warden.yaml (WardenConfig and friends)
  * exchange models — Item (adapter output) and Signal (bus value); the contract
                      lingua franca, mirroring docs/sourceadapterCONTRACT.md §3
  * view models     — runtime snapshots the API/UI render (StateSnapshot etc.)

These types are FROZEN: parallel modules import them and must not redefine them.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
from enum import Enum
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


# ── enums ────────────────────────────────────────────────────────────────────
class ServiceState(str, Enum):
    """Runtime state of a service for a group/client. ON = allowed, OFF = blocked."""
    allowed = "allowed"
    blocked = "blocked"


class SignalType(str, Enum):
    bool = "bool"
    number = "number"
    string = "string"


# ── config models (config/warden.yaml) ──────────────────────────────────────
class Baseline(BaseModel):
    safe_search: bool = False
    parental: bool = False
    safebrowsing: bool = False


class GroupConfig(BaseModel):
    name: str
    tag: Optional[str] = None
    # AdGuard client tags that pull a device into this group automatically. ALL of
    # them must be present — [user_child, device_tablet] is "a child's tablet", not
    # "any tablet". A device type on its own therefore never implies membership.
    # Tagging a device in AdGuard is all it takes to put it under control; explicit
    # `clients:` entries always win (a named device keeps its own group).
    match_tags: list[str] = Field(default_factory=list)
    baseline: Baseline = Field(default_factory=Baseline)
    default_blocked: list[str] = Field(default_factory=list)


class ClientConfig(BaseModel):
    name: str
    group: str
    ids: list[str] = Field(default_factory=list)   # IPs or MACs (AdGuard client ids)
    subject: Optional[str] = None
    # True when membership came from an AdGuard tag rather than a `clients:` entry.
    discovered: bool = False


class ServiceConfig(BaseModel):
    id: str                       # valid AdGuard blocked-service id
    name: str
    icon: str = "globe"
    groups: list[str] = Field(default_factory=list)
    # A label a rules-v2 outcome selector can name ("everything in the streaming
    # category"), so the set resolves at fire time instead of being frozen into a
    # list of actions that will silently miss the next service added here.
    category: Optional[str] = None


class SubjectContext(BaseModel):
    label: str
    effective_from: Optional[str] = None   # ISO date; date-driven profile rollover
    effective_to: Optional[str] = None


class SubjectConfig(BaseModel):
    id: str
    name: str
    contexts: list[SubjectContext] = Field(default_factory=list)


class SourceConfig(BaseModel):
    key: str                      # the map key in sources: (e.g. "atom")
    adapter: str                  # adapter package name under warden/adapters/
    display_name: str = ""
    enabled: bool = True
    schedule: Optional[str] = None            # cron expression
    subject: Optional[str] = None
    secrets: dict[str, str] = Field(default_factory=dict)   # logical -> ENV var name
    options: dict[str, Any] = Field(default_factory=dict)


class SignalDef(BaseModel):
    key: str
    type: SignalType = SignalType.bool
    source: Optional[str] = None
    subject: Optional[str] = None
    describe: str = ""


class AdGuardConfig(BaseModel):
    url: str = "http://10.7.11.29"


class QuickActionStep(BaseModel):
    """One flip inside a quick action.

    One of:
      * `service` (optionally narrowed to `groups`; default = every group that has it)
      * `group`   (that group's whole managed service list)
      * `host_service` + `running` (start/stop a real service — GLOBAL, everyone)
    """
    service: Optional[str] = None
    group: Optional[str] = None
    groups: list[str] = Field(default_factory=list)
    state: ServiceState = ServiceState.allowed
    host_service: Optional[str] = None
    running: Optional[bool] = None


class QuickActionConfig(BaseModel):
    """A one-tap preset shown on the Dashboard ("all streaming on, everywhere")."""
    id: str
    label: str
    description: str = ""
    icon: str = "zap"
    style: str = "default"                   # default | good | warn | danger
    steps: list[QuickActionStep] = Field(default_factory=list)
    # If set, Warden snapshots the affected switches first and restores them after
    # this many minutes — so a "movie night" unblock can't be left open overnight.
    revert_after_minutes: Optional[int] = None
    confirm: bool = False                    # ask before firing (for clamps/resets)


class HostConfig(BaseModel):
    """A machine Warden can run commands on over SSH (e.g. the NAS)."""
    name: str
    address: str
    port: int = 22
    user_env: str = ""              # env var holding the SSH username
    password_env: str = ""          # env var holding the SSH password
    known_hosts: bool = False       # False = don't verify (typical for a LAN NAS)


class ManagedServiceConfig(BaseModel):
    """A service on a host that Warden can start and stop.

    This is the escape hatch for things DNS filtering cannot touch — a media server on
    your own LAN is reachable by IP whatever the resolver says. Stopping the process is
    absolute, and correspondingly blunt: it affects EVERYONE, not one group, so it is
    deliberately modelled separately from the per-group service toggles.
    """
    id: str
    name: str
    host: str                       # HostConfig.name
    description: str = ""
    icon: str = "server"
    start: str                      # shell command to start it
    stop: str                       # shell command to stop it
    status: str = ""                # optional; prints something matched below
    status_running_match: str = "running"   # case-insensitive substring = "it's up"
    confirm: bool = True            # ask before stopping (it hits everyone)


class PracticeMirrorConfig(BaseModel):
    """Spot the ones that are back to front (2026-11-28): every other number is a grid
    of digits, a few of them reversed, and a few seconds to tap those. It takes turns
    with writing a number, and one found counts towards `daily_target` like one
    written."""
    enabled: bool = True
    seconds: float = 5              # from the grid appearing to the last one found
    min_cells: int = 10             # digits in a grid: somewhere between these two
    max_cells: int = 20
    max_reversed: int = 3           # one to this many of them are back to front


class PracticeConfig(BaseModel):
    """What the Numbers page asks for in a day.

    `daily_target` is the one number that says when the numbers are done; it reaches
    the rules as `practice.<subject>.numbers_done_today`, so the rule's English never
    has to repeat it and the two can't drift apart.
    """
    daily_target: int = 10
    # Luke's "check now" button (checknow.py). Before waking the rules waiting on his
    # work it re-collects these sources, so an Atom island finished five minutes ago
    # is seen now rather than at the next hourly poll. His numbers and his scanned
    # page need no entry: the numbers are live, and the scanner folder is always
    # looked at.
    check_refresh: list[str] = Field(default_factory=list)
    # One press per this many seconds; a press inside it gets the last answer back.
    check_cooldown_seconds: int = 120
    mirror: PracticeMirrorConfig = Field(default_factory=PracticeMirrorConfig)


class HandwritingTaskConfig(BaseModel):
    """What he is asked to write. `free` = anything he likes; `copy` = Warden sets a
    passage — the next one after each writing day that counted — and checks that what
    he wrote IS that passage, not just enough words."""
    kind: str = "free"                # free | copy
    passages: list[str] = Field(default_factory=list)
    # A text file of passages, one per paragraph, relative to config/. Read each time,
    # so a new passage needs no restart. Added to `passages` above.
    passages_file: str = ""
    # The two copy checks below decide only when `writing_decides` is on; otherwise
    # they are measured and shown to parents.
    # Copy mode: he must have written at least this share of the passage's words
    # (unreadable ones count — doing it is what counts)…
    copy_share: float = 0.8
    # …and at least this share of the passage must be recognisably there, in order.
    # Low on purpose: it is there to tell "copied the passage" from "wrote his name
    # thirty times", not to mark spelling or neatness.
    copy_match: float = 0.5
    # Who writes the passages. `file` = the list above, in turn. `model` = a new one for
    # each writing day, at that day's length, with a question about it; the list is
    # then its style guide, and the fallback when no model can be reached.
    writer: str = "file"              # file | model
    # model: passages start at `start_words` on `start_day` and grow by `grow_words`
    # for every writing day that counts from then on. No ceiling — the household's
    # call (2026-10-28) was to let them keep building. Before `start_day`, the list.
    start_day: Optional[date] = None
    start_words: int = 40
    grow_words: int = 1
    # model: a comprehension question under each passage, answered on the page under
    # his copy. Marked in code; it decides only when `question_decides` is on. The kind
    # of question takes turns (handwriting.QUESTION_KINDS): find it in the passage,
    # find a word that means…, find a word that means the opposite of…
    question: bool = True


class HandwritingSpotConfig(BaseModel):
    """Spot the mistakes (proofread.py): every day, a passage with capital-letter and
    punctuation mistakes put in, which he finds by tapping the words on his strip. On a
    writing day it is the passage he copies; on a day off, one just for spotting.
    `handwriting.<subject>.mistakes_spotted_today` says he has found them all."""
    # Mistakes in each passage — one of each it can carry of: a capital letter, an
    # apostrophe, a comma in a list, a full stop (proofread.GROUPS), then more. Always at
    # least one capital letter and one piece of punctuation, so never fewer than 2.
    mistakes: int = 4
    # Checks before Warden shades the sentence(s) still holding one he hasn't found, so
    # he can't get stuck behind a gate.
    hint_after: int = 3
    # "Another passage" is his to press any time. The first this many in a day are
    # written by the model; after that they come from the passages list, so pressing
    # it all afternoon can't run up a bill.
    new_per_day: int = 10


class HandwritingExtraConfig(BaseModel):
    """Extra credit (2026-11-16): while a timeout stands, a LONGER passage — about an
    A4 side — he can copy out for a day off it. It counts only if Warden can read
    back at least `legibility` of it (spelling forgiven); the daily page's rules are
    untouched. One passage at a time, fresh after each one that earns the day."""
    enabled: bool = True
    # How long the passage is: about an A4 side of a seven-year-old's writing.
    words: int = 200
    # The share of the passage Warden must read back for the page to earn the day.
    legibility: float = 0.95
    # What one page earns, in days off, and how many pages a day can earn it.
    days_off: int = 1
    per_day: int = 1


class HandwritingChallengeConfig(BaseModel):
    """The step after the mistakes (challenge.py): a different kind of English
    challenge each day — comprehension, a shuffled sentence, synonyms, antonyms,
    pronouns, odd one out, letter sequences, compound words — instead of compound
    words every time. Which kinds are in rotation is read off Atom: his weakest
    `areas` of them, by Atom's own score for the topics each one practises."""
    enabled: bool = False
    # How many kinds take turns: his weakest this many.
    areas: int = 6
    # Leave empty for all of them; or name the only kinds allowed (challenge.KINDS).
    kinds: list[str] = Field(default_factory=list)


class HandwritingQualityConfig(BaseModel):
    """How neatly the page is written (handwriting.PageGrader): five things — straight
    lines, letter size, word spacing, letter shapes, tidiness — each marked 0-4 from
    the scan, as a score out of 20 (held here as 0-1)."""
    enabled: bool = False
    # Whether it decides: a page under `minimum` doesn't count, and he is told the one
    # thing to work on. Off = graded and shown, and decides nothing.
    decides: bool = True
    # The bar. 0.5 = 10 out of 20 — the middle of his first twenty pages (2026-11-28).
    minimum: float = 0.5
    # Reads per page; the score is their mean. A model's eye wobbles by about a point
    # in twenty, and two reads halve the chance of that deciding a page.
    reads: int = 2


class TimeoutsConfig(BaseModel):
    """A timeout: one service taken away from one child for a run of days, as a
    punishment, with the day's work still expected (warden/timeouts.py).

    While it stands nothing can switch that service on for him — not a rule, not a
    hand-set switch, not a device unblock. And every evening it looks at whether the
    day's work was done; a day it wasn't adds a day to the timeout. "Done" is the
    work rule's own verdict — the same judgement that would have switched his screens
    on — so there is one definition of a day's work, not two.
    """
    work_rule: str = "seed-3"         # the rule whose true verdict means "the work is done"
    extend_at: str = "20:00"          # local; when each day of the timeout is judged
    extend_days: int = 1              # what a day without the work costs
    default_days: int = 5             # what the form offers


class HandwritingConfig(BaseModel):
    """The scanned handwriting page: where the scanner saves, and what counts.

    `inbox` is a folder Warden can read — a local path, or `smb://host/share/folder`
    with the share's account taken from the env vars named below. Empty = nothing is
    watched, and the page reads "no scanner folder set up".
    """
    subject: str = "luke"
    inbox: str = ""
    username_env: str = "SCAN_SHARE_USER"
    password_env: str = "SCAN_SHARE_PASS"
    poll_seconds: int = 30
    # A scanner writes a file in chunks; one that is still growing is half a page.
    settle_seconds: int = 20
    # Writing under the date for the page to count — so a page with only the date on
    # it is not "a page". Illegible words still count: doing it is what counts.
    min_words: int = 20
    # How far down the date may be and still be "at the top": lines of writing.
    date_within_lines: int = 2
    # A page this similar (0-1) to one that counted on an earlier day is the same page.
    repeat_similarity: float = 0.85
    # A page is needed at least every N days: 1 = every day, 2 = every other day (a
    # page today covers tomorrow too). `up_to_date` is the signal that says so.
    every_days: int = 1
    # Whether the WRITING decides as well as the date. On: the checks on what he wrote
    # (is it handwriting, enough of the passage, is it the passage, the same word over
    # and over, a repeat of an earlier page) can stop a page counting. Off: today's date
    # at the top is enough — the writing is still read and measured, and a parent sees
    # what those checks found, but they decide nothing.
    writing_decides: bool = True
    # Whether the answer to the passage's question decides too. Off: it is marked and
    # shown (to a parent, and to Luke once his page is in), and decides nothing.
    question_decides: bool = False
    task: HandwritingTaskConfig = Field(default_factory=HandwritingTaskConfig)
    spot: HandwritingSpotConfig = Field(default_factory=HandwritingSpotConfig)
    extra: HandwritingExtraConfig = Field(default_factory=HandwritingExtraConfig)
    challenge: HandwritingChallengeConfig = Field(default_factory=HandwritingChallengeConfig)
    quality: HandwritingQualityConfig = Field(default_factory=HandwritingQualityConfig)


class QueryLogConfig(BaseModel):
    """What the Attempts page watches for in AdGuard's query log, and for how long.

    Config rather than code because which services count as worth a parent's attention
    is a household decision. The groups are AdGuard's own catalogue groups; `cdn`,
    `hosting`, `privacy`, `software` and `shopping` are left out by default because
    their rules (every *.amazonaws.com, every Cloudflare name) match nearly every
    device all day long and would bury the handful of lookups that matter.
    Services Warden itself switches (`services:`) are always watched.
    """
    enabled: bool = True
    poll_seconds: int = 15            # AdGuard keeps ~1000 rows in memory; stay well inside it
    keep_days: int = 30               # how far back the page can look
    watch_groups: list[str] = Field(default_factory=lambda: [
        "streaming", "gaming", "social_network", "dating", "gambling", "ai", "messenger"])
    watch_services: list[str] = Field(default_factory=list)   # extra ids, any group
    ignore_services: list[str] = Field(default_factory=list)  # ids never recorded
    ignore_clients: list[str] = Field(default_factory=list)   # addresses never recorded
    # hostnames (fnmatch) never attributed to a service, on top of querylog.BACKGROUND_HOSTS
    ignore_hosts: list[str] = Field(default_factory=list)


class NetworkConfig(BaseModel):
    """Following devices as their addresses change (warden/devicewatch.py).

    AdGuard knows a device only by IP, and DHCP moves IPs: on 2026-10-22 the Samsung
    TV took the address AdGuard had for Luke's laptop, and from then on the TV got the
    kids' rules. With `leases_host` set, Warden reads the DHCP server's leases (and its
    ARP table) over SSH, knows each managed device by its MAC address, and rewrites
    AdGuard's addresses for it when they move — no static IPs needed. Without it,
    Warden can only warn.
    """
    leases_host: str = ""             # a `hosts:` entry (pfSense), read over SSH
    poll_seconds: int = 30            # one poll = how long a re-docked laptop goes unfollowed
    # A managed device with no DNS at any of its addresses for this long is reported
    # as gone quiet — usually it has moved to an address Warden doesn't know.
    silent_hours: int = 48
    # Hostnames too common to identify a device by (four phones here are "iphone").
    generic_hostnames: list[str] = Field(default_factory=lambda: [
        "iphone", "ipad", "android", "samsung", "localhost", "unknown", "espressif",
        "amazon", "echo", "google-home", "chromecast", "lg", "tv"])


class WardenConfig(BaseModel):
    adguard: AdGuardConfig = Field(default_factory=AdGuardConfig)
    groups: list[GroupConfig] = Field(default_factory=list)
    clients: list[ClientConfig] = Field(default_factory=list)
    services: list[ServiceConfig] = Field(default_factory=list)
    subjects: list[SubjectConfig] = Field(default_factory=list)
    sources: list[SourceConfig] = Field(default_factory=list)
    signals: list[SignalDef] = Field(default_factory=list)
    rules: list[str] = Field(default_factory=list)   # seed rules (plain English)
    quick_actions: list[QuickActionConfig] = Field(default_factory=list)
    hosts: list[HostConfig] = Field(default_factory=list)
    managed_services: list[ManagedServiceConfig] = Field(default_factory=list)
    # AdGuard clients Warden must never write, whatever their tags say — the Shield,
    # which the household wants always allowed (2026-11-04).
    unmanaged: list[str] = Field(default_factory=list)
    network: NetworkConfig = Field(default_factory=NetworkConfig)
    practice: PracticeConfig = Field(default_factory=PracticeConfig)
    handwriting: HandwritingConfig = Field(default_factory=HandwritingConfig)
    querylog: QueryLogConfig = Field(default_factory=QueryLogConfig)
    timeouts: TimeoutsConfig = Field(default_factory=TimeoutsConfig)

    # convenience lookups -----------------------------------------------------
    def group(self, name: str) -> Optional[GroupConfig]:
        return next((g for g in self.groups if g.name == name), None)

    def service(self, sid: str) -> Optional[ServiceConfig]:
        return next((s for s in self.services if s.id == sid), None)

    def subject(self, sid: str) -> Optional[SubjectConfig]:
        return next((s for s in self.subjects if s.id == sid), None)

    def source(self, key: str) -> Optional[SourceConfig]:
        return next((s for s in self.sources if s.key == key), None)

    def quick_action(self, aid: str) -> Optional[QuickActionConfig]:
        return next((q for q in self.quick_actions if q.id == aid), None)

    def host(self, name: str) -> Optional[HostConfig]:
        return next((h for h in self.hosts if h.name == name), None)

    def managed_service(self, sid: str) -> Optional[ManagedServiceConfig]:
        return next((m for m in self.managed_services if m.id == sid), None)

    def clients_in_group(self, group: str) -> list[ClientConfig]:
        return [c for c in self.clients if c.group == group]

    def services_for_group(self, group: str) -> list[ServiceConfig]:
        return [s for s in self.services if group in s.groups]


# ── exchange models (adapter output + signal bus) ────────────────────────────
class Attachment(BaseModel):
    kind: str = "file"
    url: Optional[str] = None
    mime: Optional[str] = None
    name: Optional[str] = None


class Item(BaseModel):
    """Normalised item from a source adapter (docs/sourceadapterCONTRACT.md §3)."""
    source_id: str
    account_id: str = "default"
    subject_ids: list[str] = Field(default_factory=list)
    external_id: str                              # STABLE, unique — drives dedupe
    kind: str = "other"                           # message|calendar_event|form|post|progress|other
    title: str = ""
    body_text: str = ""
    occurred_at: Optional[datetime] = None
    due_at: Optional[datetime] = None
    audience_tags: list[str] = Field(default_factory=list)
    url: Optional[str] = None
    attachments: list[Attachment] = Field(default_factory=list)
    raw: dict[str, Any] = Field(default_factory=dict)
    fetched_at: datetime = Field(default_factory=utcnow)


class Signal(BaseModel):
    """A single derived fact the rules engine can react to."""
    key: str
    value: Any                                    # bool | number | str
    type: SignalType = SignalType.bool
    source: Optional[str] = None
    subject: Optional[str] = None
    at: datetime = Field(default_factory=utcnow)
    meta: dict[str, Any] = Field(default_factory=dict)


# ── view models (what the API/UI render) ─────────────────────────────────────
class ServiceToggle(BaseModel):
    id: str
    name: str
    icon: str
    state: ServiceState
    # A group toggle summarises several devices, and the summary can lie: blocked
    # means ALL devices block, so one exempted device (a 4h Shield unblock) makes the
    # whole card read "allowed" while the living-room TV is still blocked. `mixed`
    # marks that split and `blocked_on` names the devices still blocking, so the UI
    # can show the truth instead of the average.
    mixed: bool = False
    blocked_on: list[str] = Field(default_factory=list)


class DeviceOverride(BaseModel):
    """The old whole-device exemption (until 2026-11-04). Only read once, at start-up,
    to turn any left in the database into per-service unblocks (overrides.py)."""
    client: str
    kind: str = "unblock"
    created_at: Optional[str] = None
    expires_at: Optional[str] = None      # None = forever (until cancelled)
    actor: str = "user"


class Timeout(BaseModel):
    """One service taken away from one child for a run of days (warden/timeouts.py).

    It stands on every local day before `until`; on `until` the service is his again
    (midnight, when everything is off anyway). `history` is every change to `until`
    and why — the extensions for days without the work, and a parent's own changes —
    so the length of it is never a mystery to anyone, him included.
    """
    id: str
    subject: str
    service: str
    groups: list[str] = Field(default_factory=list)   # the group switches it holds shut
    started_at: str = ""
    until: str = ""                       # local ISO date: the day it lifts
    days: int = 0                         # as first given
    reason: str = ""
    actor: str = "user"
    history: list[dict] = Field(default_factory=list)   # [{at, by, change, until, why}]
    checked_day: Optional[str] = None     # the last local day the evening check ran
    ended_at: Optional[str] = None
    ended_by: Optional[str] = None


class DeviceUnblock(BaseModel):
    """One service unblocked by hand on one device: "Disney+ on the Living Room TV".

    While it stands, group writes leave that service on that device alone. It ends
    at the next scheduled reset of its group (the 8pm switch-off), or at `expires_at`
    (the 2-hour option, or a 04:00 safety net), and the device then goes back in line
    with its group rather than being blocked outright.
    """
    client: str
    service: str
    created_at: Optional[str] = None
    expires_at: str = ""
    actor: str = "user"
    until: str = "reset"                  # reset | 2h — what the parent chose
    # the id of the timeout a parent opened this DESPITE (timeouts.py): the one
    # device the hold spares, for a while — "YouTube on the TV while Luke's out"
    despite: Optional[str] = None


class DeviceInfo(BaseModel):
    """A device as AdGuard knows it, annotated with what Warden makes of it."""
    name: str
    ids: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    group: Optional[str] = None            # None = Warden doesn't manage it
    discovered: bool = False               # joined its group by tag, not by config
    blocked_services: list[str] = Field(default_factory=list)
    managed_blocked: list[str] = Field(default_factory=list)   # of Warden's services
    managed_total: int = 0
    use_global_blocked_services: bool = False
    unblocks: list[DeviceUnblock] = Field(default_factory=list)
    unmanaged: bool = False                # named in config `unmanaged:` — left alone


class ClientState(BaseModel):
    name: str
    ids: list[str]
    group: str
    subject: Optional[str] = None
    blocked_services: list[str] = Field(default_factory=list)
    online: Optional[bool] = None
    exists_in_adguard: bool = True
    discovered: bool = False        # joined via AdGuard tag, not named in config


class GroupState(BaseModel):
    name: str
    tag: Optional[str] = None
    services: list[ServiceToggle] = Field(default_factory=list)
    clients: list[ClientState] = Field(default_factory=list)
    all_blocked: bool = False                     # every managed service blocked?


class AdGuardStatus(BaseModel):
    reachable: bool = False
    mode: str = "fake"                            # live | fake
    version: Optional[str] = None
    protection_enabled: Optional[bool] = None
    url: Optional[str] = None
    detail: str = ""


class StateSnapshot(BaseModel):
    """Everything the dashboard needs in one payload."""
    adguard: AdGuardStatus
    groups: list[GroupState] = Field(default_factory=list)
    updated_at: datetime = Field(default_factory=utcnow)


class AuditEntry(BaseModel):
    id: Optional[int] = None
    at: datetime = Field(default_factory=utcnow)
    actor: str = "system"                         # system | user | rule:<id> | source:<key> | llm
    action: str = ""                              # set_service | block_group | add_rule | source_run ...
    target: str = ""
    detail: str = ""
    ok: bool = True
    # Pointer to a bigger record this line summarises, e.g. "llm:42" — the full prompt
    # and reply of an LLM call, which the UI opens from the row rather than inlining.
    ref: str = ""


class LlmCall(BaseModel):
    """One exchange with the model, kept verbatim.

    Every rule Warden compiles, every dynamic rule it evaluates and every reminder it
    reads is a model's opinion acted on in someone's house, so "what exactly did you ask
    it, and what exactly did it say?" has to be answerable afterwards — from the Activity
    feed, without a debugger or a log file. Stored as sent: the system prompt, the user
    message and the reply text, un-summarised.
    """
    id: Optional[int] = None
    at: datetime = Field(default_factory=utcnow)
    purpose: str = ""                             # rule_compile | rule_eval:<id> | reminders | newsletter
    backend: str = ""                             # anthropic-api | claude-cli
    model: str = ""
    system: str = ""                              # system prompt, verbatim
    prompt: str = ""                              # user message, verbatim
    response: str = ""                            # reply text, verbatim ("" if the call failed)
    ok: bool = True
    ms: int = 0
    input_tokens: Optional[int] = None
    output_tokens: Optional[int] = None
    error: str = ""


class SourceRun(BaseModel):
    id: Optional[int] = None
    source: str
    started_at: datetime = Field(default_factory=utcnow)
    finished_at: Optional[datetime] = None
    ok: bool = False
    item_count: int = 0
    signal_count: int = 0
    detail: str = ""
    # Not a stored column — set only on the run object a live collection returns:
    # did the "state of play" actually move, or was this another identical poll?
    # SourceRegistry uses it to force a rule re-evaluation on genuinely new facts.
    state_changed: bool = False
