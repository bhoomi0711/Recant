"""Small building blocks for the tests."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path

from recant.agents.context import Brain
from recant.agents.investigator import find_fault
from recant.clock import DEMO_NOW
from recant.demo.generate import KB_HISTORY
from recant.domain import Booking, Claim, Decision, Facts, Flight, euros
from recant.facts import FactHistory
from recant.law import STANDARD_ROWS, LawTable
from recant.pipeline import Pipeline
from recant.policy import decide
from recant.provider.client import ProviderClient, in_process
from recant.provider.sandbox import Sandbox
from recant.scoring import Score, score
from recant.settings import Limits
from recant.store import Case, Store

LAW = LawTable(STANDARD_ROWS)
RIGHT = LAW.facts(date(2026, 12, 1))
WRONG = {"claim_deadline_months": 9, "storm_hotel_nights": 3, "min_delay_minutes": 240, "long_delay_cents": 60_000}


class Airline:
    """One workspace with helpers to open and run incidents in this process."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.store = Store(root / "recant.db")
        self.sandbox = Sandbox(root / "provider.db")
        self.provider: ProviderClient = in_process(self.sandbox)

    def open(self, fact: str) -> int:
        fault = find_fault(fact, self.store.history(), self.store.law())
        assert fault is not None
        return self.store.open_incident(fault.fact, fault.wrong, fault.right, fault.since, fault.until or DEMO_NOW, "test")

    def run(self, incident_id: int, *, owner: str = "tester", brain: Brain | None = None, limits: Limits = Limits(),
            provider: ProviderClient | None = None) -> None:
        assert self.store.acquire(incident_id, owner, 60)
        Pipeline(self.store, provider or self.provider, incident_id, owner, brain=brain, limits=limits).run()
        self.store.release(incident_id, owner)

    def score(self, incident_id: int) -> Score:
        return score(self.store, self.provider.summary(), incident_id, self.root / "answer_key.json")

    def case(self, incident_id: int, ref: str) -> Case:
        return next(c for c in self.store.cases(incident_id) if c.booking == ref)

    def paid(self, ref: str) -> int:
        return self.provider.record(ref).paid_cents

    def ours(self) -> list[tuple[str, int]]:
        return [(p.key, p.amount_cents) for p in self.provider.summary().payments if p.sent_by == "recant"]


@dataclass(frozen=True)
class One:
    """A single booking, described the way the worked examples describe it."""

    km: int
    delay: int
    wrong: dict[str, int | None]
    message: str
    claim: Claim
    flown: date
    asked: datetime = datetime(2026, 12, 10, 12, 0)
    cancelled: bool = False
    storm: bool = False
    receipts: tuple[int, ...] | None = None  # by default, one for each cost
    earlier: tuple[tuple[datetime, str, Claim, tuple[int, ...]], ...] = ()  # earlier requests, decided by the right rules
    staff_paid: int = 0
    log_facts: bool = True


def small_airline(root: Path, *cases: One) -> Airline:
    """An airline holding only the given bookings, named B1, B2 and so on."""
    root.mkdir(parents=True, exist_ok=True)
    store = Store.create(root / "recant.db")
    box = Sandbox.create(root / "provider.db")
    store.add_law(STANDARD_ROWS)
    store.add_facts(KB_HISTORY)
    bookings, decisions, payments = [], [], []
    for n, one in enumerate(cases, start=1):
        ref = f"B{n}"
        flight = Flight(one.flown, one.km, one.delay, one.cancelled, one.storm)
        bookings.append(Booking(ref, "Test Passenger", f"{ref.lower()}@example.com", "Dublin", "Geneva",
                                "storm" if one.storm else "technical fault", flight))
        facts: Facts = RIGHT
        for key, value in one.wrong.items():
            facts = facts.with_value(key, value)
        for when, message, claim, receipts in one.earlier:
            first = decide(flight, claim, RIGHT, when.date())
            decisions.append(Decision(len(decisions) + 1, ref, when, message, receipts, "reply", first, RIGHT))
            payments.append((f"earlier:{ref}", ref, first.amount_cents, "airline", "Original claim", 0.0))
        outcome = decide(flight, one.claim, facts, one.asked.date())
        receipts = one.receipts if one.receipts is not None else tuple(c for c in (one.claim.meals_cents, one.claim.hotel_cents) if c)
        decisions.append(Decision(len(decisions) + 1, ref, one.asked, one.message, receipts, "reply", outcome, facts if one.log_facts else None))
        if outcome.amount_cents:
            payments.append((f"original:{n}", ref, outcome.amount_cents, "airline", "Original claim", 0.0))
        if one.staff_paid:
            payments.append((f"goodwill:{ref}", ref, one.staff_paid, "staff", "Goodwill payment", 0.0))
    store.add_bookings(bookings)
    store.add_decisions(decisions)
    box.record_history(payments)
    store.close()
    box.close()
    return Airline(root)


def months_before(day: datetime, days: int) -> date:
    return (day - timedelta(days=days)).date()


__all__ = ["LAW", "RIGHT", "WRONG", "Airline", "FactHistory", "One", "euros", "small_airline"]
