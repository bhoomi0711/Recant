"""A pretend payment and email provider with its own database.

It behaves like the awkward parts of a real one: it can fail, it can take the money and then never
answer, and a member of staff can pay the same booking while Recant is working.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE payments (
  id INTEGER PRIMARY KEY, key TEXT NOT NULL UNIQUE, booking TEXT NOT NULL,
  amount_cents INTEGER NOT NULL CHECK (amount_cents > 0), sent_by TEXT NOT NULL, note TEXT NOT NULL, at REAL NOT NULL);
CREATE INDEX payments_by_booking ON payments(booking);
CREATE TABLE emails (
  id INTEGER PRIMARY KEY, key TEXT NOT NULL UNIQUE, booking TEXT NOT NULL, recipient TEXT NOT NULL,
  subject TEXT NOT NULL, body TEXT NOT NULL, at REAL NOT NULL);
CREATE INDEX emails_by_booking ON emails(booking);
CREATE TABLE attempts (what TEXT PRIMARY KEY, n INTEGER NOT NULL);
CREATE TABLE settings (id INTEGER PRIMARY KEY CHECK (id = 1), flaky INTEGER NOT NULL, staff INTEGER NOT NULL, seed INTEGER NOT NULL);
INSERT INTO settings VALUES (1, 0, 0, 0);
"""

FAIL_RATE = 0.18  # refuses before doing anything
HANG_RATE = 0.17  # does the work, then never answers
READ_FAIL_RATE = 0.10
STAFF_RATE = 0.30  # share of bookings a staff member also pays
STAFF_CENTS = 5_000


@dataclass(frozen=True, slots=True)
class Reply:
    status: int
    body: dict[str, Any]
    hang: bool = False  # the work was committed but the caller will not hear about it


def _chance(*parts: object) -> float:
    digest = hashlib.sha256(":".join(map(str, parts)).encode()).digest()
    return int.from_bytes(digest[:6]) / 2**48


class Sandbox:
    def __init__(self, path: Path | str) -> None:
        self.con = sqlite3.connect(path, isolation_level=None, timeout=15, check_same_thread=False)
        self.con.row_factory = sqlite3.Row
        self.con.execute("PRAGMA journal_mode=WAL")
        self.con.execute("PRAGMA synchronous=NORMAL")

    @classmethod
    def create(cls, path: Path | str) -> Sandbox:
        box = cls(path)
        box.con.executescript(SCHEMA)
        return box

    def close(self) -> None:
        self.con.close()

    def configure(self, *, flaky: bool, staff: bool, seed: int) -> None:
        self.con.execute("UPDATE settings SET flaky = ?, staff = ?, seed = ?", (flaky, staff, seed))

    def record_history(self, rows: Iterable[tuple[str, str, int, str, str, float]]) -> None:
        """Payments made before Recant existed: (key, booking, cents, sent_by, note, at)."""
        self.con.execute("BEGIN")
        self.con.executemany(
            "INSERT INTO payments (key, booking, amount_cents, sent_by, note, at) VALUES (?,?,?,?,?,?)", rows)
        self.con.execute("COMMIT")

    # --- requests ------------------------------------------------------------------------------

    def handle(self, method: str, route: str, body: dict[str, Any]) -> Reply:
        handler = {
            ("POST", "payments"): self._pay,
            ("POST", "emails"): self._email,
            ("POST", "payments/find"): self._find,
            ("POST", "balances"): self._balances,
            ("POST", "record"): self._record,
            ("POST", "summary"): self._summary,
            ("POST", "settings"): self._settings,
            ("POST", "tally"): self._tally,
        }.get((method, route))
        if handler is None:
            return Reply(404, {"error": "no such route"})
        try:
            return handler(body)
        except (KeyError, TypeError, ValueError) as error:
            return Reply(422, {"error": f"bad request: {error}"})

    def _roll(self, what: str) -> tuple[float, sqlite3.Row]:
        """A repeatable dice roll that changes on every attempt at the same thing."""
        settings = self.con.execute("SELECT * FROM settings").fetchone()
        if not settings["flaky"]:
            return 1.0, settings
        n = self.con.execute(
            "INSERT INTO attempts VALUES (?, 1) ON CONFLICT(what) DO UPDATE SET n = n + 1 RETURNING n",
            (what,)).fetchone()[0]
        return _chance(settings["seed"], what, n), settings

    def _paid(self, booking: str) -> int:
        return self.con.execute("SELECT COALESCE(SUM(amount_cents), 0) FROM payments WHERE booking = ?",
                                (booking,)).fetchone()[0]

    def _pay(self, body: dict[str, Any]) -> Reply:
        key, booking = str(body["key"]), str(body["booking"])
        amount, expected = int(body["amount_cents"]), int(body["expected_paid_cents"])
        reference = str(body["reference"])
        roll, settings = self._roll(f"pay:{key}")
        if roll < FAIL_RATE:
            return Reply(503, {"error": "temporarily unavailable"})
        self.con.execute("BEGIN IMMEDIATE")
        try:
            if settings["staff"] and _chance(settings["seed"], "staff", booking) < STAFF_RATE:
                # The unique key makes this happen once per booking, however often we are retried.
                self.con.execute(
                    "INSERT OR IGNORE INTO payments (key, booking, amount_cents, sent_by, note, at) VALUES (?,?,?,?,?,?)",
                    (f"staff:{booking}", booking, STAFF_CENTS, "staff", "Paid by a staff member during the repair", time.time()))
            reply = self._settle(key, booking, amount, expected, reference)
        except BaseException:
            self.con.execute("ROLLBACK")
            raise
        self.con.execute("COMMIT")
        if reply.status == 201 and roll < FAIL_RATE + HANG_RATE:
            return Reply(reply.status, reply.body, hang=True)
        return reply

    def _settle(self, key: str, booking: str, amount: int, expected: int, reference: str) -> Reply:
        existing = self.con.execute("SELECT * FROM payments WHERE key = ?", (key,)).fetchone()
        if existing:
            return Reply(200, {"payment": dict(existing)})
        paid = self._paid(booking)
        if paid != expected:
            return Reply(409, {"error": "someone else has paid", "paid_cents": paid})
        cursor = self.con.execute(
            "INSERT INTO payments (key, booking, amount_cents, sent_by, note, at) VALUES (?,?,?,?,?,?) RETURNING *",
            (key, booking, amount, "recant", reference, time.time()))
        return Reply(201, {"payment": dict(cursor.fetchone())})

    def _email(self, body: dict[str, Any]) -> Reply:
        key = str(body["key"])
        roll, _ = self._roll(f"email:{key}")
        if roll < FAIL_RATE:
            return Reply(503, {"error": "temporarily unavailable"})
        cursor = self.con.execute(
            "INSERT OR IGNORE INTO emails (key, booking, recipient, subject, body, at) VALUES (?,?,?,?,?,?)",
            (key, str(body["booking"]), str(body["recipient"]), str(body["subject"]), str(body["body"]), time.time()))
        return Reply(201 if cursor.rowcount else 200, {"key": key}, hang=roll < FAIL_RATE + HANG_RATE)

    def _find(self, body: dict[str, Any]) -> Reply:
        key = str(body["key"])
        if self._roll(f"find:{key}")[0] < READ_FAIL_RATE:
            return Reply(503, {"error": "temporarily unavailable"})
        row = self.con.execute("SELECT * FROM payments WHERE key = ?", (key,)).fetchone()
        return Reply(200, {"payment": dict(row) if row else None})

    def _balances(self, body: dict[str, Any]) -> Reply:
        refs = json.dumps([str(ref) for ref in body["bookings"]])
        rows = self.con.execute(
            "SELECT booking, SUM(amount_cents) AS paid FROM payments "
            "WHERE booking IN (SELECT value FROM json_each(?)) GROUP BY booking", (refs,))
        return Reply(200, {"paid": {r["booking"]: r["paid"] for r in rows}})

    def _record(self, body: dict[str, Any]) -> Reply:
        booking = str(body["booking"])
        if self._roll(f"record:{booking}")[0] < READ_FAIL_RATE:
            return Reply(503, {"error": "temporarily unavailable"})
        payments = [dict(r) for r in self.con.execute("SELECT * FROM payments WHERE booking = ? ORDER BY id", (booking,))]
        emails = [dict(r) for r in self.con.execute("SELECT * FROM emails WHERE booking = ? ORDER BY id", (booking,))]
        return Reply(200, {"payments": payments, "emails": emails})

    def _summary(self, body: dict[str, Any]) -> Reply:
        """Every payment since Recant started, for the dashboard's count and the final check."""
        payments = [dict(r) for r in self.con.execute("SELECT * FROM payments ORDER BY id")]
        emails = [dict(r) for r in self.con.execute("SELECT id, key, booking FROM emails ORDER BY id")]
        return Reply(200, {"payments": payments, "emails": emails})

    def _tally(self, body: dict[str, Any]) -> Reply:
        """What one incident has sent so far. `repeated` counts second payments to the same booking."""
        row = self.con.execute(
            "SELECT COUNT(*) AS payments, COALESCE(SUM(amount_cents), 0) AS cents, COUNT(*) - COUNT(DISTINCT booking) AS repeated "
            "FROM payments WHERE sent_by = 'recant' AND note = ?", (str(body["reference"]),)).fetchone()
        return Reply(200, dict(row))

    def _settings(self, body: dict[str, Any]) -> Reply:
        self.configure(flaky=bool(body["flaky"]), staff=bool(body["staff"]), seed=int(body["seed"]))
        return Reply(200, {"ok": True})
