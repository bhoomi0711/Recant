"""What a person can do with a held case: approve what the server worked out, or take no action."""

from __future__ import annotations

from dataclasses import dataclass

from recant.agents.context import readings_of
from recant.domain import Claim, euros
from recant.provider.client import ProviderClient
from recant.reading import Reading
from recant.replay import Replayer
from recant.store import Case, Step, Store


class NothingToApprove(RuntimeError):
    """Recant could not work out an amount, so there is nothing for a person to approve here."""


@dataclass(frozen=True, slots=True)
class Proposal:
    amount_cents: int
    due_cents: int
    paid_cents: int
    partial: bool  # leaves out expenses that nobody could read with confidence


def _usable(reading: Reading, replayer: Replayer, nights_matter: bool) -> tuple[Reading, bool]:
    """Drop expenses we could not read. Compensation does not depend on them."""
    if reading.sure and not nights_matter:
        return reading, False
    return Reading(Claim(reading.claim.is_claim), (), reading.source, (), reading.saved), True


def propose(store: Store, provider: ProviderClient, case: Case) -> tuple[Proposal, dict[str, object]]:
    """Recalculated from the database and the provider every time. Nothing comes from the browser."""
    incident = store.incident(case.incident_id)
    others = frozenset(i.fact for i in store.incidents() if i.id != incident.id)
    replayer = Replayer(incident, others, store.history(), store.law())
    file = store.file(case.booking, incident.started_at, incident.ended_at)
    readings: dict[int, Reading] = {}
    partial = False
    for decision in file.decisions:
        reading = readings_of(case).get(decision.id)
        if reading is None:
            continue
        if any("claim or a question" in doubt for doubt in reading.doubts):
            # Only the log can say which it was, and only when it reproduces.
            reading = Reading(Claim(str(decision.outcome.kind) != "info"), (), reading.source, ("unread",), reading.saved)
        matters = replayer.nights_matter(decision, file.booking.flight, reading.claim)
        readings[decision.id], dropped = _usable(reading, replayer, matters)
        partial = partial or dropped
    verdict = replayer.verdict(file, readings)
    if not verdict.improved:
        raise NothingToApprove(case.booking)
    paid = provider.balances([case.booking])[case.booking]
    proposal = Proposal(max(0, verdict.due_cents - paid), verdict.due_cents, paid, partial)
    data: dict[str, object] = {
        "readings": {str(k): r.as_dict() for k, r in readings.items()}, "verdict": verdict.as_dict(),
        "plan": {"remedy": "pay" if proposal.amount_cents else "email", "due_cents": proposal.due_cents,
                 "paid_cents": paid, "amount_cents": proposal.amount_cents},
        "approval": {"by": "person", "amount_cents": proposal.amount_cents, "partial": partial}}
    return proposal, data


def approve(store: Store, provider: ProviderClient, case: Case) -> Proposal:
    proposal, data = propose(store, provider, case)
    what = f"up to {euros(proposal.amount_cents)}" if proposal.amount_cents else "a correction email"
    store.advance([(case, Step("Person", "approved", "working", f"A person approved {what}", data))], None)
    return proposal


def dismiss(store: Store, case: Case) -> None:
    store.advance([(case, Step("Person", "closed", "no_action", "A person decided to take no action"))], None)
