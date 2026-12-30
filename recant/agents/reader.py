"""Turns a passenger's message into a typed claim. Rules first, a model only when they are unsure."""

from __future__ import annotations

from recant import reader_rules
from recant.agents.context import Context, hold
from recant.agents.tracer import in_doubt
from recant.domain import euros
from recant.reading import Reading
from recant.safety import suspicious_phrase
from recant.store import Case, Step

NAME = "Reader"


def _gist(reading: Reading) -> str:
    claim = reading.claim
    costs = [f"{euros(claim.meals_cents)} for meals"] if claim.meals_cents else []
    if claim.hotel_cents:
        nights = f" for {claim.hotel_nights} night{'s' * (claim.hotel_nights != 1)}" if claim.hotel_nights else ""
        costs.append(f"{euros(claim.hotel_cents)} for a hotel{nights}")
    kind = "a claim" if claim.is_claim else "a question"
    return f"{kind}, with {' and '.join(costs)}" if costs else kind


def read(ctx: Context, case: Case) -> Step:
    file = ctx.files[case.booking]
    readings: dict[str, dict[str, object]] = {}
    suspicious: str | None = None
    unsure: str | None = None
    by_model = False
    for decision in in_doubt(file, ctx.replayer):
        reading = reader_rules.read(decision.message, file.booking.words)
        phrase = suspicious_phrase(decision.message)
        suspicious = suspicious or phrase
        if not reading.sure and phrase is None and ctx.brain is not None:
            # A message that tries to give instructions is never shown to a model.
            answer = ctx.brain.read(decision.message)
            if answer is not None:
                reading, by_model = answer, True
        readings[str(decision.id)] = reading.as_dict()
        if not reading.sure:
            who = "the rules" if reading.source == "rules" else "the model"
            unsure = unsure or f"{who} {reading.doubts[0]}"
    data = {"readings": readings, "suspicious": suspicious}
    if suspicious:
        return hold(NAME, f"the message contains an instruction to the system: “{suspicious}”", **data)
    if unsure:
        return hold(NAME, unsure + ("" if by_model else ", and no model reading was available"), **data)
    who = "A model" if by_model else "The rules"
    return Step(NAME, "read", "working", f"{who} read this as {_gist(Reading.from_dict(list(readings.values())[-1]))}", data)
