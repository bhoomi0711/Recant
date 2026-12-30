"""The knowledge base facts: their names, how to say them, and the history of each."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime

from recant.domain import Facts, FactValue, euros

LABELS: dict[str, str] = {
    "claim_deadline_months": "Time limit for claims",
    "storm_hotel_nights": "Hotel nights in a storm or other extraordinary event",
    "min_delay_minutes": "Minimum delay for compensation, flights up to 3,500 km",
    "long_delay_cents": "Compensation for long flights 3 to 4 hours late",
}
FACT_KEYS: tuple[str, ...] = tuple(LABELS)


def say(key: str, value: FactValue) -> str:
    """A value as a support manager would say it."""
    if key == "claim_deadline_months":
        assert value is not None
        return f"{value // 12} years" if value >= 24 and value % 12 == 0 else f"{value} months"
    if key == "storm_hotel_nights":
        return "No fixed limit" if value is None else f"{value} nights"
    if key == "min_delay_minutes":
        assert value is not None
        return f"{value / 60:g} hours"
    if key == "long_delay_cents":
        assert value is not None
        return euros(value)
    raise KeyError(key)


@dataclass(frozen=True, slots=True)
class FactVersion:
    key: str
    version: int
    value: FactValue
    valid_from: datetime
    note: str


class FactHistory:
    """What the knowledge base said at any moment."""

    def __init__(self, versions: Iterable[FactVersion]) -> None:
        self._by_key: dict[str, list[FactVersion]] = {key: [] for key in FACT_KEYS}
        for version in sorted(versions, key=lambda v: (v.key, v.version)):
            self._by_key[version.key].append(version)

    def versions(self, key: str) -> list[FactVersion]:
        return list(self._by_key[key])

    def at(self, key: str, moment: datetime) -> FactVersion:
        live = [v for v in self._by_key[key] if v.valid_from <= moment]
        if not live:
            raise LookupError(f"{key} had no value at {moment}")
        return live[-1]

    def facts_at(self, moment: datetime) -> Facts:
        return Facts(**{key: self.at(key, moment).value for key in FACT_KEYS})  # type: ignore[arg-type]
