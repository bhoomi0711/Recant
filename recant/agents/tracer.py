"""Finds everyone handled while the rule was wrong, then rules out those it could not have affected."""

from __future__ import annotations

from collections.abc import Mapping

from recant.agents.context import Context
from recant.domain import Decision
from recant.policy import could_change
from recant.replay import Replayer
from recant.store import BookingFile, Case, Step

NAME = "Tracer"


def affected(files: Mapping[str, BookingFile], replayer: Replayer) -> dict[str, BookingFile]:
    """Bookings where at least one decision used the wrong value, keeping only those decisions."""
    result = {}
    for ref, file in files.items():
        flight = file.booking.flight
        hit = tuple(d for d in file.decisions if replayer.saw_wrong_value(d, flight))
        if hit:
            result[ref] = BookingFile(file.booking, hit)
    return result


def in_doubt(file: BookingFile, replayer: Replayer) -> list[Decision]:
    flight = file.booking.flight
    return [d for d in file.decisions
            if could_change(flight, replayer.facts_before(d, flight), replayer.facts_now(d, flight), d.decided_at.date())]


def screen(ctx: Context, case: Case) -> Step | None:
    """Close the case if no possible message could change the outcome. None means keep going."""
    if in_doubt(ctx.files[case.booking], ctx.replayer):
        return None
    return Step(NAME, "closed", "ruled_out", "Ruled out: the wrong rule could not have changed this answer")
