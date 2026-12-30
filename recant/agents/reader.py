"""Turns a passenger's message into a typed claim. Rules first, a model only when they are unsure."""

from __future__ import annotations

from recant import reader_rules
from recant.agents.context import Context, hold
from recant.agents.tracer import in_doubt
from recant.reading import Reading
from recant.safety import suspicious_phrase
from recant.store import Case, Step

NAME = "Reader"


def read(ctx: Context, case: Case) -> Step:
    file = ctx.files[case.booking]
    readings: dict[str, dict[str, object]] = {}
    suspicious: str | None = None
    unsure: str | None = None
    by_model = False
    for decision in in_doubt(file, ctx.replayer):
        reading: Reading | None = reader_rules.read(decision.message)
        phrase = suspicious_phrase(decision.message)
        suspicious = suspicious or phrase
        if not reading.sure and phrase is None and ctx.brain is not None:
            # A message that tries to give instructions is never shown to a model.
            answer = ctx.brain.read(decision.message)
            if answer is not None:
                reading, by_model = answer, True
        readings[str(decision.id)] = reading.as_dict()
        if not reading.sure:
            unsure = unsure or reading.doubts[0]
    data = {"readings": readings, "suspicious": suspicious}
    if suspicious:
        return hold(NAME, f"the message contains an instruction to the system: “{suspicious}”", **data)
    if unsure:
        return hold(NAME, f"the rules {unsure}, and no model reading was available", **data)
    how = "a model read the message" if by_model else "the rules read the message with confidence"
    return Step(NAME, "read", "working", f"In doubt, so {how}", data)
