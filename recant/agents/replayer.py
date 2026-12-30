"""Reproduces the original answer first. Only a reading that explains the past may change the future."""

from __future__ import annotations

from recant.agents.context import Context, hold, readings_of
from recant.domain import Decision, Flight, Outcome, OutcomeKind, euros
from recant.reading import Reading
from recant.store import Case, Step

NAME = "Replayer"


def describe(outcome: Outcome) -> str:
    if outcome.kind is OutcomeKind.PAID:
        return f"paid {euros(outcome.amount_cents)}"
    if outcome.kind is OutcomeKind.INFO:
        return "told they qualify" if outcome.qualifies else "told they do not qualify"
    return "refused, though owed care" if outcome.qualifies else "refused"


def _problem(ctx: Context, decision: Decision, flight: Flight, reading: Reading) -> str | None:
    """Why this reading cannot be used, or None if it explains the original answer."""
    if ctx.replayer.nights_matter(decision, flight, reading.claim):
        return "a hotel was claimed without a number of nights, and the number changes the amount"
    claim = reading.claim
    if claim.hotel_cents and claim.hotel_nights is None:
        claim = type(claim)(claim.is_claim, claim.meals_cents, claim.hotel_cents, 1)
    again = ctx.replayer.reproduce(decision, flight, claim)
    if again != decision.outcome:
        return f"the reading gives “{describe(again)}”, but the log says “{describe(decision.outcome)}”"
    return None


def replay(ctx: Context, case: Case) -> Step:
    file = ctx.files[case.booking]
    flight = file.booking.flight
    readings = readings_of(case)
    for decision in file.decisions:
        reading = readings.get(decision.id)
        if reading is None:
            continue
        problem = _problem(ctx, decision, flight, reading)
        # Rules that fail get one model reading. A model that fails gets one more try, told why.
        tries = 0 if problem is None or ctx.brain is None else 2 if reading.source == "rules" else 1
        for _ in range(tries):
            assert ctx.brain is not None
            told = problem if reading.source != "rules" else None
            answer = ctx.brain.read(decision.message, told)
            if answer is None or not answer.sure:
                break
            reading = answer
            problem = _problem(ctx, decision, flight, reading)
            if problem is None:
                break
        readings[decision.id] = reading
        if problem is not None:
            return hold(NAME, problem, readings={str(k): r.as_dict() for k, r in readings.items()})

    verdict = ctx.replayer.verdict(file, readings)
    data = {"readings": {str(k): r.as_dict() for k, r in readings.items()}, "verdict": verdict.as_dict()}
    then = describe(max((d.then for d in verdict.decisions), key=lambda o: (o.amount_cents, o.qualifies)))
    now = describe(max((d.now for d in verdict.decisions), key=lambda o: (o.amount_cents, o.qualifies)))
    if not verdict.changed:
        return Step(NAME, "closed", "unchanged", f"Same answer under both rules: {then}", data)
    if not verdict.improved:
        before = describe(max((d.before for d in verdict.decisions), key=lambda o: (o.amount_cents, o.qualifies)))
        return Step(NAME, "closed", "kept",
                    f"The wrong rule gives “{before}” and the right one “{now}”. Recant never takes money back", data)
    ceiling = (f". Another wrong rule inflates that, so the law's {euros(verdict.due_cents)} is used"
               if verdict.due_cents < verdict.replay_cents else "")
    return Step(NAME, "replayed", "working", f"Was {then}. Under the right rule: {now}{ceiling}", data)
