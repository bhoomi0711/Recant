"""Looks for a reason not to act. It can send a case to a person, and can never raise an amount."""

from __future__ import annotations

from recant.agents.context import Context, hold, readings_of
from recant.domain import euros
from recant.reading import Reading
from recant.store import Case, Step

NAME = "Skeptic"


def _code_objection(ctx: Context, case: Case, readings: dict[int, Reading], spent_cents: int) -> str | None:
    if case.data.get("suspicious"):
        return f"the message contains an instruction to the system: “{case.data['suspicious']}”"
    amount = case.data["plan"]["amount_cents"]
    if not amount:
        return None
    earlier = case.data.get("approval", {})
    if earlier.get("by") == "person" and amount > earlier["amount_cents"]:
        return f"{euros(amount)} is now owed, more than the {euros(earlier['amount_cents'])} a person approved"
    for decision in ctx.files[case.booking].decisions:
        reading = readings.get(decision.id)
        if reading is None:
            continue
        expenses = reading.claim.meals_cents + reading.claim.hotel_cents
        costs = sum(q.kind in ("meals", "hotel") for q in reading.quotes)
        if expenses and decision.receipts < costs:
            return f"{costs} expense{'s' * (costs != 1)} claimed but {decision.receipts or 'no'} receipt{'s' * (decision.receipts != 1)} sent"
        if expenses > ctx.limits.expenses_cents:
            return f"expenses of {euros(expenses)} are above the {euros(ctx.limits.expenses_cents)} automatic limit"
    if amount > ctx.limits.remedy_cents:
        return f"{euros(amount)} is above the {euros(ctx.limits.remedy_cents)} limit for one booking"
    if spent_cents + amount > ctx.limits.incident_cents:
        return f"this would pass the {euros(ctx.limits.incident_cents)} budget for one incident"
    return None


def review(ctx: Context, case: Case, spent_cents: int) -> Step:
    readings = readings_of(case)
    objection = _code_objection(ctx, case, readings, spent_cents)
    if objection:
        return hold(NAME, objection)
    say = "Passed every check"
    for decision in ctx.files[case.booking].decisions:
        reading = readings.get(decision.id)
        if reading is None or reading.source == "rules":
            continue
        # A model read this one, so a different provider's model gets to argue against it.
        answer = ctx.brain.object_to(decision.message, reading, _summary(case)) if ctx.brain else None
        if answer is None:
            return hold(NAME, "a model read this message and no second model was available to check it")
        objects, reason = answer
        if objects:
            return hold(NAME, f"the second model objected: {reason}")
        say = "Passed every check, and a second model found no objection"
    amount = case.data["plan"]["amount_cents"]
    return Step(NAME, "approved", "working", say, {"approval": {"by": "code", "amount_cents": amount}})


def _summary(case: Case) -> str:
    plan = case.data["plan"]
    return f"total due {euros(plan['due_cents'])}, already paid {euros(plan['paid_cents'])}, to send {euros(plan['amount_cents'])}"
