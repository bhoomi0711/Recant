"""Closes a case only when the provider's own records agree with what we believe we did."""

from __future__ import annotations

from recant.agents.context import Context, hold
from recant.domain import euros
from recant.provider.client import ProviderUnavailable
from recant.store import Case, Step

NAME = "Verifier"


def verify(ctx: Context, case: Case) -> Step:
    sent = case.data["sent"]
    try:
        record = ctx.provider.record(case.booking)
    except ProviderUnavailable:
        return hold(NAME, "the provider's records could not be read, so this repair is unconfirmed")
    problem = None
    if sent["payment_key"]:
        ours = [p for p in record.payments if p.key == sent["payment_key"]]
        if len(ours) != 1 or ours[0].amount_cents != sent["amount_cents"]:
            problem = "the payment on record does not match the one we sent"
    if record.paid_cents < sent["due_cents"]:
        problem = "the total paid is still below what is due"
    if not any(e["key"] == sent["email_key"] for e in record.emails):
        problem = "the correction email is not on record"
    if problem:
        return hold(NAME, problem)
    total = f"{euros(record.paid_cents)} paid in total" if record.paid_cents else "the email was delivered"
    return Step(NAME, "closed", "repaired", f"Checked against the provider's records: {total}")
