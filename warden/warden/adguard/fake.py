"""FakeAdGuard — an in-memory stand-in exposing the SAME low-level surface as
`AdGuardClient`, so `service.py` runs identically offline (the demo/default path).

Seeded from config: one client per `config.clients`, its blocked_services set to the
group's `default_blocked`, its baseline flags from the group's `baseline`. Holds a
protection flag and a user-rules list. Every read returns copies so callers can't
mutate our state by accident — same isolation you'd get over HTTP.

The query log, runtime clients and stats start EMPTY, and nothing in Warden fills them:
an auto-mode boot that fell back to the fake must never invent traffic for the Attempts
page. Tests fill `_querylog` (newest first, AdGuard's own row shape), `_auto_clients`
and `_stats` directly.
"""
from __future__ import annotations

from typing import Any, Optional

from ..models import GroupConfig, WardenConfig


class FakeAdGuard:
    def __init__(self, config: WardenConfig) -> None:
        self._config = config
        self._clients: dict[str, dict[str, Any]] = {}
        self._protection = True
        self._rules: list[str] = []
        self._filtering_enabled = True
        self._querylog: list[dict[str, Any]] = []        # newest first
        self._auto_clients: list[dict[str, Any]] = []
        self._querylog_config: dict[str, Any] = {
            "enabled": True, "interval": 7 * 24 * 3600 * 1000, "anonymize_client_ip": False,
            "ignored": [], "ignored_enabled": False}
        self._stats: dict[str, Any] = {"top_clients": []}
        for cc in config.clients:
            g = config.group(cc.group)
            default = list(g.default_blocked) if g else []
            self._clients[cc.name] = self._make_client(cc.name, cc.ids, g, default)

    @staticmethod
    def _make_client(name: str, ids: list[str], g: Optional[GroupConfig],
                     blocked: list[str]) -> dict[str, Any]:
        """A client object shaped like AdGuard's real one (the fields we touch)."""
        b = g.baseline if g else None
        return {
            "name": name,
            "ids": list(ids),
            "tags": [g.tag] if (g and g.tag) else [],
            "blocked_services": list(blocked),
            "use_global_settings": False,
            "use_global_blocked_services": False,
            "filtering_enabled": True,
            "parental_enabled": bool(b.parental) if b else False,
            "safebrowsing_enabled": bool(b.safebrowsing) if b else False,
            "safesearch_enabled": bool(b.safe_search) if b else False,
        }

    async def close(self) -> None:
        return None

    # ── reads ────────────────────────────────────────────────────────────────
    async def get_status(self) -> dict[str, Any]:
        return {"version": "fake-adguard", "protection_enabled": self._protection, "running": True}

    async def get_clients(self) -> list[dict[str, Any]]:
        return [dict(c) for c in self._clients.values()]

    async def get_client(self, name: str) -> Optional[dict[str, Any]]:
        c = self._clients.get(name)
        return dict(c) if c is not None else None

    async def get_user_rules(self) -> tuple[list[str], bool]:
        return list(self._rules), self._filtering_enabled

    async def get_blocked_services_catalog(self) -> list[dict[str, Any]]:
        # One stand-in rule per configured service, so offline classification has
        # something to match; the live catalogue carries AdGuard's real rule lists.
        return [{"id": s.id, "name": s.name, "group_id": s.category or "streaming",
                 "rules": [f"||{s.id}.com^"]} for s in self._config.services]

    async def get_clients_payload(self) -> dict[str, Any]:
        return {"clients": [dict(c) for c in self._clients.values()],
                "auto_clients": [dict(a) for a in self._auto_clients]}

    async def get_querylog(self, limit: int, older_than: str = "") -> dict[str, Any]:
        rows = [r for r in self._querylog if not older_than or r["time"] < older_than]
        rows = [dict(r) for r in rows[:max(0, int(limit))]]
        return {"data": rows, "oldest": rows[-1]["time"] if rows else ""}

    async def get_querylog_config(self) -> dict[str, Any]:
        return dict(self._querylog_config)

    async def get_stats(self) -> dict[str, Any]:
        return {k: (list(v) if isinstance(v, list) else v) for k, v in self._stats.items()}

    # ── writes ───────────────────────────────────────────────────────────────
    async def set_client_services(self, name: str, services: list[str]) -> None:
        c = self._clients.get(name)
        if c is None:
            raise ValueError(f"AdGuard client not found: {name!r}")
        c["blocked_services"] = list(services)
        c["use_global_blocked_services"] = False

    def _id_taken(self, ids, but: str = "") -> str:
        """Like AdGuard: an identifier may belong to one persistent client only."""
        for name, c in self._clients.items():
            if name != but and set(ids) & set(c.get("ids") or []):
                return name
        return ""

    async def add_client(self, client: dict[str, Any]) -> None:
        if client["name"] in self._clients:
            raise ValueError(f"client already exists: {client['name']!r}")
        clash = self._id_taken(client.get("ids") or [])
        if clash:
            raise ValueError(f"another client ({clash}) uses the same ID")
        self._clients[client["name"]] = dict(client)

    async def update_client(self, name: str, fields: dict[str, Any]) -> None:
        c = self._clients.get(name)
        if c is None:
            raise ValueError(f"AdGuard client not found: {name!r}")
        if "ids" in fields:
            clash = self._id_taken(fields["ids"], but=name)
            if clash:
                raise ValueError(f"another client ({clash}) uses the same ID")
        c.update({k: (list(v) if isinstance(v, list) else v) for k, v in fields.items()})

    async def set_protection(self, enabled: bool) -> None:
        self._protection = bool(enabled)

    async def set_user_rules(self, rules: list[str]) -> None:
        self._rules = list(rules)

    async def add_user_rule(self, rule: str) -> None:
        if rule not in self._rules:
            self._rules.append(rule)

    async def remove_user_rule(self, rule: str) -> None:
        self._rules = [r for r in self._rules if r != rule]
