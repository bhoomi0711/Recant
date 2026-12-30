"""Works out the remedy: the difference, a correction email, or nothing."""

from __future__ import annotations

from recant.agents.context import Context, readings_of
from recant.domain import euros
from recant.store import Case, Step

NAME = "Planner"


def plan(ctx: Context, case: Case, paid_cents: int) -> Step:
    # Replayed again rather than trusted from the case, because another incident may have
    # corrected a second rule since.
    verdict = ctx.replayer.verdict(ctx.files[case.booking], readings_of(case))
    amount = max(0, verdict.due_cents - paid_cents)
    data = {"verdict": verdict.as_dict(),
            "plan": {"remedy": "pay" if amount else "email", "due_cents": verdict.due_cents,
                     "paid_cents": paid_cents, "amount_cents": amount}}
    if amount and paid_cents:
        say = f"{euros(verdict.due_cents)} is due and {euros(paid_cents)} was already paid, so {euros(amount)} is owed"
    elif amount:
        say = f"{euros(amount)} is owed"
    elif verdict.due_cents:
        say = f"{euros(verdict.due_cents)} was already paid, so only a correction email is needed"
    else:
        say = "No money is due, but the passenger was told the wrong thing. A correction email is needed"
    return Step(NAME, "planned", "working", say, data)
