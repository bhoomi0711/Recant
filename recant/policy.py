"""The compensation policy: one pure function.

The support agent's original decision and Recant's replay both call `decide`. Because nothing else
differs between the two calls, any change in the outcome can only come from the facts.
"""

from __future__ import annotations

from datetime import date

from recant.clock import add_months
from recant.domain import Claim, Facts, Flight, Outcome, OutcomeKind

SHORT_KM, MEDIUM_KM = 1_500, 3_500
LONG_MIN_DELAY, LONG_FULL_DELAY = 180, 240


class NightsUnknown(ValueError):
    """A night limit applies but nobody said how many nights. Callers must not guess."""


def within_deadline(flight: Flight, facts: Facts, asked_on: date) -> bool:
    return asked_on <= add_months(flight.flight_date, facts.claim_deadline_months)


def compensation_cents(flight: Flight, facts: Facts) -> int:
    if flight.extraordinary:
        return 0
    if flight.distance_km > MEDIUM_KM:
        if flight.cancelled or flight.delay_minutes >= LONG_FULL_DELAY:
            return 60_000
        return facts.long_delay_cents if flight.delay_minutes >= LONG_MIN_DELAY else 0
    if not flight.cancelled and flight.delay_minutes < facts.min_delay_minutes:
        return 0
    return 25_000 if flight.distance_km <= SHORT_KM else 40_000


def care_is_due(flight: Flight) -> bool:
    """Meals and hotel are owed whatever the cause, once the wait is long enough."""
    if flight.distance_km <= SHORT_KM:
        threshold = 120
    elif flight.distance_km <= MEDIUM_KM:
        threshold = 180
    else:
        threshold = 240
    return flight.cancelled or flight.delay_minutes >= threshold


def expenses_cents(flight: Flight, claim: Claim, facts: Facts) -> int:
    if not care_is_due(flight):
        return 0
    hotel = claim.hotel_cents
    limit = facts.storm_hotel_nights
    if hotel and flight.extraordinary and limit is not None:
        if claim.hotel_nights is None:
            raise NightsUnknown
        if claim.hotel_nights > limit:
            hotel = hotel * limit // claim.hotel_nights
    return claim.meals_cents + hotel


def decide(flight: Flight, claim: Claim, facts: Facts, asked_on: date) -> Outcome:
    refused = OutcomeKind.DENIED if claim.is_claim else OutcomeKind.INFO
    if not within_deadline(flight, facts, asked_on):
        return Outcome(refused, 0, False)
    compensation = compensation_cents(flight, facts)
    qualifies = compensation > 0 or care_is_due(flight)
    if not claim.is_claim:
        return Outcome(OutcomeKind.INFO, 0, qualifies)
    amount = compensation + expenses_cents(flight, claim, facts)
    return Outcome(OutcomeKind.PAID if amount else refused, amount, qualifies)


# Readings at both extremes. If none of them changes the outcome, no message could, because each
# fact moves the result in one direction as expenses grow.
_EXTREMES = (
    Claim(is_claim=False),
    Claim(is_claim=True),
    Claim(is_claim=True, meals_cents=10_000_000, hotel_cents=10_000_000, hotel_nights=365),
)


def could_change(flight: Flight, before: Facts, after: Facts, asked_on: date) -> bool:
    """Can any reading of the message make the corrected facts matter? Needs no model call."""
    return any(
        decide(flight, claim, before, asked_on) != decide(flight, claim, after, asked_on)
        for claim in _EXTREMES
    )
