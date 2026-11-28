"""SQLite state store — rules (automations), signals, audit, LLM calls, source runs, items, cursors.

Single-file, dependency-free (stdlib sqlite3). Thread-safe via a write lock because
APScheduler fires jobs on worker threads while FastAPI runs on the event loop.
Pydantic models are stored as JSON text; timestamps as ISO-8601 strings.

FROZEN interface — bus.py, the engine, adapters registry and the API all call these.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from .models import (
    AuditEntry, DeviceOverride, LlmCall, Signal, SignalType, SourceRun, Item, utcnow,
)

# How many LLM exchanges to keep, and how much of each. A world-state prompt runs to
# tens of KB, so the log is trimmed on write rather than allowed to grow without bound —
# recent calls are what anyone actually asks about, and the audit line survives the
# trim even when the transcript behind it doesn't.
LLM_LOG_KEEP = 300
LLM_FIELD_CHARS = 200_000
# Fields an adapter re-stamps on every collection. They say when we looked, never what
# we found, so they are stripped before a state snapshot is compared with the last one.
_CLOCK_FIELDS = ("now", "collected_at", "fetched_at", "generated_at")


def _without_clocks(value):
    """Deep-copy `value` minus the run-stamp fields, for change detection only."""
    if isinstance(value, dict):
        return {k: _without_clocks(v) for k, v in value.items() if k not in _CLOCK_FIELDS}
    if isinstance(value, list):
        return [_without_clocks(v) for v in value]
    return value


_SCHEMA = """
CREATE TABLE IF NOT EXISTS signals_latest (
    key TEXT PRIMARY KEY,
    payload TEXT NOT NULL,
    updated_at TEXT
);
CREATE TABLE IF NOT EXISTS signal_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    key TEXT NOT NULL,
    payload TEXT NOT NULL,
    at TEXT
);
CREATE INDEX IF NOT EXISTS ix_sighist_key ON signal_history(key, id DESC);
CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT, actor TEXT, action TEXT, target TEXT, detail TEXT, ok INTEGER,
    ref TEXT
);
CREATE TABLE IF NOT EXISTS llm_calls (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT NOT NULL,
    purpose TEXT, backend TEXT, model TEXT,
    system TEXT, prompt TEXT, response TEXT,     -- exactly what was sent and received
    ok INTEGER NOT NULL DEFAULT 1,
    ms INTEGER, input_tokens INTEGER, output_tokens INTEGER,
    error TEXT
);
CREATE TABLE IF NOT EXISTS source_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT, started_at TEXT, finished_at TEXT,
    ok INTEGER, item_count INTEGER, signal_count INTEGER, detail TEXT
);
CREATE TABLE IF NOT EXISTS items (
    external_id TEXT PRIMARY KEY,
    source_id TEXT, payload TEXT, fetched_at TEXT
);
CREATE INDEX IF NOT EXISTS ix_items_source ON items(source_id, fetched_at DESC);
CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS state_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL, at TEXT, hash TEXT, payload TEXT
);
CREATE INDEX IF NOT EXISTS ix_statehist ON state_history(source, id DESC);
CREATE TABLE IF NOT EXISTS switch_pins (
    -- A parent's manual flip of one switch. While a pin is live the DYNAMIC rule
    -- evaluator may not change that switch; a SCHEDULED rule writing it applies and
    -- clears the pin (the nightly switchoff is the reset). expires_at is only the
    -- safety net for switches no schedule ever touches.
    group_name TEXT NOT NULL,
    service TEXT NOT NULL,
    state TEXT NOT NULL,          -- the state the parent chose
    actor TEXT DEFAULT 'user',
    created_at TEXT,
    expires_at TEXT,
    PRIMARY KEY (group_name, service)
);
CREATE TABLE IF NOT EXISTS overrides (
    -- The old whole-device exemption. Read once at start-up and converted into
    -- device_unblocks rows (overrides.py); nothing writes it any more.
    client TEXT PRIMARY KEY,
    kind TEXT NOT NULL DEFAULT 'unblock',
    created_at TEXT,
    expires_at TEXT,            -- NULL = no expiry ("forever", until cancelled)
    actor TEXT DEFAULT 'user'
);
CREATE TABLE IF NOT EXISTS device_unblocks (
    -- One service unblocked by hand on one device. Group writes leave it alone until
    -- the next scheduled reset of the device's group (or expires_at), when it is
    -- deleted and the device goes back in line with its group.
    client TEXT NOT NULL,
    service TEXT NOT NULL,
    created_at TEXT,
    expires_at TEXT NOT NULL,
    actor TEXT DEFAULT 'user',
    until TEXT DEFAULT 'reset',     -- reset | 2h: what the parent picked
    despite TEXT,                   -- a timeout's id: opened on this one device in spite of it
    PRIMARY KEY (client, service)
);
CREATE TABLE IF NOT EXISTS timeouts (
    -- One service taken away from one child for a run of days (warden/timeouts.py).
    -- It holds the named group switches shut on every local day before `until`, and
    -- each evening a day without the work moves `until` out by a day.
    id TEXT PRIMARY KEY,
    subject TEXT NOT NULL,
    service TEXT NOT NULL,
    groups TEXT NOT NULL,           -- JSON list of group names
    started_at TEXT NOT NULL,
    until TEXT NOT NULL,            -- local ISO date: the day it lifts
    days INTEGER NOT NULL,
    reason TEXT DEFAULT '',
    actor TEXT DEFAULT 'user',
    history TEXT NOT NULL,          -- JSON list [{at, by, change, until, why}]
    checked_day TEXT,               -- the last local day the evening check ran
    ended_at TEXT,
    ended_by TEXT
);
CREATE TABLE IF NOT EXISTS device_identity (
    -- What a managed device IS, beyond the IP AdGuard knows it by: its MAC
    -- address(es) from the DHCP leases, its hostname, and what its DNS looked like
    -- when Warden first bound it. devicewatch.py follows a device by these.
    client TEXT PRIMARY KEY,        -- the AdGuard client name
    macs TEXT,                      -- JSON list, lower-case aa:bb:...
    hostname TEXT,
    kind TEXT,                      -- querylog.looks_like at binding time
    bound_at TEXT,
    updated_at TEXT
);
CREATE TABLE IF NOT EXISTS device_ignored (
    -- Addresses / MACs a parent said to leave alone, so they drop off "to sort".
    key TEXT PRIMARY KEY,           -- mac:aa:bb:.. | ip:10.7.11.5
    note TEXT,
    actor TEXT,
    at TEXT
);
CREATE TABLE IF NOT EXISTS practice_attempts (
    -- One written number, with what was made of every digit in it. `day` is the
    -- LOCAL date, stored rather than derived: "how many did he get right today"
    -- is asked of this table constantly, and a UTC timestamp makes that question
    -- a timezone conversion per row instead of an index lookup.
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT NOT NULL,
    day TEXT NOT NULL,
    subject TEXT NOT NULL,
    number INTEGER NOT NULL,
    words TEXT NOT NULL,
    passed INTEGER NOT NULL,
    digits TEXT NOT NULL,       -- JSON: one DigitVerdict per box
    strokes TEXT,               -- JSON: what was actually drawn (trimmed, see below)
    ms INTEGER,
    judged_by TEXT,
    -- One row per CHECK, not per number: a nudged number is checked, found wanting,
    -- corrected and checked again, and both goes are worth keeping. `task_id` is what
    -- ties them into one number, so the day's tallies group by it rather than counting
    -- rows — otherwise a number he fixed would read as two numbers tried.
    task_id TEXT,
    try_no INTEGER NOT NULL DEFAULT 1,
    held_back INTEGER NOT NULL DEFAULT 0,  -- he was told the count, not which ones
    kind TEXT                   -- NULL = a number written | mirror = a grid of digits,
                                -- some back to front, to spot (`digits` = its cells)
);
CREATE INDEX IF NOT EXISTS ix_practice_day ON practice_attempts(subject, day);
CREATE INDEX IF NOT EXISTS ix_practice_at ON practice_attempts(subject, id DESC);
CREATE TABLE IF NOT EXISTS automations (
    -- The rules (docs/rules-rework-PLAN.md). `spec` is the whole Automation as JSON;
    -- the three decision records live in their own columns because each is written
    -- by a different call at a different moment, and overwriting one must not
    -- disturb the others. id/name/enabled are denormalised only so the list view
    -- doesn't have to parse every blob.
    id TEXT PRIMARY KEY,
    name TEXT,
    enabled INTEGER NOT NULL DEFAULT 1,
    spec TEXT NOT NULL,
    plan TEXT,                 -- JSON Plan     (trigger's decision)
    verdict TEXT,              -- JSON Verdict  (rule's decision)
    last_acted TEXT,           -- JSON {value, at} — the verdict we last acted on
    last_status TEXT,
    last_detail TEXT,
    last_evaluated_at TEXT,
    source TEXT DEFAULT 'user',
    created_at TEXT,
    updated_at TEXT
);
CREATE TABLE IF NOT EXISTS automation_evaluations (
    -- One firing, start to finish: which trigger, the guard, the verdict, the branch,
    -- what the outcome resolved to and what each action did. This is what makes "why
    -- didn't it fire?" answerable — every early exit is a row, not a silence.
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    automation_id TEXT NOT NULL,
    at TEXT NOT NULL,
    status TEXT,
    mode TEXT,
    applied INTEGER NOT NULL DEFAULT 0,
    record TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_autoeval ON automation_evaluations(automation_id, id DESC);
CREATE TABLE IF NOT EXISTS service_hits (
    -- One hour of one address looking up one service, read off AdGuard's query log
    -- (warden/querylog.py). Warden keeps its own tally because AdGuard's log is not a
    -- record anyone can rely on: it lives in a 1000-row memory buffer, and when the
    -- disk under it filled (Sep 2026) every flush threw a buffer's worth away.
    -- Counted in DNS lookups, not views — one app opening is several lookups.
    hour TEXT NOT NULL,          -- UTC top of the hour, ISO (compares lexically)
    client TEXT NOT NULL,        -- the address AdGuard saw
    service TEXT NOT NULL,       -- AdGuard blocked-service id (youtube, tiktok, ...)
    allowed INTEGER NOT NULL DEFAULT 0,
    blocked INTEGER NOT NULL DEFAULT 0,    -- by a service block, user rule, parental
    tracker INTEGER NOT NULL DEFAULT 0,    -- by an ad/tracker list: NOT the service blocked
    restricted INTEGER NOT NULL DEFAULT 0, -- answered with the safe-search variant
    first_seen TEXT,
    last_seen TEXT,
    domains TEXT,                -- JSON {hostname: lookups}, top few only
    name TEXT,                   -- what the address was called when it was seen
    PRIMARY KEY (hour, client, service)
);
CREATE INDEX IF NOT EXISTS ix_hits_hour ON service_hits(hour);
CREATE TABLE IF NOT EXISTS lookup_devices (
    -- Every address that has asked AdGuard anything, whatever it asked: the "what is
    -- actually on this network" list AdGuard itself never gives. `hints` counts the
    -- telltale lookups (a Samsung TV phones samsungcloudsolution.com, an Echo phones
    -- amazonalexa.com) so an unnamed address can at least say what it looks like.
    client TEXT PRIMARY KEY,
    name TEXT,
    name_source TEXT,            -- client | DHCP | rDNS | ARP | etc/hosts | ip
    first_seen TEXT,
    last_seen TEXT,
    lookups INTEGER NOT NULL DEFAULT 0,
    hints TEXT                   -- JSON {label: lookups}
);
CREATE TABLE IF NOT EXISTS handwriting_pages (
    -- One file the scanner left in the inbox, and what was made of it. `day` is the
    -- LOCAL date Warden first saw the file — not the file's own timestamp, because a
    -- scanner's clock is whatever someone last set it to.
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    subject TEXT NOT NULL,
    day TEXT NOT NULL,
    seen_at TEXT NOT NULL,
    file TEXT NOT NULL,          -- path inside the inbox
    file_size INTEGER,
    file_mtime INTEGER,          -- with file + size: "have I looked at this one?"
    sha256 TEXT,
    status TEXT NOT NULL,        -- see handwriting.STATUSES
    problem TEXT,                -- one line, written for the child
    detail TEXT,                 -- the why, for a parent (a read failure, a note)
    decided_by TEXT,             -- warden | user:<name>
    decided_at TEXT,
    reading TEXT,                -- JSON: what the model read, verbatim after parsing
    words INTEGER,
    legibility REAL,             -- 0-1, recorded and never a gate
    passage TEXT,                -- copy mode: what he was asked to copy that day
    pages INTEGER,               -- pages in the file; only the first is read
    reads INTEGER NOT NULL DEFAULT 0,
    llm_ref TEXT,
    task TEXT,                   -- JSON: the passage's number, who wrote it, its question
    answer_mark TEXT,            -- right | not_right | missing; NULL = no question
    kind TEXT,                   -- page (the daily one) | extra (the A4 page for a day off)
    credit TEXT,                 -- extra: the timeout id(s) it earned a day off, else NULL
    quality REAL,                -- 0-1: how neatly it is written (handwriting.grade_of)
    grading TEXT                 -- JSON: the neatness readings behind `quality`
);
CREATE INDEX IF NOT EXISTS ix_handwriting_day ON handwriting_pages(subject, day);
CREATE INDEX IF NOT EXISTS ix_handwriting_file ON handwriting_pages(file, file_size, file_mtime);
CREATE INDEX IF NOT EXISTS ix_handwriting_sha ON handwriting_pages(sha256);
"""

# How many hostnames a service_hits row remembers. The page shows the top one or two;
# the long tail of CDN shards (rr3---sn-a5mekn6d.googlevideo.com) is noise.
HIT_DOMAINS_KEEP = 8

# Evaluations are small but constant, and only the recent ones are ever read.
AUTOMATION_EVAL_KEEP = 500

# Attempts are cheap rows but the strokes behind them are not, and their value decays
# fast: the last few hundred are worth keeping to look at how a 7 is coming along, the
# ones from March are not. Counts are what the tallies and the signals read, so the
# rows themselves stay and only the drawings are dropped.
PRACTICE_KEEP_STROKES = 400


class DB:
    def __init__(self, path: str = "warden.db") -> None:
        self.path = path
        Path(path).parent.mkdir(parents=True, exist_ok=True) if Path(path).parent != Path("") else None
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        with self._lock:
            self._conn.executescript(_SCHEMA)
            self._migrate()
            self._conn.commit()

    def _migrate(self) -> None:
        """Add columns that CREATE TABLE IF NOT EXISTS won't add to an existing db.

        Cheap and idempotent: read the current columns, ALTER in whatever's missing.
        Without this, an upgrade over a pre-existing warden.db fails at query time
        rather than at startup, which is a much worse place to find out.
        """
        wanted = {
            "audit": [("ref", "TEXT")],
            "practice_attempts": [("task_id", "TEXT"),
                                  ("try_no", "INTEGER NOT NULL DEFAULT 1"),
                                  ("held_back", "INTEGER NOT NULL DEFAULT 0"),
                                  ("kind", "TEXT")],
            "handwriting_pages": [("task", "TEXT"), ("answer_mark", "TEXT"),
                                  ("kind", "TEXT"), ("credit", "TEXT"),
                                  ("quality", "REAL"), ("grading", "TEXT")],
            "device_unblocks": [("despite", "TEXT")],
        }
        for table, cols in wanted.items():
            try:
                have = {r["name"] for r in
                        self._conn.execute(f"PRAGMA table_info({table})").fetchall()}
            except sqlite3.Error:
                continue
            for name, decl in cols:
                if name not in have:
                    self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")

    @staticmethod
    def _col(row: sqlite3.Row, name: str) -> Optional[str]:
        """Tolerate a row from a db that predates a column (belt-and-braces to _migrate)."""
        try:
            return row[name]
        except (IndexError, KeyError):
            return None

    # ── rules (stored as "automations": trigger → rule → outcome) ───────────────────────────────────────────────
    # The spec and the three decision records are stored apart on purpose: the trigger,
    # the rule and the outcome are decided by different calls at different moments, and
    # writing one must never clobber another's latest answer.
    def upsert_automation(self, auto) -> None:
        now = utcnow().isoformat()
        auto.created_at = auto.created_at or now
        auto.updated_at = now
        spec = auto.model_dump(mode="json", exclude={
            "plan", "verdict", "last_acted_value", "last_acted_at",
            "last_status", "last_detail", "last_evaluated_at"})
        last_acted = None
        if auto.last_acted_value is not None:
            last_acted = json.dumps({
                "value": auto.last_acted_value,
                "at": auto.last_acted_at.isoformat() if auto.last_acted_at else None})
        with self._lock:
            self._conn.execute(
                """INSERT INTO automations
                       (id,name,enabled,spec,plan,verdict,last_acted,last_status,
                        last_detail,last_evaluated_at,source,created_at,updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(id) DO UPDATE SET
                       name=excluded.name, enabled=excluded.enabled,
                       spec=excluded.spec, plan=excluded.plan,
                       verdict=excluded.verdict, last_acted=excluded.last_acted,
                       last_status=excluded.last_status,
                       last_detail=excluded.last_detail,
                       last_evaluated_at=excluded.last_evaluated_at,
                       source=excluded.source, updated_at=excluded.updated_at""",
                (auto.id, auto.name, int(auto.enabled), json.dumps(spec),
                 auto.plan.model_dump_json() if auto.plan else None,
                 auto.verdict.model_dump_json() if auto.verdict else None,
                 last_acted, auto.last_status, auto.last_detail,
                 auto.last_evaluated_at.isoformat() if auto.last_evaluated_at else None,
                 auto.source, auto.created_at, auto.updated_at),
            )
            self._conn.commit()

    def _row_to_automation(self, row: sqlite3.Row):
        from .rules.v2.spec import Automation, Plan, Verdict
        auto = Automation.model_validate_json(row["spec"])
        if row["plan"]:
            auto.plan = Plan.model_validate_json(row["plan"])
        if row["verdict"]:
            auto.verdict = Verdict.model_validate_json(row["verdict"])
        if row["last_acted"]:
            try:
                blob = json.loads(row["last_acted"])
                auto.last_acted_value = blob.get("value")
                if blob.get("at"):
                    auto.last_acted_at = datetime.fromisoformat(blob["at"])
            except (ValueError, TypeError):
                pass
        auto.last_status = row["last_status"] or ""
        auto.last_detail = row["last_detail"] or ""
        if row["last_evaluated_at"]:
            try:
                auto.last_evaluated_at = datetime.fromisoformat(row["last_evaluated_at"])
            except ValueError:
                pass
        return auto

    def get_automation(self, aid: str):
        row = self._conn.execute("SELECT * FROM automations WHERE id=?", (aid,)).fetchone()
        return self._row_to_automation(row) if row else None

    def list_automations(self) -> list:
        rows = self._conn.execute(
            "SELECT * FROM automations ORDER BY created_at, id").fetchall()
        out = []
        for r in rows:
            try:
                out.append(self._row_to_automation(r))
            except Exception:            # one unreadable spec must not hide the rest
                continue
        return out

    def delete_automation(self, aid: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM automations WHERE id=?", (aid,))
            self._conn.execute("DELETE FROM automation_evaluations WHERE automation_id=?",
                               (aid,))
            self._conn.commit()

    def add_automation_evaluation(self, ev) -> int:
        with self._lock:
            cur = self._conn.execute(
                """INSERT INTO automation_evaluations
                       (automation_id,at,status,mode,applied,record)
                   VALUES (?,?,?,?,?,?)""",
                (ev.automation_id, ev.at.isoformat(), ev.status, ev.mode,
                 int(ev.applied), ev.model_dump_json()),
            )
            self._conn.execute(
                "DELETE FROM automation_evaluations WHERE id <= "
                "(SELECT MAX(id) - ? FROM automation_evaluations)",
                (AUTOMATION_EVAL_KEEP,))
            self._conn.commit()
            return int(cur.lastrowid or 0)

    def automation_evaluations(self, aid: Optional[str] = None, limit: int = 25) -> list:
        from .rules.v2.spec import Evaluation
        if aid:
            rows = self._conn.execute(
                "SELECT record FROM automation_evaluations WHERE automation_id=? "
                "ORDER BY id DESC LIMIT ?", (aid, limit)).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT record FROM automation_evaluations ORDER BY id DESC LIMIT ?",
                (limit,)).fetchall()
        out = []
        for r in rows:
            try:
                out.append(Evaluation.model_validate_json(r["record"]))
            except Exception:
                continue
        return out

    # ── signals ──────────────────────────────────────────────────────────────
    def record_signal(self, s: Signal) -> None:
        payload = s.model_dump_json()
        at = s.at.isoformat()
        with self._lock:
            self._conn.execute(
                """INSERT INTO signals_latest (key,payload,updated_at) VALUES (?,?,?)
                   ON CONFLICT(key) DO UPDATE SET payload=excluded.payload,
                       updated_at=excluded.updated_at""",
                (s.key, payload, at),
            )
            self._conn.execute(
                "INSERT INTO signal_history (key,payload,at) VALUES (?,?,?)",
                (s.key, payload, at),
            )
            self._conn.commit()

    def forget_signal(self, key: str) -> None:
        """Drop a signal from the latest table (its history stays). For keys nothing
        publishes any more — otherwise the bus reloads them on every start and a rule
        keeps reading a fact frozen on the day its publisher was retired."""
        with self._lock:
            self._conn.execute("DELETE FROM signals_latest WHERE key=?", (key,))
            self._conn.commit()

    def latest_signals(self) -> list[Signal]:
        rows = self._conn.execute("SELECT payload FROM signals_latest").fetchall()
        return [Signal.model_validate_json(r["payload"]) for r in rows]

    def signal_history(self, key: str, limit: int = 50) -> list[Signal]:
        rows = self._conn.execute(
            "SELECT payload FROM signal_history WHERE key=? ORDER BY id DESC LIMIT ?",
            (key, limit),
        ).fetchall()
        return [Signal.model_validate_json(r["payload"]) for r in rows]

    # ── audit ────────────────────────────────────────────────────────────────
    def add_audit(self, e: AuditEntry) -> int:
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO audit (at,actor,action,target,detail,ok,ref) VALUES (?,?,?,?,?,?,?)",
                (e.at.isoformat(), e.actor, e.action, e.target, e.detail, int(e.ok), e.ref),
            )
            self._conn.commit()
            return cur.lastrowid

    def list_audit(self, limit: int = 100) -> list[AuditEntry]:
        rows = self._conn.execute(
            "SELECT * FROM audit ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
        return [
            AuditEntry(id=r["id"], at=r["at"], actor=r["actor"], action=r["action"],
                       target=r["target"], detail=r["detail"], ok=bool(r["ok"]),
                       ref=(r["ref"] if "ref" in r.keys() else "") or "")
            for r in rows
        ]

    # ── LLM calls (the exact prompt + reply behind an "llm_call" audit line) ──
    def add_llm_call(self, c: LlmCall) -> int:
        """Store one exchange and trim the log to the last LLM_LOG_KEEP.

        Truncation is marked in the text itself rather than done silently: a reader has
        to be able to tell "this is all of it" from "this is the start of it".
        """
        def clip(s: str) -> str:
            s = s or ""
            return s if len(s) <= LLM_FIELD_CHARS else (
                s[:LLM_FIELD_CHARS] + f"\n\n… [truncated: {len(s)} characters in total]")

        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO llm_calls (at,purpose,backend,model,system,prompt,response,"
                "ok,ms,input_tokens,output_tokens,error) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (c.at.isoformat(), c.purpose, c.backend, c.model, clip(c.system),
                 clip(c.prompt), clip(c.response), int(c.ok), c.ms,
                 c.input_tokens, c.output_tokens, c.error),
            )
            self._conn.execute(
                "DELETE FROM llm_calls WHERE id <= (SELECT MAX(id) FROM llm_calls) - ?",
                (LLM_LOG_KEEP,))
            self._conn.commit()
            return cur.lastrowid

    def get_llm_call(self, call_id: int) -> Optional[LlmCall]:
        r = self._conn.execute("SELECT * FROM llm_calls WHERE id=?", (call_id,)).fetchone()
        return self._llm_row(r) if r else None

    def list_llm_calls(self, limit: int = 50) -> list[LlmCall]:
        """Newest first, WITHOUT the bodies — a listing, not a transcript dump."""
        rows = self._conn.execute(
            "SELECT id,at,purpose,backend,model,ok,ms,input_tokens,output_tokens,error,"
            "length(system) AS sys_len, length(prompt) AS prompt_len,"
            "length(response) AS resp_len FROM llm_calls ORDER BY id DESC LIMIT ?",
            (limit,)).fetchall()
        return [LlmCall(id=r["id"], at=r["at"], purpose=r["purpose"] or "",
                        backend=r["backend"] or "", model=r["model"] or "",
                        ok=bool(r["ok"]), ms=r["ms"] or 0,
                        input_tokens=r["input_tokens"], output_tokens=r["output_tokens"],
                        error=r["error"] or "",
                        system=f"[{r['sys_len'] or 0} characters]",
                        prompt=f"[{r['prompt_len'] or 0} characters]",
                        response=f"[{r['resp_len'] or 0} characters]")
                for r in rows]

    @staticmethod
    def _llm_row(r) -> LlmCall:
        return LlmCall(id=r["id"], at=r["at"], purpose=r["purpose"] or "",
                       backend=r["backend"] or "", model=r["model"] or "",
                       system=r["system"] or "", prompt=r["prompt"] or "",
                       response=r["response"] or "", ok=bool(r["ok"]), ms=r["ms"] or 0,
                       input_tokens=r["input_tokens"], output_tokens=r["output_tokens"],
                       error=r["error"] or "")

    # ── source runs ──────────────────────────────────────────────────────────
    def start_run(self, source: str) -> int:
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO source_runs (source,started_at,ok,item_count,signal_count) VALUES (?,?,0,0,0)",
                (source, utcnow().isoformat()),
            )
            self._conn.commit()
            return cur.lastrowid

    def finish_run(self, run_id: int, ok: bool, item_count: int, signal_count: int, detail: str) -> None:
        with self._lock:
            self._conn.execute(
                """UPDATE source_runs SET finished_at=?, ok=?, item_count=?,
                       signal_count=?, detail=? WHERE id=?""",
                (utcnow().isoformat(), int(ok), item_count, signal_count, detail, run_id),
            )
            self._conn.commit()

    def list_runs(self, source: Optional[str] = None, limit: int = 50) -> list[SourceRun]:
        if source:
            rows = self._conn.execute(
                "SELECT * FROM source_runs WHERE source=? ORDER BY id DESC LIMIT ?",
                (source, limit)).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM source_runs ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [
            SourceRun(id=r["id"], source=r["source"], started_at=r["started_at"],
                      finished_at=r["finished_at"], ok=bool(r["ok"]),
                      item_count=r["item_count"], signal_count=r["signal_count"],
                      detail=r["detail"] or "")
            for r in rows
        ]

    # ── items ────────────────────────────────────────────────────────────────
    def save_items(self, items: list[Item]) -> int:
        new = 0
        with self._lock:
            for it in items:
                cur = self._conn.execute(
                    "INSERT OR IGNORE INTO items (external_id,source_id,payload,fetched_at) VALUES (?,?,?,?)",
                    (it.external_id, it.source_id, it.model_dump_json(), it.fetched_at.isoformat()),
                )
                new += cur.rowcount
            self._conn.commit()
        return new

    def recent_items(self, source: Optional[str] = None, limit: int = 50) -> list[Item]:
        if source:
            rows = self._conn.execute(
                "SELECT payload FROM items WHERE source_id=? ORDER BY fetched_at DESC LIMIT ?",
                (source, limit)).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT payload FROM items ORDER BY fetched_at DESC LIMIT ?", (limit,)).fetchall()
        return [Item.model_validate_json(r["payload"]) for r in rows]

    # ── state history (progress over time; append only when it changes) ──────
    def record_state_snapshot(self, source: str, state: dict) -> bool:
        """Append a source's 'state of play' iff it differs from the last stored one.

        "Differs" means the FACTS moved, so every clock field is stripped before
        hashing, at any depth — an adapter stamps `now` at the top and `collected_at`
        inside data_quality, and with those in the hash every poll looked like a change
        (an hour of identical Atom data archived 15 times a day). The return value is
        load-bearing beyond the archive: SourceRegistry uses it to decide whether new
        data is worth waking a sleeping rule for, and "always changed" is the same as
        "never changed" for that purpose.
        """
        h = hashlib.sha1(json.dumps(_without_clocks(state), sort_keys=True,
                                    default=str).encode("utf-8")).hexdigest()
        with self._lock:
            row = self._conn.execute(
                "SELECT hash FROM state_history WHERE source=? ORDER BY id DESC LIMIT 1",
                (source,)).fetchone()
            if row and row["hash"] == h:
                return False
            self._conn.execute(
                "INSERT INTO state_history (source,at,hash,payload) VALUES (?,?,?,?)",
                (source, utcnow().isoformat(), h, json.dumps(state, default=str)))
            self._conn.commit()
            return True

    def latest_state_hash(self, source: str) -> Optional[str]:
        """The hash of this source's last archived state of play.

        The same hash `record_state_snapshot` compares on, so it moves exactly when the
        FACTS move and not when a poll merely re-stamps its clock. Rules v2 uses it as
        the cache key for a verdict: while it is unchanged, a verdict that depended on
        this source cannot have gone stale.
        """
        row = self._conn.execute(
            "SELECT hash FROM state_history WHERE source=? ORDER BY id DESC LIMIT 1",
            (source,)).fetchone()
        return row["hash"] if row else None

    def state_history(self, source: str, limit: int = 200) -> list[dict]:
        rows = self._conn.execute(
            "SELECT at, payload FROM state_history WHERE source=? ORDER BY id DESC LIMIT ?",
            (source, limit)).fetchall()
        return [{"at": r["at"], "state": json.loads(r["payload"])} for r in rows]

    # ── kv (cursors, misc) ───────────────────────────────────────────────────
    # ── device overrides ─────────────────────────────────────────────────────
    # An override exempts ONE device from Warden's group writes until it expires,
    # so a scheduled rule can't silently undo a parent's manual unblock.
    def upsert_override(self, o: DeviceOverride) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO overrides (client, kind, created_at, expires_at, actor) "
                "VALUES (?,?,?,?,?) ON CONFLICT(client) DO UPDATE SET "
                "kind=excluded.kind, created_at=excluded.created_at, "
                "expires_at=excluded.expires_at, actor=excluded.actor",
                (o.client, o.kind, o.created_at, o.expires_at, o.actor),
            )
            self._conn.commit()

    def list_overrides(self) -> list[DeviceOverride]:
        rows = self._conn.execute("SELECT * FROM overrides ORDER BY client").fetchall()
        return [DeviceOverride(**dict(r)) for r in rows]

    def get_override(self, client: str) -> Optional[DeviceOverride]:
        r = self._conn.execute("SELECT * FROM overrides WHERE client=?", (client,)).fetchone()
        return DeviceOverride(**dict(r)) if r else None

    def delete_override(self, client: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM overrides WHERE client=?", (client,))
            self._conn.commit()

    def expired_overrides(self, now_iso: str) -> list[DeviceOverride]:
        """Overrides whose time is up. NULL expires_at ('forever') never qualifies."""
        rows = self._conn.execute(
            "SELECT * FROM overrides WHERE expires_at IS NOT NULL AND expires_at <= ?",
            (now_iso,),
        ).fetchall()
        return [DeviceOverride(**dict(r)) for r in rows]

    # ── switch pins (manual flips that outrank the dynamic evaluator) ────────
    def pin_switch(self, group: str, service: str, state: str, actor: str,
                   expires_at: str) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO switch_pins (group_name,service,state,actor,created_at,expires_at) "
                "VALUES (?,?,?,?,?,?) ON CONFLICT(group_name,service) DO UPDATE SET "
                "state=excluded.state, actor=excluded.actor, "
                "created_at=excluded.created_at, expires_at=excluded.expires_at",
                (group, service, state, actor, utcnow().isoformat(), expires_at))
            self._conn.commit()

    def active_pins(self, now_iso: str) -> dict[tuple[str, str], dict]:
        """Live pins as {(group, service): row}. Expired rows are pruned as a side
        effect so the table cannot accumulate stale holds."""
        with self._lock:
            self._conn.execute("DELETE FROM switch_pins WHERE expires_at <= ?", (now_iso,))
            self._conn.commit()
            rows = self._conn.execute("SELECT * FROM switch_pins").fetchall()
        return {(r["group_name"], r["service"]): dict(r) for r in rows}

    def clear_pins(self, switches: list[tuple[str, str]]) -> int:
        """Remove pins for these (group, service) pairs; returns how many existed."""
        if not switches:
            return 0
        n = 0
        with self._lock:
            for g, svc in switches:
                cur = self._conn.execute(
                    "DELETE FROM switch_pins WHERE group_name=? AND service=?", (g, svc))
                n += cur.rowcount
            self._conn.commit()
        return n

    def clear_all_pins(self) -> list[dict]:
        """Every hold, removed. Returns what there was (for the audit line)."""
        with self._lock:
            rows = [dict(r) for r in self._conn.execute("SELECT * FROM switch_pins")]
            self._conn.execute("DELETE FROM switch_pins")
            self._conn.commit()
        return rows

    # ── per-service device unblocks (overrides.py) ───────────────────────────
    def add_unblock(self, u) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO device_unblocks (client,service,created_at,expires_at,actor,until,"
                "despite) VALUES (?,?,?,?,?,?,?) ON CONFLICT(client,service) DO UPDATE SET "
                "created_at=excluded.created_at, expires_at=excluded.expires_at, "
                "actor=excluded.actor, until=excluded.until, despite=excluded.despite",
                (u.client, u.service, u.created_at, u.expires_at, u.actor, u.until,
                 getattr(u, "despite", None)))
            self._conn.commit()

    def list_unblocks(self) -> list:
        from .models import DeviceUnblock
        rows = self._conn.execute(
            "SELECT * FROM device_unblocks ORDER BY client, service").fetchall()
        return [DeviceUnblock(**dict(r)) for r in rows]

    def live_unblocks(self, now_iso: str, despite_only: bool = False) -> dict[str, set[str]]:
        """{client: {service, ...}} for unblocks still standing — what group writes skip.
        `despite_only`: just the ones a parent made in spite of a timeout — the devices
        the hold spares (AdGuardService.spared)."""
        out: dict[str, set[str]] = {}
        sql = "SELECT client, service FROM device_unblocks WHERE expires_at > ?"
        if despite_only:
            sql += " AND despite IS NOT NULL"
        for r in self._conn.execute(sql, (now_iso,)):
            out.setdefault(r["client"], set()).add(r["service"])
        return out

    def expired_unblocks(self, now_iso: str) -> list:
        from .models import DeviceUnblock
        rows = self._conn.execute(
            "SELECT * FROM device_unblocks WHERE expires_at <= ?", (now_iso,)).fetchall()
        return [DeviceUnblock(**dict(r)) for r in rows]

    def delete_unblocks(self, client: Optional[str] = None,
                        services: Optional[list[str]] = None) -> list:
        """Remove unblocks — all of them, one device's, or some of its services.
        Returns the rows removed."""
        from .models import DeviceUnblock
        where, args = [], []
        if client is not None:
            where.append("client=?")
            args.append(client)
        if services is not None:
            if not services:
                return []
            where.append(f"service IN ({','.join('?' for _ in services)})")
            args.extend(services)
        clause = (" WHERE " + " AND ".join(where)) if where else ""
        with self._lock:
            rows = [DeviceUnblock(**dict(r)) for r in self._conn.execute(
                f"SELECT * FROM device_unblocks{clause}", args)]
            self._conn.execute(f"DELETE FROM device_unblocks{clause}", args)
            self._conn.commit()
        return rows

    # ── timeouts (timeouts.py) ───────────────────────────────────────────────
    def _timeout_row(self, r) -> "Timeout":
        from .models import Timeout
        d = dict(r)
        d["groups"] = json.loads(d.get("groups") or "[]")
        d["history"] = json.loads(d.get("history") or "[]")
        return Timeout(**d)

    def save_timeout(self, t) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO timeouts (id,subject,service,groups,started_at,until,days,"
                "reason,actor,history,checked_day,ended_at,ended_by) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET "
                "until=excluded.until, days=excluded.days, reason=excluded.reason, "
                "history=excluded.history, checked_day=excluded.checked_day, "
                "ended_at=excluded.ended_at, ended_by=excluded.ended_by",
                (t.id, t.subject, t.service, json.dumps(t.groups), t.started_at, t.until,
                 int(t.days), t.reason, t.actor, json.dumps(t.history), t.checked_day,
                 t.ended_at, t.ended_by))
            self._conn.commit()

    def get_timeout(self, tid: str):
        r = self._conn.execute("SELECT * FROM timeouts WHERE id=?", (tid,)).fetchone()
        return self._timeout_row(r) if r else None

    def live_timeouts(self) -> list:
        """Every timeout not yet ended, oldest first. Whether one still STANDS on a
        given day (`until` not reached) is the service's call, not the table's."""
        rows = self._conn.execute(
            "SELECT * FROM timeouts WHERE ended_at IS NULL ORDER BY started_at").fetchall()
        return [self._timeout_row(r) for r in rows]

    def recent_timeouts(self, since_iso: str) -> list:
        """Ended ones too, for the record: anything started or ended since."""
        rows = self._conn.execute(
            "SELECT * FROM timeouts WHERE ended_at IS NULL OR ended_at >= ? "
            "ORDER BY started_at DESC", (since_iso,)).fetchall()
        return [self._timeout_row(r) for r in rows]

    # ── device identity (devicewatch.py) ─────────────────────────────────────
    def get_identity(self, client: str) -> Optional[dict]:
        r = self._conn.execute("SELECT * FROM device_identity WHERE client=?",
                               (client,)).fetchone()
        return self._identity_row(r) if r else None

    def list_identities(self) -> dict[str, dict]:
        return {r["client"]: self._identity_row(r)
                for r in self._conn.execute("SELECT * FROM device_identity")}

    @staticmethod
    def _identity_row(r) -> dict:
        d = dict(r)
        d["macs"] = json.loads(d.get("macs") or "[]")
        return d

    def set_identity(self, client: str, *, macs: list[str], hostname: Optional[str],
                     kind: Optional[str]) -> None:
        now = utcnow().isoformat()
        with self._lock:
            self._conn.execute(
                "INSERT INTO device_identity (client,macs,hostname,kind,bound_at,updated_at) "
                "VALUES (?,?,?,?,?,?) ON CONFLICT(client) DO UPDATE SET macs=excluded.macs, "
                "hostname=excluded.hostname, kind=excluded.kind, updated_at=excluded.updated_at",
                (client, json.dumps(sorted(set(macs))), hostname, kind, now, now))
            self._conn.commit()

    def delete_identity(self, client: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM device_identity WHERE client=?", (client,))
            self._conn.commit()

    # ── addresses a parent said to leave alone ───────────────────────────────
    def ignore_device(self, key: str, note: str, actor: str) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO device_ignored (key,note,actor,at) VALUES (?,?,?,?) "
                "ON CONFLICT(key) DO UPDATE SET note=excluded.note, actor=excluded.actor, "
                "at=excluded.at", (key, note, actor, utcnow().isoformat()))
            self._conn.commit()

    def unignore_device(self, key: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM device_ignored WHERE key=?", (key,))
            self._conn.commit()

    def ignored_devices(self) -> dict[str, dict]:
        return {r["key"]: dict(r) for r in self._conn.execute("SELECT * FROM device_ignored")}

    def automation_results_since(self, since_iso: str) -> list:
        """Real (not dry) firings since `since_iso`, oldest first — what Reset replays."""
        from .rules.v2.spec import Evaluation
        rows = self._conn.execute(
            "SELECT record FROM automation_evaluations WHERE at >= ? AND mode='on' "
            "ORDER BY id", (since_iso,)).fetchall()
        out = []
        for r in rows:
            try:
                out.append(Evaluation.model_validate_json(r["record"]))
            except Exception:
                continue
        return out

    def active_override_names(self, now_iso: str) -> set[str]:
        rows = self._conn.execute(
            "SELECT client FROM overrides WHERE expires_at IS NULL OR expires_at > ?",
            (now_iso,),
        ).fetchall()
        return {r["client"] for r in rows}

    def get_kv(self, k: str) -> Optional[str]:
        row = self._conn.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
        return row["v"] if row else None

    def set_kv(self, k: str, v: str) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO kv (k,v) VALUES (?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                (k, v))
            self._conn.commit()

    def del_kv(self, k: str) -> bool:
        """Forget a key. Returns whether there was one — used to drop a weekly target
        override so the source's own published number takes over again."""
        with self._lock:
            cur = self._conn.execute("DELETE FROM kv WHERE k=?", (k,))
            self._conn.commit()
            return cur.rowcount > 0

    # ── query log (who tried which service) ─────────────────────────────────
    def querylog_flush(self, hits: list[dict], devices: list[dict],
                       kv: dict[str, str]) -> int:
        """Add one batch of counts and move the collector's cursor — atomically.

        The counts are additive and the cursor says which rows they already include,
        so the two must land together: a crash between them would either count a batch
        twice on restart or lose it. Hence one transaction, with the kv rows written
        inline (set_kv takes the lock itself, and the lock is not re-entrant).
        """
        with self._lock:
            for h in hits:
                key = (h["hour"], h["client"], h["service"])
                old = self._conn.execute(
                    "SELECT allowed,blocked,tracker,restricted,first_seen,last_seen,domains "
                    "FROM service_hits WHERE hour=? AND client=? AND service=?", key).fetchone()
                domains = dict(h.get("domains") or {})
                first, last = h["first_seen"], h["last_seen"]
                counts = [h.get("allowed", 0), h.get("blocked", 0),
                          h.get("tracker", 0), h.get("restricted", 0)]
                if old is not None:
                    for d, n in json.loads(old["domains"] or "{}").items():
                        domains[d] = domains.get(d, 0) + n
                    counts = [c + (old[f] or 0) for c, f in
                              zip(counts, ("allowed", "blocked", "tracker", "restricted"))]
                    first = min(filter(None, (first, old["first_seen"])))
                    last = max(filter(None, (last, old["last_seen"])))
                top = dict(sorted(domains.items(), key=lambda kv_: -kv_[1])[:HIT_DOMAINS_KEEP])
                self._conn.execute(
                    "INSERT INTO service_hits (hour,client,service,allowed,blocked,tracker,"
                    "restricted,first_seen,last_seen,domains,name) VALUES (?,?,?,?,?,?,?,?,?,?,?) "
                    "ON CONFLICT(hour,client,service) DO UPDATE SET allowed=excluded.allowed,"
                    "blocked=excluded.blocked,tracker=excluded.tracker,"
                    "restricted=excluded.restricted,first_seen=excluded.first_seen,"
                    "last_seen=excluded.last_seen,domains=excluded.domains,"
                    "name=COALESCE(excluded.name, service_hits.name)",
                    (*key, *counts, first, last, json.dumps(top), h.get("name")))
            for d in devices:
                old = self._conn.execute(
                    "SELECT first_seen,last_seen,lookups,hints FROM lookup_devices WHERE client=?",
                    (d["client"],)).fetchone()
                hints = dict(d.get("hints") or {})
                first, last, n = d["first_seen"], d["last_seen"], d.get("lookups", 0)
                if old is not None:
                    for k, v in json.loads(old["hints"] or "{}").items():
                        hints[k] = hints.get(k, 0) + v
                    first = min(filter(None, (first, old["first_seen"])))
                    last = max(filter(None, (last, old["last_seen"])))
                    n += old["lookups"] or 0
                self._conn.execute(
                    "INSERT INTO lookup_devices (client,name,name_source,first_seen,last_seen,"
                    "lookups,hints) VALUES (?,?,?,?,?,?,?) ON CONFLICT(client) DO UPDATE SET "
                    # a name and where it came from travel together: an unnamed
                    # sighting keeps both of the last pair rather than mixing them
                    "name=COALESCE(excluded.name, lookup_devices.name),"
                    "name_source=CASE WHEN excluded.name IS NOT NULL THEN excluded.name_source"
                    " ELSE lookup_devices.name_source END,"
                    "first_seen=excluded.first_seen,last_seen=excluded.last_seen,"
                    "lookups=excluded.lookups,hints=excluded.hints",
                    (d["client"], d.get("name"), d.get("name_source"), first, last, n,
                     json.dumps(hints)))
            for k, v in kv.items():
                self._conn.execute(
                    "INSERT INTO kv (k,v) VALUES (?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                    (k, v))
            self._conn.commit()
        return len(hits)

    def prune_querylog(self, before_iso: str) -> int:
        """Forget hours (and addresses not seen) before `before_iso`. Returns rows gone."""
        with self._lock:
            n = self._conn.execute("DELETE FROM service_hits WHERE hour < ?",
                                   (before_iso,)).rowcount
            n += self._conn.execute("DELETE FROM lookup_devices WHERE last_seen < ?",
                                    (before_iso,)).rowcount
            self._conn.commit()
        return n

    def service_hits_since(self, since_iso: str) -> list[dict]:
        rows = self._conn.execute(
            "SELECT * FROM service_hits WHERE hour >= ? ORDER BY hour", (since_iso,)).fetchall()
        return [{**dict(r), "domains": json.loads(r["domains"] or "{}")} for r in rows]

    def lookup_devices(self) -> list[dict]:
        rows = self._conn.execute("SELECT * FROM lookup_devices").fetchall()
        return [{**dict(r), "hints": json.loads(r["hints"] or "{}")} for r in rows]

    # ── handwriting practice ─────────────────────────────────────────────────
    def add_practice_attempt(self, *, day: str, subject: str, number: int, words: str,
                             passed: bool, digits: list[dict], strokes: list,
                             ms: int = 0, judged_by: str = "shape",
                             task_id: str = "", try_no: int = 1,
                             held_back: bool = False, kind: str = "") -> int:
        """Record one CHECK of a written number — or one round of spotting the
        back-to-front ones (`kind="mirror"`, `digits` = its cells) — then age out the
        oldest drawings."""
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO practice_attempts "
                "(at,day,subject,number,words,passed,digits,strokes,ms,judged_by,"
                "task_id,try_no,held_back,kind) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (utcnow().isoformat(), day, subject, number, words, int(passed),
                 json.dumps(digits), json.dumps(strokes) if strokes is not None else None,
                 ms, judged_by, task_id or None, try_no, int(held_back), kind or None))
            self._conn.execute(
                "UPDATE practice_attempts SET strokes=NULL WHERE strokes IS NOT NULL "
                "AND id <= (SELECT MAX(id) FROM practice_attempts) - ?",
                (PRACTICE_KEEP_STROKES,))
            self._conn.commit()
            return cur.lastrowid

    def practice_day(self, subject: str, day: str) -> dict:
        """Today at a glance, plus the per-digit breakdown that says what to work on.

        Counts **numbers, not checks**. A nudged number he corrected is one number
        tried and one number right, not two of each — which is the honest reading and
        also the one a rule about screen time should be looking at. `first_time` keeps
        the stricter count alongside it: numbers that were right on the first go, with
        no nudge and no correction.

        The per-digit tallies count digits across every check, because "he wrote a 7
        back to front today" stays true after he fixes it — that is the thing a parent
        wants to see, and it is invisible at the whole-number level.
        """
        rows = self._conn.execute(
            "SELECT COALESCE(task_id, 'row-' || id) AS tid, try_no, passed, digits, kind "
            "FROM practice_attempts WHERE subject=? AND day=? ORDER BY id",
            (subject, day)).fetchall()

        per: dict[str, dict[str, int]] = {}
        reversals = 0
        numbers: dict[str, dict] = {}          # insertion order = the order he did them
        for r in rows:
            n = numbers.setdefault(r["tid"], {"right": False, "first_time": False,
                                              "checks": 0, "kind": r["kind"] or "write"})
            n["checks"] += 1
            if r["passed"]:
                n["right"] = True
                if r["try_no"] <= 1:
                    n["first_time"] = True
            if r["kind"] == "mirror":
                continue        # a grid he looked at, not digits he wrote: no per-digit tally
            for d in json.loads(r["digits"] or "[]"):
                slot = per.setdefault(str(d.get("expect")),
                                      {"right": 0, "backwards": 0, "other": 0})
                v = d.get("verdict")
                if v == "pass":
                    slot["right"] += 1
                elif v == "backwards":
                    slot["backwards"] += 1
                    reversals += 1
                else:
                    slot["other"] += 1

        streak = best = 0
        for n in numbers.values():
            streak = streak + 1 if n["right"] else 0
            best = max(best, streak)
        return {
            "day": day, "subject": subject,
            "tried": len(numbers),
            "right": sum(1 for n in numbers.values() if n["right"]),
            "first_time": sum(1 for n in numbers.values() if n["first_time"]),
            "corrected": sum(1 for n in numbers.values()
                             if n["right"] and not n["first_time"]),
            "reversals": reversals,
            "checks": len(rows),
            "streak": streak, "best_streak": best,
            "digits": per,
            # the two exercises apart: numbers written, and grids of back-to-front
            # digits spotted — `tried`/`right` above count both
            "written": {"tried": sum(1 for n in numbers.values() if n["kind"] != "mirror"),
                        "right": sum(1 for n in numbers.values()
                                     if n["kind"] != "mirror" and n["right"])},
            "spotted": {"tried": sum(1 for n in numbers.values() if n["kind"] == "mirror"),
                        "right": sum(1 for n in numbers.values()
                                     if n["kind"] == "mirror" and n["right"])},
        }

    def practice_recent(self, subject: str, limit: int = 20) -> list[dict]:
        rows = self._conn.execute(
            "SELECT id,at,day,number,words,passed,digits,ms,judged_by,kind "
            "FROM practice_attempts WHERE subject=? ORDER BY id DESC LIMIT ?",
            (subject, limit)).fetchall()
        return [{"id": r["id"], "at": r["at"], "day": r["day"], "number": r["number"],
                 "words": r["words"], "passed": bool(r["passed"]),
                 "digits": json.loads(r["digits"] or "[]"),
                 "ms": r["ms"], "judged_by": r["judged_by"],
                 "kind": r["kind"] or "write"} for r in rows]

    def practice_history(self, subject: str, days: int = 14) -> list[dict]:
        """One row per day — the shape of how it is going, for the page's little chart."""
        rows = self._conn.execute(
            "SELECT day, COUNT(*) AS tried, SUM(passed) AS right_ "
            "FROM practice_attempts WHERE subject=? GROUP BY day ORDER BY day DESC "
            "LIMIT ?", (subject, days)).fetchall()
        return [{"day": r["day"], "tried": r["tried"], "right": r["right_"] or 0}
                for r in reversed(rows)]

    # ── scanned handwriting pages ────────────────────────────────────────────
    _HW_JSON = ("reading", "task", "grading")

    def _hw_row(self, r) -> dict:
        d = dict(r)
        for k in self._HW_JSON:
            d[k] = json.loads(d[k]) if d.get(k) else None
        return d

    def add_handwriting_page(self, **fields: Any) -> int:
        fields = {k: (json.dumps(v) if k in self._HW_JSON and v is not None else v)
                  for k, v in fields.items()}
        cols = ",".join(fields)
        with self._lock:
            cur = self._conn.execute(
                f"INSERT INTO handwriting_pages ({cols}) VALUES "
                f"({','.join('?' for _ in fields)})", tuple(fields.values()))
            self._conn.commit()
            return cur.lastrowid

    def update_handwriting_page(self, page_id: int, **fields: Any) -> None:
        if not fields:
            return
        fields = {k: (json.dumps(v) if k in self._HW_JSON and v is not None else v)
                  for k, v in fields.items()}
        with self._lock:
            self._conn.execute(
                f"UPDATE handwriting_pages SET {','.join(f'{k}=?' for k in fields)} "
                f"WHERE id=?", (*fields.values(), page_id))
            self._conn.commit()

    def handwriting_page(self, page_id: int) -> Optional[dict]:
        r = self._conn.execute("SELECT * FROM handwriting_pages WHERE id=?",
                               (page_id,)).fetchone()
        return self._hw_row(r) if r else None

    def handwriting_known(self, file: str, size: int, mtime: int) -> bool:
        return self._conn.execute(
            "SELECT 1 FROM handwriting_pages WHERE file=? AND file_size=? AND file_mtime=?",
            (file, size, mtime)).fetchone() is not None

    def handwriting_by_sha(self, sha: str) -> Optional[dict]:
        r = self._conn.execute(
            "SELECT * FROM handwriting_pages WHERE sha256=? AND status NOT IN "
            "('duplicate','skipped') ORDER BY id LIMIT 1", (sha,)).fetchone()
        return self._hw_row(r) if r else None

    def handwriting_day(self, subject: str, day: str) -> list[dict]:
        rows = self._conn.execute(
            "SELECT * FROM handwriting_pages WHERE subject=? AND day=? "
            "AND status NOT IN ('duplicate','skipped') ORDER BY id", (subject, day)).fetchall()
        return [self._hw_row(r) for r in rows]

    def handwriting_recent(self, subject: str, since_day: str) -> list[dict]:
        rows = self._conn.execute(
            "SELECT * FROM handwriting_pages WHERE subject=? AND day>=? "
            "AND status NOT IN ('skipped') ORDER BY id DESC", (subject, since_day)).fetchall()
        return [self._hw_row(r) for r in rows]

    def handwriting_counted_before(self, subject: str, day: str, since_day: str) -> list[dict]:
        """Pages that counted on earlier days — what a new page must not be a copy of."""
        rows = self._conn.execute(
            "SELECT * FROM handwriting_pages WHERE subject=? AND day<? AND day>=? "
            "AND status='accepted' ORDER BY id DESC", (subject, day, since_day)).fetchall()
        return [self._hw_row(r) for r in rows]

    def handwriting_counted_days_before(self, subject: str, day: str) -> int:
        """Writing days that counted before `day` — which passage comes next."""
        return self._conn.execute(
            "SELECT COUNT(DISTINCT day) FROM handwriting_pages WHERE subject=? AND day<? "
            "AND status='accepted'", (subject, day)).fetchone()[0]

    def handwriting_credits(self, subject: str, day: Optional[str] = None) -> list[dict]:
        """Extra pages that earned a day off a timeout — all of them, or `day`'s.
        Oldest first: their count is which extra passage comes next."""
        q = "SELECT * FROM handwriting_pages WHERE subject=? AND credit IS NOT NULL AND credit != ''"
        args: tuple = (subject,)
        if day:
            q, args = q + " AND day=?", (subject, day)
        return [self._hw_row(r) for r in self._conn.execute(q + " ORDER BY id", args).fetchall()]

    def handwriting_last_counted_day(self, subject: str, before: str) -> Optional[str]:
        """The latest day before `before` with a page that counted, or None."""
        r = self._conn.execute(
            "SELECT MAX(day) FROM handwriting_pages WHERE subject=? AND day<? "
            "AND status='accepted'", (subject, before)).fetchone()
        return r[0] if r else None

    def handwriting_unstick(self, subject: str, problem: str, detail: str,
                            at: str) -> int:
        """Pages left mid-read ('reading') by a shutdown → needs_review, reads untouched,
        so the automatic retry picks them straight up. Returns how many."""
        with self._lock:
            cur = self._conn.execute(
                "UPDATE handwriting_pages SET status='needs_review', problem=?, detail=?, "
                "decided_by='warden', decided_at=? WHERE subject=? AND status='reading'",
                (problem, detail, at, subject))
            self._conn.commit()
            return cur.rowcount

    def handwriting_retry_due(self, subject: str, max_reads: int) -> list[dict]:
        rows = self._conn.execute(
            "SELECT * FROM handwriting_pages WHERE subject=? AND status='needs_review' "
            "AND decided_by='warden' AND reads<? ORDER BY id", (subject, max_reads)).fetchall()
        return [self._hw_row(r) for r in rows]
