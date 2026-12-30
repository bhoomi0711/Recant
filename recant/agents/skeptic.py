"""Looks for a reason not to act. It can send a case to a person, and can never raise an amount."""

from __future__ import annotations

from collections import Counter

from recant import figures, reader_rules
from recant.agents.context import Context, hold, readings_of
from recant.domain import euros
from recant.reading import Reading
from recant.store import Case, Step

NAME = "Skeptic"


def _code_objection(ctx: Context, case: Case, readings: dict[int, Reading], spent_cents: int) -> str | None:
    if case.data.get("suspicious"):
        return f"the message contains an instruction to the system: “{case.data['suspicious']}”"
    conflict = _different_costs(ctx, case, readings)
    if conflict:  # checked even when nothing seems owed, because this is how an underpayment would hide
        return conflict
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
        if expenses != sum(q.value for q in reading.costs):
            return "the expenses do not add up to the figures quoted from the message"
        unbacked = reading.without_receipt(decision.receipts)
        if unbacked:
            return f"no receipt matches the {euros(unbacked[0].value)} claimed"
        meals, days = reading.claim.meals_cents, 1 + (reading.claim.hotel_nights or 0)
        if meals > ctx.limits.meals_per_day_cents * days:
            return f"meals of {euros(meals)} are above the {euros(ctx.limits.meals_per_day_cents)} a day automatic limit"
        if expenses > ctx.limits.expenses_cents:
            return f"expenses of {euros(expenses)} are above the {euros(ctx.limits.expenses_cents)} automatic limit"
    if amount > ctx.limits.remedy_cents:
        return f"{euros(amount)} is above the {euros(ctx.limits.remedy_cents)} limit for one booking"
    if spent_cents + amount > ctx.limits.incident_cents:
        return f"this would pass the {euros(ctx.limits.incident_cents)} budget for one incident"
    return None


def _different_costs(ctx: Context, case: Case, readings: dict[int, Reading]) -> str | None:
    """Several requests are one journey, and normally repeat the same costs. If one names a cost that
    another leaves out, both may be owed, and paying only the larger would quietly underpay."""
    named: list[Counter[tuple[str, int]]] = []
    for decision in ctx.requests(case.booking):
        reading = readings.get(decision.id) or reader_rules.read(decision.message, ctx.files[case.booking].booking.words)
        if not reading.sure and figures.money(decision.message)[0]:
            return "another message on this booking has a cost that the rules could not read"
        if reading.claim.is_claim and reading.costs:
            named.append(Counter((q.kind, q.value) for q in reading.costs))
    together: Counter[tuple[str, int]] = Counter()
    for costs in named:
        together |= costs
    return "this passenger named different costs in different messages, so more may be owed" if named and together not in named else None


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
