"""The typed vocabulary the other modules share. Nothing here does any I/O."""

from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from datetime import date, datetime
from enum import StrEnum
from typing import Any

FactValue = int | None


class OutcomeKind(StrEnum):
    PAID = "paid"
    DENIED = "denied"
    INFO = "info"


@dataclass(frozen=True, slots=True)
class Flight:
    flight_date: date
    distance_km: int
    delay_minutes: int
    cancelled: bool
    extraordinary: bool


@dataclass(frozen=True, slots=True)
class Claim:
    """What a passenger asked for. `hotel_nights` is None when the message never said."""

    is_claim: bool
    meals_cents: int = 0
    hotel_cents: int = 0
    hotel_nights: int | None = None


@dataclass(frozen=True, slots=True)
class Facts:
    """The four knowledge base values the policy depends on."""

    claim_deadline_months: int
    storm_hotel_nights: int | None  # None means no fixed limit
    min_delay_minutes: int
    long_delay_cents: int

    def with_value(self, key: str, value: FactValue) -> Facts:
        return replace(self, **{key: value})  # type: ignore[arg-type]

    def get(self, key: str) -> FactValue:
        return getattr(self, key)

    def as_dict(self) -> dict[str, FactValue]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class Outcome:
    """Someone is affected only if one of these three values changes."""

    kind: OutcomeKind
    amount_cents: int
    qualifies: bool

    def as_dict(self) -> dict[str, Any]:
        return {"kind": str(self.kind), "amount_cents": self.amount_cents, "qualifies": self.qualifies}


@dataclass(frozen=True, slots=True)
class Booking:
    ref: str
    passenger: str
    email: str
    origin: str
    destination: str
    cause: str
    flight: Flight

    @property
    def words(self) -> frozenset[str]:
        """Words a passenger may use that belong to this booking: their name, the two cities and the cause."""
        return frozenset(f"{self.passenger} {self.origin} {self.destination} {self.cause}".lower().split())


@dataclass(frozen=True, slots=True)
class Decision:
    id: int
    booking: str
    decided_at: datetime
    message: str
    receipts: tuple[int, ...]  # the total on each receipt in cents, as recorded by the airline's claim form
    reply: str
    outcome: Outcome
    facts: Facts | None  # None when the support agent failed to log what it used


def euros(cents: int) -> str:
    """€277 for whole euros, €27.50 otherwise."""
    whole, rest = divmod(abs(cents), 100)
    text = f"€{whole:,}" + (f".{rest:02d}" if rest else "")
    return f"-{text}" if cents < 0 else text
