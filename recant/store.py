"""SQLite storage for one workspace.

Two promises live here. A case changes stage and gains its trace event in the same transaction, and
a worker that has lost its lease cannot write anything.
"""

from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Iterable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any

from recant.domain import Booking, Decision, Facts, FactValue, Flight, Outcome, OutcomeKind
from recant.facts import FactHistory, FactVersion
from recant.law import LawRow, LawTable

SCHEMA = """
CREATE TABLE law (
  rule TEXT NOT NULL, value TEXT NOT NULL, article TEXT NOT NULL, source TEXT NOT NULL,
  published TEXT NOT NULL, in_force TEXT NOT NULL, applies_from TEXT NOT NULL, applies_to TEXT NOT NULL,
  PRIMARY KEY (rule, applies_from));
CREATE TABLE facts (
  key TEXT NOT NULL, version INTEGER NOT NULL, value TEXT NOT NULL, valid_from TEXT NOT NULL,
  note TEXT NOT NULL, PRIMARY KEY (key, version));
CREATE TABLE bookings (
  ref TEXT PRIMARY KEY, passenger TEXT NOT NULL, email TEXT NOT NULL, origin TEXT NOT NULL,
  destination TEXT NOT NULL, flight_date TEXT NOT NULL, delay_minutes INTEGER NOT NULL,
  cancelled INTEGER NOT NULL, cause TEXT NOT NULL, extraordinary INTEGER NOT NULL, distance_km INTEGER NOT NULL);
CREATE TABLE decisions (
  id INTEGER PRIMARY KEY, booking TEXT NOT NULL REFERENCES bookings(ref), decided_at TEXT NOT NULL,
  message TEXT NOT NULL, receipts TEXT NOT NULL, reply TEXT NOT NULL, outcome TEXT NOT NULL,
  amount_cents INTEGER NOT NULL, qualifies INTEGER NOT NULL, facts TEXT);
CREATE INDEX decisions_by_time ON decisions(decided_at);
CREATE INDEX decisions_by_booking ON decisions(booking);
CREATE TABLE investigations (
  id INTEGER PRIMARY KEY, complaint TEXT NOT NULL, finding TEXT NOT NULL, created_at REAL NOT NULL);
CREATE TABLE incidents (
  id INTEGER PRIMARY KEY, fact TEXT NOT NULL, wrong_value TEXT NOT NULL, right_value TEXT NOT NULL,
  started_at TEXT NOT NULL, ended_at TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'open',
  traced INTEGER NOT NULL DEFAULT 0, lease_owner TEXT, lease_expires REAL NOT NULL DEFAULT 0,
  UNIQUE (fact, started_at));
CREATE TABLE cases (
  id INTEGER PRIMARY KEY, incident_id INTEGER NOT NULL REFERENCES incidents(id),
  booking TEXT NOT NULL REFERENCES bookings(ref), stage TEXT NOT NULL, status TEXT NOT NULL,
  data TEXT NOT NULL DEFAULT '{}', version INTEGER NOT NULL DEFAULT 0, UNIQUE (incident_id, booking));
CREATE INDEX cases_by_stage ON cases(incident_id, stage);
CREATE TABLE events (
  id INTEGER PRIMARY KEY AUTOINCREMENT, incident_id INTEGER NOT NULL, case_id INTEGER, booking TEXT,
  agent TEXT NOT NULL, stage TEXT NOT NULL, say TEXT NOT NULL, at REAL NOT NULL);
CREATE INDEX events_by_incident ON events(incident_id, id);
CREATE INDEX events_by_case ON events(case_id, id);
CREATE TABLE usage (
  id INTEGER PRIMARY KEY, incident_id INTEGER, agent TEXT NOT NULL, provider TEXT NOT NULL,
  calls INTEGER NOT NULL, cache_hits INTEGER NOT NULL, tokens_in INTEGER NOT NULL,
  tokens_out INTEGER NOT NULL, at REAL NOT NULL);
CREATE INDEX usage_by_incident ON usage(incident_id);
-- History is append-only. A correction is a new version, never an edit.
CREATE TRIGGER facts_no_update BEFORE UPDATE ON facts BEGIN SELECT RAISE(ABORT, 'facts are append-only'); END;
CREATE TRIGGER facts_no_delete BEFORE DELETE ON facts BEGIN SELECT RAISE(ABORT, 'facts are append-only'); END;
CREATE TRIGGER events_no_update BEFORE UPDATE ON events BEGIN SELECT RAISE(ABORT, 'events are append-only'); END;
CREATE TRIGGER events_no_delete BEFORE DELETE ON events BEGIN SELECT RAISE(ABORT, 'events are append-only'); END;
"""

# The state machine. Anything not listed here is refused.
TRANSITIONS: dict[str, frozenset[str]] = {
    "traced": frozenset({"read", "held", "closed"}),
    "read": frozenset({"replayed", "held", "closed"}),
    "replayed": frozenset({"planned", "held", "closed"}),
    "planned": frozenset({"approved", "held"}),
    "approved": frozenset({"executed", "replayed", "held"}),
    "executed": frozenset({"closed", "held"}),
    "held": frozenset({"approved", "closed"}),
    "closed": frozenset(),
}
ACTIVE = ("traced", "read", "replayed", "planned", "approved", "executed")


class LeaseLost(RuntimeError):
    """Another worker owns this incident now. Stop at once."""


class StaleCase(RuntimeError):
    """The case moved since it was read."""


@dataclass(frozen=True, slots=True)
class Incident:
    id: int
    fact: str
    wrong_value: FactValue
    right_value: FactValue
    started_at: datetime
    ended_at: datetime
    status: str
    traced: bool
    lease_owner: str | None
    lease_expires: float


@dataclass(slots=True)
class Case:
    id: int
    incident_id: int
    booking: str
    stage: str
    status: str
    data: dict[str, Any]
    version: int


@dataclass(frozen=True, slots=True)
class Step:
    """What an agent wants to happen next. Agents return these; only the store writes them."""

    agent: str
    stage: str
    status: str
    say: str
    data: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class BookingFile:
    """One booking with every decision made on it, loaded together."""

    booking: Booking
    decisions: tuple[Decision, ...]


def connect(path: Path | str) -> sqlite3.Connection:
    con = sqlite3.connect(path, isolation_level=None, timeout=15, check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=NORMAL")  # safe against process death, which is what we face
    con.execute("PRAGMA foreign_keys=ON")
    return con


def _iso(value: datetime) -> str:
    return value.isoformat(timespec="seconds")


class Store:
    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        self.con = connect(path)

    @classmethod
    def create(cls, path: Path | str) -> Store:
        store = cls(path)
        store.con.executescript(SCHEMA)
        return store

    def close(self) -> None:
        self.con.close()

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        self.con.execute("BEGIN IMMEDIATE")
        try:
            yield self.con
        except BaseException:
            self.con.execute("ROLLBACK")
            raise
        self.con.execute("COMMIT")

    # --- law and facts -------------------------------------------------------------------------

    def add_law(self, rows: Iterable[LawRow]) -> None:
        with self.tx() as con:
            con.executemany(
                "INSERT INTO law VALUES (?,?,?,?,?,?,?,?)",
                [(r.rule, json.dumps(r.value), r.article, r.source, r.published.isoformat(),
                  r.in_force.isoformat(), r.applies_from.isoformat(), r.applies_to.isoformat()) for r in rows])

    def law(self) -> LawTable:
        return LawTable(
            LawRow(r["rule"], json.loads(r["value"]), r["article"], r["source"],
                   *(date.fromisoformat(r[k]) for k in ("published", "in_force", "applies_from", "applies_to")))
            for r in self.con.execute("SELECT * FROM law"))

    def add_facts(self, versions: Iterable[FactVersion]) -> None:
        with self.tx() as con:
            con.executemany("INSERT INTO facts VALUES (?,?,?,?,?)",
                            [(v.key, v.version, json.dumps(v.value), _iso(v.valid_from), v.note) for v in versions])

    def history(self) -> FactHistory:
        return FactHistory(
            FactVersion(r["key"], r["version"], json.loads(r["value"]), datetime.fromisoformat(r["valid_from"]), r["note"])
            for r in self.con.execute("SELECT * FROM facts"))

    # --- bookings and decisions ----------------------------------------------------------------

    def add_bookings(self, bookings: Iterable[Booking]) -> None:
        with self.tx() as con:
            con.executemany(
                "INSERT INTO bookings VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                [(b.ref, b.passenger, b.email, b.origin, b.destination, b.flight.flight_date.isoformat(),
                  b.flight.delay_minutes, b.flight.cancelled, b.cause, b.flight.extraordinary,
                  b.flight.distance_km) for b in bookings])

    def add_decisions(self, decisions: Iterable[Decision]) -> None:
        with self.tx() as con:
            con.executemany(
                "INSERT INTO decisions VALUES (?,?,?,?,?,?,?,?,?,?)",
                [(d.id, d.booking, _iso(d.decided_at), d.message, json.dumps(d.receipts), d.reply, str(d.outcome.kind),
                  d.outcome.amount_cents, d.outcome.qualifies,
                  json.dumps(d.facts.as_dict()) if d.facts else None) for d in decisions])

    @staticmethod
    def _booking(r: sqlite3.Row) -> Booking:
        flight = Flight(date.fromisoformat(r["flight_date"]), r["distance_km"], r["delay_minutes"],
                        bool(r["cancelled"]), bool(r["extraordinary"]))
        return Booking(r["ref"], r["passenger"], r["email"], r["origin"], r["destination"], r["cause"], flight)

    @staticmethod
    def _decision(r: sqlite3.Row) -> Decision:
        facts = Facts(**json.loads(r["facts"])) if r["facts"] else None
        outcome = Outcome(OutcomeKind(r["outcome"]), r["amount_cents"], bool(r["qualifies"]))
        return Decision(r["id"], r["booking"], datetime.fromisoformat(r["decided_at"]), r["message"],
                        tuple(json.loads(r["receipts"])), r["reply"], outcome, facts)

    def files_between(self, start: datetime, end: datetime) -> dict[str, BookingFile]:
        """Every booking with a decision in the window, and those decisions. Two queries in total."""
        window = (_iso(start), _iso(end))
        decisions: dict[str, list[Decision]] = {}
        for r in self.con.execute(
                "SELECT * FROM decisions WHERE decided_at >= ? AND decided_at < ? ORDER BY id", window):
            decisions.setdefault(r["booking"], []).append(self._decision(r))
        rows = self.con.execute(
            "SELECT * FROM bookings WHERE ref IN "
            "(SELECT booking FROM decisions WHERE decided_at >= ? AND decided_at < ?)", window)
        return {r["ref"]: BookingFile(self._booking(r), tuple(decisions[r["ref"]])) for r in rows}

    def file(self, ref: str, start: datetime, end: datetime) -> BookingFile:
        row = self.con.execute("SELECT * FROM bookings WHERE ref = ?", (ref,)).fetchone()
        if row is None:
            raise LookupError(ref)
        decisions = self.con.execute(
            "SELECT * FROM decisions WHERE booking = ? AND decided_at >= ? AND decided_at < ? ORDER BY id",
            (ref, _iso(start), _iso(end)))
        return BookingFile(self._booking(row), tuple(self._decision(r) for r in decisions))

    # --- investigations and incidents ----------------------------------------------------------

    def add_investigation(self, complaint: str, finding: dict[str, Any]) -> int:
        with self.tx() as con:
            cursor = con.execute("INSERT INTO investigations (complaint, finding, created_at) VALUES (?,?,?)",
                                 (complaint, json.dumps(finding), time.time()))
            return int(cursor.lastrowid or 0)

    def finding(self, investigation_id: int) -> dict[str, Any] | None:
        row = self.con.execute("SELECT finding FROM investigations WHERE id = ?", (investigation_id,)).fetchone()
        return json.loads(row["finding"]) if row else None

    def open_incident(self, fact: str, wrong: FactValue, right: FactValue, start: datetime, end: datetime,
                      note: str) -> int:
        """Correct the rule and open the incident together, or find the one that already exists."""
        with self.tx() as con:
            row = con.execute("SELECT id FROM incidents WHERE fact = ? AND started_at = ?",
                              (fact, _iso(start))).fetchone()
            if row:
                return int(row["id"])
            version = con.execute("SELECT MAX(version) FROM facts WHERE key = ?", (fact,)).fetchone()[0]
            con.execute("INSERT INTO facts VALUES (?,?,?,?,?)", (fact, version + 1, json.dumps(right), _iso(end), note))
            cursor = con.execute(
                "INSERT INTO incidents (fact, wrong_value, right_value, started_at, ended_at) VALUES (?,?,?,?,?)",
                (fact, json.dumps(wrong), json.dumps(right), _iso(start), _iso(end)))
            return int(cursor.lastrowid or 0)

    @staticmethod
    def _incident(r: sqlite3.Row) -> Incident:
        return Incident(r["id"], r["fact"], json.loads(r["wrong_value"]), json.loads(r["right_value"]),
                        datetime.fromisoformat(r["started_at"]), datetime.fromisoformat(r["ended_at"]),
                        r["status"], bool(r["traced"]), r["lease_owner"], r["lease_expires"])

    def incident(self, incident_id: int) -> Incident:
        row = self.con.execute("SELECT * FROM incidents WHERE id = ?", (incident_id,)).fetchone()
        if row is None:
            raise LookupError(f"incident {incident_id}")
        return self._incident(row)

    def incidents(self) -> list[Incident]:
        return [self._incident(r) for r in self.con.execute("SELECT * FROM incidents ORDER BY id")]

    # --- leases --------------------------------------------------------------------------------

    def acquire(self, incident_id: int, owner: str, seconds: float) -> bool:
        """Take the lease if it is free, expired or already ours."""
        now = time.time()
        with self.tx() as con:
            cursor = con.execute(
                "UPDATE incidents SET lease_owner = ?, lease_expires = ? "
                "WHERE id = ? AND (lease_owner IS NULL OR lease_owner = ? OR lease_expires < ?)",
                (owner, now + seconds, incident_id, owner, now))
            return cursor.rowcount == 1

    def renew(self, incident_id: int, owner: str, seconds: float) -> bool:
        with self.tx() as con:
            cursor = con.execute("UPDATE incidents SET lease_expires = ? WHERE id = ? AND lease_owner = ?",
                                 (time.time() + seconds, incident_id, owner))
            return cursor.rowcount == 1

    def release(self, incident_id: int, owner: str) -> None:
        with self.tx() as con:
            con.execute("UPDATE incidents SET lease_owner = NULL, lease_expires = 0 WHERE id = ? AND lease_owner = ?",
                        (incident_id, owner))

    def _check_lease(self, con: sqlite3.Connection, incident_id: int, owner: str) -> None:
        # Checked inside the same transaction as the write, so a stale worker is fenced out.
        row = con.execute("SELECT 1 FROM incidents WHERE id = ? AND lease_owner = ?", (incident_id, owner)).fetchone()
        if row is None:
            raise LeaseLost(f"{owner} no longer holds incident {incident_id}")

    # --- cases ---------------------------------------------------------------------------------

    def open_cases(self, incident_id: int, refs: Sequence[str], owner: str, say: str) -> None:
        with self.tx() as con:
            self._check_lease(con, incident_id, owner)
            con.executemany(
                "INSERT OR IGNORE INTO cases (incident_id, booking, stage, status) VALUES (?,?,'traced','waiting')",
                [(incident_id, ref) for ref in refs])
            con.execute("UPDATE incidents SET traced = 1, status = 'running' WHERE id = ?", (incident_id,))
            con.execute("INSERT INTO events (incident_id, agent, stage, say, at) VALUES (?,?,?,?,?)",
                        (incident_id, "Tracer", "traced", say, time.time()))

    @staticmethod
    def _case(r: sqlite3.Row) -> Case:
        return Case(r["id"], r["incident_id"], r["booking"], r["stage"], r["status"], json.loads(r["data"]), r["version"])

    def cases(self, incident_id: int, stage: str | None = None) -> list[Case]:
        if stage is None:
            rows = self.con.execute("SELECT * FROM cases WHERE incident_id = ? ORDER BY id", (incident_id,))
        else:
            rows = self.con.execute("SELECT * FROM cases WHERE incident_id = ? AND stage = ? ORDER BY id",
                                    (incident_id, stage))
        return [self._case(r) for r in rows]

    def board(self, incident_id: int) -> list[tuple[str, str, bool]]:
        """Just enough to draw the squares: (booking, status, suspicious) in a fixed order."""
        return [(r["booking"], r["status"], bool(r["suspicious"])) for r in self.con.execute(
            "SELECT booking, status, json_extract(data, '$.suspicious') AS suspicious FROM cases "
            "WHERE incident_id = ? ORDER BY id", (incident_id,))]

    def case_version(self, incident_id: int, booking: str) -> int | None:
        row = self.con.execute("SELECT version FROM cases WHERE incident_id = ? AND booking = ?", (incident_id, booking)).fetchone()
        return row["version"] if row else None

    def case_for(self, incident_id: int, booking: str) -> Case:
        row = self.con.execute("SELECT * FROM cases WHERE incident_id = ? AND booking = ?", (incident_id, booking)).fetchone()
        if row is None:
            raise LookupError(booking)
        return self._case(row)

    def case(self, case_id: int) -> Case:
        row = self.con.execute("SELECT * FROM cases WHERE id = ?", (case_id,)).fetchone()
        if row is None:
            raise LookupError(f"case {case_id}")
        return self._case(row)

    def advance(self, moves: Sequence[tuple[Case, Step]], owner: str | None) -> None:
        """Commit new stages and their trace events together. `owner` is None for a person."""
        if not moves:
            return
        now = time.time()
        with self.tx() as con:
            if owner is not None:
                self._check_lease(con, moves[0][0].incident_id, owner)
            for case, step in moves:
                if step.stage not in TRANSITIONS[case.stage]:
                    raise ValueError(f"{case.stage} -> {step.stage} is not a legal move")
                data = {**case.data, **step.data}
                cursor = con.execute(
                    "UPDATE cases SET stage = ?, status = ?, data = ?, version = version + 1 "
                    "WHERE id = ? AND version = ?",
                    (step.stage, step.status, json.dumps(data), case.id, case.version))
                if cursor.rowcount != 1:
                    raise StaleCase(f"case {case.id} moved while {step.agent} was working on it")
                con.execute(
                    "INSERT INTO events (incident_id, case_id, booking, agent, stage, say, at) VALUES (?,?,?,?,?,?,?)",
                    (case.incident_id, case.id, case.booking, step.agent, step.stage, step.say, now))
            if owner is None:
                # Fresh work for a finished incident: a worker has to pick it up again.
                con.execute("UPDATE incidents SET status = 'open' WHERE id = ? AND status = 'finished' AND EXISTS "
                            "(SELECT 1 FROM cases WHERE incident_id = incidents.id AND stage = 'approved')",
                            (moves[0][0].incident_id,))
        for case, step in moves:
            case.stage, case.status, case.version = step.stage, step.status, case.version + 1
            case.data = {**case.data, **step.data}

    def check_lease(self, incident_id: int, owner: str) -> None:
        """Raises LeaseLost. Asked just before anything leaves for the provider."""
        self._check_lease(self.con, incident_id, owner)

    def finish(self, incident_id: int, owner: str) -> bool:
        """Mark the incident finished, unless new work arrived in the meantime."""
        marks = ",".join("?" * len(ACTIVE))
        with self.tx() as con:
            self._check_lease(con, incident_id, owner)
            cursor = con.execute(
                f"UPDATE incidents SET status = 'finished' WHERE id = ? AND NOT EXISTS "
                f"(SELECT 1 FROM cases WHERE incident_id = ? AND stage IN ({marks}))",
                (incident_id, incident_id, *ACTIVE))
            return cursor.rowcount == 1

    def add_usage(self, incident_id: int | None, agent: str, provider: str, calls: int, cache_hits: int,
                  tokens_in: int, tokens_out: int) -> None:
        with self.tx() as con:
            con.execute("INSERT INTO usage (incident_id, agent, provider, calls, cache_hits, tokens_in, tokens_out, at) "
                        "VALUES (?,?,?,?,?,?,?,?)",
                        (incident_id, agent, provider, calls, cache_hits, tokens_in, tokens_out, time.time()))

    def usage(self, incident_id: int) -> dict[str, int]:
        row = self.con.execute(
            "SELECT COALESCE(SUM(calls), 0) AS calls, COALESCE(SUM(cache_hits), 0) AS saved, "
            "COALESCE(SUM(tokens_in + tokens_out), 0) AS tokens FROM usage WHERE incident_id = ?", (incident_id,)).fetchone()
        return dict(row)

    def events(self, incident_id: int, after: int = 0, limit: int = 500) -> list[dict[str, Any]]:
        rows = self.con.execute(
            "SELECT id, case_id, booking, agent, stage, say, at FROM events "
            "WHERE incident_id = ? AND id > ? ORDER BY id DESC LIMIT ?", (incident_id, after, limit))
        return [dict(r) for r in rows][::-1]

    def case_events(self, case_id: int) -> list[dict[str, Any]]:
        rows = self.con.execute("SELECT id, agent, stage, say, at FROM events WHERE case_id = ? ORDER BY id", (case_id,))
        return [dict(r) for r in rows]
