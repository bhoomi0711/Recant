"""What every agent is given. Loaded once per incident, not once per booking."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol

from recant.domain import Decision
from recant.provider.client import ProviderClient
from recant.reading import Reading
from recant.replay import Replayer
from recant.settings import Limits
from recant.store import BookingFile, Case, Incident, Step


class Brain(Protocol):
    """The two things a model may do during a repair. Neither returns an amount to pay."""

    def read(self, message: str, mismatch: str | None = None) -> Reading | None:
        """A checked reading, or None when no model gave a valid answer."""

    def object_to(self, message: str, reading: Reading, summary: str) -> tuple[bool, str] | None:
        """A second provider's objection and reason, or None when it could not answer."""


@dataclass(slots=True)
class Context:
    incident: Incident
    files: Mapping[str, BookingFile]
    replayer: Replayer
    provider: ProviderClient
    limits: Limits
    brain: Brain | None = None
    requests: Callable[[str], Sequence[Decision]] = lambda _: ()  # everything a booking ever asked, not only in this incident
    still_ours: Callable[[], None] = lambda: None  # raises LeaseLost if another worker has taken over


def readings_of(case: Case) -> dict[int, Reading]:
    return {int(key): Reading.from_dict(raw) for key, raw in case.data.get("readings", {}).items()}


def hold(agent: str, reason: str, **data: object) -> Step:
    """Hand the case to a person, always with a reason they can act on."""
    return Step(agent, "held", "needs_person", f"Needs a person: {reason}", {**data, "hold_reason": reason})
