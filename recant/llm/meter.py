"""One shared place that counts every model call and remembers every answer.

All workers on the machine use the same file. A call is counted before it is made, so a crash or a
retry can only make the count too high, never too low.
"""

from __future__ import annotations

import json
import sqlite3
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from recant.llm.client import Provider

SCHEMA = """
CREATE TABLE IF NOT EXISTS calls (id INTEGER PRIMARY KEY, provider TEXT NOT NULL, scope TEXT NOT NULL, day TEXT NOT NULL, at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS calls_by_day ON calls(provider, day);
CREATE INDEX IF NOT EXISTS calls_by_scope ON calls(scope);
CREATE TABLE IF NOT EXISTS answers (key TEXT PRIMARY KEY, provider TEXT NOT NULL, message TEXT NOT NULL, at REAL NOT NULL);
"""


class OutOfBudget(RuntimeError):
    """No more calls are allowed for this scope, or for this provider today."""


@dataclass(frozen=True, slots=True)
class Saved:
    message: dict[str, Any]
    shipped: bool  # came with the project, rather than from an earlier call on this machine


class Meter:
    def __init__(self, path: Path | str, daily_limit: int, shipped: Path | None = None) -> None:
        self.daily_limit = daily_limit
        self.con = sqlite3.connect(path, isolation_level=None, timeout=15, check_same_thread=False)
        self.con.execute("PRAGMA journal_mode=WAL")
        self.con.executescript(SCHEMA)
        self._shipped: dict[str, Any] = json.loads(shipped.read_text()) if shipped and shipped.exists() else {}

    def take(self, provider: Provider, scope: str, scope_limit: int) -> float:
        """Count one call and return 0, or return how many seconds to wait before asking again."""
        now = time.time()
        day = datetime.now(ZoneInfo(provider.day_zone)).date().isoformat()
        self.con.execute("BEGIN IMMEDIATE")
        try:
            today = self.con.execute("SELECT COUNT(*) FROM calls WHERE provider = ? AND day = ?", (provider.name, day)).fetchone()[0]
            used = self.con.execute("SELECT COUNT(*) FROM calls WHERE scope = ?", (scope,)).fetchone()[0]
            if today >= self.daily_limit or used >= scope_limit:
                raise OutOfBudget(f"{provider.name}: {today} calls today, {used} for {scope}")
            recent = [r[0] for r in self.con.execute(
                "SELECT at FROM calls WHERE provider = ? AND at > ? ORDER BY at", (provider.name, now - 60))]
            if len(recent) >= provider.per_minute:
                return max(0.1, recent[-provider.per_minute] + 60 - now)
            self.con.execute("INSERT INTO calls (provider, scope, day, at) VALUES (?,?,?,?)", (provider.name, scope, day, now))
            return 0.0
        finally:
            self.con.execute("COMMIT")

    def used(self, scope: str) -> int:
        return self.con.execute("SELECT COUNT(*) FROM calls WHERE scope = ?", (scope,)).fetchone()[0]

    def recall(self, key: str) -> Saved | None:
        if key in self._shipped:
            return Saved(self._shipped[key]["message"], True)
        row = self.con.execute("SELECT message FROM answers WHERE key = ?", (key,)).fetchone()
        return Saved(json.loads(row[0]), False) if row else None

    def remember(self, key: str, provider: Provider, message: dict[str, Any]) -> None:
        self.con.execute("INSERT OR REPLACE INTO answers VALUES (?,?,?,?)", (key, provider.name, json.dumps(message), time.time()))

    def export(self) -> dict[str, Any]:
        """Every answer, in the form that ships with the project."""
        rows = self.con.execute("SELECT key, provider, message FROM answers ORDER BY key")
        return {**self._shipped, **{key: {"provider": provider, "message": json.loads(message)} for key, provider, message in rows}}
