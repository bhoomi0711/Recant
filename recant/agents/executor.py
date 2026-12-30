"""Sends the payment and the email, and survives being cut off at any point.

The order matters. Before every attempt it asks the provider for our key, so a payment that went
through before a crash or a timeout is found rather than repeated. Each payment also states the total
it expects to have been paid already, so a payment by someone else makes the provider refuse ours.
"""

from __future__ import annotations

from recant import letters
from recant.agents.context import Context, hold, readings_of
from recant.domain import euros
from recant.provider.client import PaidMeanwhile, Payment, ProviderUnavailable, Uncertain
from recant.store import Case, Step

NAME = "Executor"


class _NeedsMore(Exception):
    """More is owed than was approved."""

    def __init__(self, amount_cents: int) -> None:
        self.amount_cents = amount_cents


def payment_key(booking: str, target_cents: int) -> str:
    """Means "bring this booking up to this total", so two incidents cannot stack payments."""
    return f"recant:{booking}:{target_cents}"


def email_key(booking: str, target_cents: int) -> str:
    """One correction per booking and total, whichever incident gets there first."""
    return f"{payment_key(booking, target_cents)}:email"


def execute(ctx: Context, case: Case) -> Step:
    file = ctx.files[case.booking]
    due = ctx.replayer.verdict(file, readings_of(case)).due_cents
    try:
        payment, adjusted = _bring_up_to(ctx, case, due)
        subject, body = letters.correction(file.booking, payment.amount_cents if payment else 0, due)
        mail = email_key(case.booking, due)
        _send_email(ctx, mail, case.booking, file.booking.email, subject, body)
    except _NeedsMore as more:
        approved = case.data["approval"]["amount_cents"]
        return Step(NAME, "replayed", "working",
                    f"{euros(more.amount_cents)} is now owed but only {euros(approved)} was approved, so it goes back for review")
    except (Uncertain, ProviderUnavailable):
        return hold(NAME, "the payment provider did not confirm. Recant will look for the payment before trying again")
    # Two incidents can owe a booking the same total. The provider's record says which one paid it.
    mine = payment is not None and payment.note == reference(case.incident_id)
    sent = payment.amount_cents if payment and mine else 0
    if payment and not mine:
        say = f"Another incident already sent {euros(payment.amount_cents)}, so nothing more is due"
    else:
        say = f"Sent {euros(sent)} and a correction email" if sent else "Sent a correction email"
    if adjusted:
        say += ". A staff member had paid in the meantime, so the amount was recalculated"
    return Step(NAME, "executed", "working", say,
                {"sent": {"amount_cents": sent, "due_cents": due, "email_key": mail,
                          "payment_key": payment.key if payment and mine else None}})


def reference(incident_id: int) -> str:
    return f"Correction, incident {incident_id}"


def _bring_up_to(ctx: Context, case: Case, due_cents: int) -> tuple[Payment | None, bool]:
    if not due_cents:
        return None, False
    key, approved, adjusted = payment_key(case.booking, due_cents), case.data["approval"]["amount_cents"], False
    for attempt in range(ctx.limits.payment_attempts):
        done = ctx.provider.find_payment(key)
        if done:
            return done, adjusted
        paid = ctx.provider.record(case.booking).paid_cents
        amount = due_cents - paid
        if amount <= 0:
            return None, adjusted
        if amount > approved:
            raise _NeedsMore(amount)
        ctx.still_ours()
        try:
            return ctx.provider.pay(key, case.booking, amount, paid, reference(case.incident_id)), adjusted
        except PaidMeanwhile:
            adjusted = True
        except Uncertain:
            ctx.provider.pause(attempt)
    done = ctx.provider.find_payment(key)  # the last attempt may have gone through unheard
    if done:
        return done, adjusted
    raise Uncertain(key)


def _send_email(ctx: Context, key: str, booking: str, recipient: str, subject: str, body: str) -> None:
    for attempt in range(ctx.limits.payment_attempts):
        ctx.still_ours()
        try:
            return ctx.provider.send_email(key, booking, recipient, subject, body)
        except Uncertain:
            ctx.provider.pause(attempt)  # the key is unique, so sending again cannot duplicate it
    raise Uncertain(key)
