"""The law table and the policy, before any pipeline is involved."""

from __future__ import annotations

import random
from datetime import date, timedelta

import pytest

from recant.clock import add_months
from recant.domain import Claim, Facts, Flight, Outcome, OutcomeKind
from recant.law import STANDARD_ROWS
from recant.policy import NightsUnknown, could_change, decide
from tests.helpers import LAW, RIGHT, WRONG

ASKED = date(2026, 12, 10)
ELEVEN_MONTHS_AGO = date(2026, 1, 10)


def flight(km: int, delay: int, flown: date = ELEVEN_MONTHS_AGO, cancelled: bool = False, storm: bool = False) -> Flight:
    return Flight(flown, km, delay, cancelled, storm)


def paid(cents: int) -> Outcome:
    return Outcome(OutcomeKind.PAID, cents, True)


REFUSED = Outcome(OutcomeKind.DENIED, 0, False)
WORKED = [
    # name, flight, claim, wrong fact, told at the time, correct
    ("late, eleven months ago, with a meal", flight(1200, 270), Claim(True, 2700), "claim_deadline_months", REFUSED, paid(27700)),
    ("medium flight 3.5 hours late", flight(2000, 210, date(2026, 11, 30)), Claim(True), "min_delay_minutes",
     Outcome(OutcomeKind.DENIED, 0, True), paid(40000)),
    ("storm, five nights", flight(900, 0, date(2026, 11, 20), True, True), Claim(True, 6000, 50000, 5), "storm_hotel_nights",
     paid(36000), paid(56000)),
    ("long flight 3.5 hours late", flight(5000, 210, date(2026, 11, 20)), Claim(True), "long_delay_cents", paid(60000), paid(30000)),
    ("only asking", flight(1200, 270), Claim(False), "claim_deadline_months", Outcome(OutcomeKind.INFO, 0, False),
     Outcome(OutcomeKind.INFO, 0, True)),
    ("1.5 hours late", flight(1200, 90), Claim(True), "claim_deadline_months", REFUSED, REFUSED),
]


@pytest.mark.parametrize(("name", "trip", "claim", "fact", "told", "correct"), WORKED, ids=[w[0] for w in WORKED])
def test_worked_example(name: str, trip: Flight, claim: Claim, fact: str, told: Outcome, correct: Outcome) -> None:
    assert decide(trip, claim, RIGHT.with_value(fact, WRONG[fact]), ASKED) == told
    assert decide(trip, claim, RIGHT, ASKED) == correct


def test_nine_months_is_right_for_flights_after_the_new_law_applies() -> None:
    flown, asked = date(2027, 11, 1), date(2028, 9, 1)
    assert LAW.value("claim_deadline_months", flown) == 9
    assert decide(flight(1200, 270, flown), Claim(True), LAW.facts(flown), asked) == REFUSED


def test_the_flight_date_picks_the_law_and_not_the_publication_date() -> None:
    assert LAW.value("claim_deadline_months", date(2026, 10, 22)) == 72  # the day the new law entered into force
    assert LAW.value("claim_deadline_months", date(2027, 10, 22)) == 72  # the last day of the old rule
    assert LAW.value("claim_deadline_months", date(2027, 10, 23)) == 9  # the first day of the new one


def test_law_rows_never_overlap_or_leave_a_gap() -> None:
    for rule in Facts.__slots__:
        rows = sorted((r for r in STANDARD_ROWS if r.rule == rule), key=lambda r: r.applies_from)
        for old, new in zip(rows, rows[1:], strict=False):
            assert old.applies_to + timedelta(days=1) == new.applies_from
        assert all(r.published <= r.in_force <= r.applies_from for r in rows)


def test_the_last_day_counts_and_the_next_does_not() -> None:
    trip = flight(1200, 270, date(2026, 1, 31))
    facts = RIGHT.with_value("claim_deadline_months", 9)
    assert decide(trip, Claim(True), facts, date(2026, 10, 31)).kind is OutcomeKind.PAID
    assert decide(trip, Claim(True), facts, date(2026, 11, 1)).kind is OutcomeKind.DENIED


def test_calendar_months_clamp_to_the_end_of_the_month() -> None:
    assert add_months(date(2026, 1, 31), 1) == date(2026, 2, 28)
    assert add_months(date(2024, 2, 29), 72) == date(2030, 2, 28)
    assert add_months(date(2026, 5, 31), 9) == date(2027, 2, 28)


@pytest.mark.parametrize(("km", "delay", "cents"), [
    (1500, 180, 25000), (1501, 180, 40000), (3500, 180, 40000), (3501, 180, 30000), (3501, 239, 30000), (3501, 240, 60000),
    (1500, 179, 0), (3501, 179, 0)])
def test_compensation_boundaries(km: int, delay: int, cents: int) -> None:
    assert decide(flight(km, delay), Claim(True), RIGHT, ASKED).amount_cents == cents


@pytest.mark.parametrize(("km", "threshold"), [(1500, 120), (3500, 180), (3501, 240)])
def test_care_starts_at_the_threshold_for_the_distance(km: int, threshold: int) -> None:
    claim = Claim(True, 1000)
    assert decide(flight(km, threshold, storm=True), claim, RIGHT, ASKED) == paid(1000)
    assert decide(flight(km, threshold - 1, storm=True), claim, RIGHT, ASKED).amount_cents == 0


def test_storm_without_expenses_is_refused_but_still_qualifies_for_care() -> None:
    assert decide(flight(900, 0, cancelled=True, storm=True), Claim(True), RIGHT, ASKED) == Outcome(OutcomeKind.DENIED, 0, True)


def test_unknown_nights_are_never_guessed() -> None:
    trip = flight(900, 0, cancelled=True, storm=True)
    with pytest.raises(NightsUnknown):
        decide(trip, Claim(True, 0, 50000), RIGHT.with_value("storm_hotel_nights", 3), ASKED)
    assert decide(trip, Claim(True, 0, 50000), RIGHT, ASKED) == paid(50000)


def test_ruling_a_case_out_is_always_safe() -> None:
    """If `could_change` says no, then no message whatsoever changes the outcome."""
    rng = random.Random(5)
    ruled_out = 0
    for _ in range(4000):
        trip = Flight(ASKED - timedelta(days=rng.randint(1, 2400)), rng.randint(200, 7000), rng.randint(0, 600),
                      rng.random() < 0.2, rng.random() < 0.4)
        before = after = RIGHT
        for key, value in WRONG.items():
            if rng.random() < 0.5:
                before = before.with_value(key, value)
        for key in rng.sample(list(WRONG), rng.randint(1, 2)):
            after = before.with_value(key, RIGHT.get(key)) if after is RIGHT else after.with_value(key, RIGHT.get(key))
        if could_change(trip, before, after, ASKED):
            continue
        ruled_out += 1
        for _ in range(6):
            claim = Claim(rng.random() < 0.8, rng.choice((0, rng.randint(1, 30000))), rng.choice((0, rng.randint(1, 90000))),
                          rng.randint(1, 12))
            assert decide(trip, claim, before, ASKED) == decide(trip, claim, after, ASKED)
    assert ruled_out > 1000
