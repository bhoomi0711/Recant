"""Every limit in one place, so a reviewer can see what Recant may do without a person."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Limits:
    remedy_cents: int = 80_000  # most that may be sent to one booking without a person
    expenses_cents: int = 60_000  # current law says "reasonable", so above this a person judges
    meals_per_day_cents: int = 10_000  # the law ties meals to the waiting time
    incident_cents: int = 2_500_000  # most one incident may send without a person
    payment_attempts: int = 6
    investigation_calls: int = 8
    incident_calls: int = 40
    daily_calls_per_provider: int = 100


@dataclass(frozen=True, slots=True)
class Pace:
    """Deliberate slowness for the live demo. Zero everywhere else."""

    payment_seconds: float = 0.0
    screening_seconds: float = 0.0


DEMO_PACE = Pace(payment_seconds=0.75, screening_seconds=0.06)
LEASE_SECONDS = 6.0
HEARTBEAT_SECONDS = 1.5
