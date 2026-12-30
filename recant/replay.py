"""Replaying a booking's decisions, first with the old facts and then with the corrected ones."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from recant.domain import Claim, Decision, Facts, Flight, Outcome
from recant.facts import FactHistory
from recant.law import LawTable
from recant.policy import decide
from recant.reading import Reading
from recant.store import BookingFile, Incident

# When a message never says how many nights, try both ends. If they agree, the number is irrelevant.
_NIGHT_PROBES = (1, 365)


@dataclass(frozen=True, slots=True)
class Replayed:
    decision_id: int
    then: Outcome  # what the passenger was told
    before: Outcome  # with the other incidents' corrections, but not this one
    now: Outcome  # with this one as well
    lawful: Outcome  # with every rule as the law has it


@dataclass(frozen=True, slots=True)
class Verdict:
    decisions: tuple[Replayed, ...]
    told_cents: int
    due_cents: int
    replay_cents: int  # what the replay alone would give, before the ceiling below
    changed: bool
    improved: bool

    def as_dict(self) -> dict[str, Any]:
        return {
            "decisions": [{"id": d.decision_id, "then": d.then.as_dict(), "now": d.now.as_dict()} for d in self.decisions],
            "told_cents": self.told_cents, "due_cents": self.due_cents, "replay_cents": self.replay_cents,
            "changed": self.changed, "improved": self.improved,
        }


class Replayer:
    """Knows which facts applied to a decision, before and after the correction."""

    def __init__(self, incident: Incident, corrected: frozenset[str], history: FactHistory, law: LawTable) -> None:
        self.incident, self.history, self.law = incident, history, law
        self.corrected = corrected - {incident.fact}

    def facts_then(self, decision: Decision) -> Facts:
        """What the agent logged. If it logged nothing, what the knowledge base said at that moment."""
        return decision.facts or self.history.facts_at(decision.decided_at)

    def facts_now(self, decision: Decision, flight: Flight) -> Facts:
        """Change this incident's fact and any already corrected elsewhere. Leave the rest alone."""
        return self._correct(decision, flight, self.corrected | {self.incident.fact})

    def facts_before(self, decision: Decision, flight: Flight) -> Facts:
        """The other corrections alone. The gap between this and `facts_now` is this incident's doing,
        so a passenger already put right by another incident is not repaired, or written to, twice."""
        return self._correct(decision, flight, self.corrected)

    def _correct(self, decision: Decision, flight: Flight, keys: frozenset[str]) -> Facts:
        facts = self.facts_then(decision)
        for key in keys:
            facts = facts.with_value(key, self.law.value(key, flight.flight_date))
        return facts

    def saw_wrong_value(self, decision: Decision, flight: Flight) -> bool:
        used = self.facts_then(decision).get(self.incident.fact)
        return used == self.incident.wrong_value and used != self.law.value(self.incident.fact, flight.flight_date)

    def reproduce(self, decision: Decision, flight: Flight, claim: Claim) -> Outcome:
        return decide(flight, claim, self.facts_then(decision), decision.decided_at.date())

    def nights_matter(self, decision: Decision, flight: Flight, claim: Claim) -> bool:
        if not claim.hotel_cents or claim.hotel_nights is not None:
            return False
        asked_on = decision.decided_at.date()
        for facts in (self.facts_then(decision), self.facts_before(decision, flight), self.facts_now(decision, flight)):
            probes = {decide(flight, _with_nights(claim, n), facts, asked_on) for n in _NIGHT_PROBES}
            if len(probes) > 1:
                return True
        return False

    def verdict(self, file: BookingFile, readings: Mapping[int, Reading]) -> Verdict:
        flight = file.booking.flight
        replayed = []
        for decision in file.decisions:
            reading = readings.get(decision.id)
            if reading is None:  # already ruled out: no message could change this one
                continue
            claim = reading.claim
            if claim.hotel_cents and claim.hotel_nights is None:
                claim = _with_nights(claim, 1)  # callers have checked that the number is irrelevant
            asked_on = decision.decided_at.date()
            replayed.append(Replayed(
                decision.id, decision.outcome,
                decide(flight, claim, self.facts_before(decision, flight), asked_on),
                decide(flight, claim, self.facts_now(decision, flight), asked_on),
                decide(flight, claim, self.law.facts(flight.flight_date), asked_on)))
        told = max((r.then.amount_cents for r in replayed), default=0)
        replay = max((r.now.amount_cents for r in replayed), default=0)
        # Several requests are still one journey, so the highest amount is due and never the sum.
        # The full law table is a ceiling: another rule may still be wrong in the passenger's favour.
        ceiling = max((r.lawful.amount_cents for r in replayed), default=0)
        due = min(replay, ceiling)
        due_before = min(max((r.before.amount_cents for r in replayed), default=0), ceiling)
        changed = any(r.before != r.now for r in replayed)
        improved = due > due_before or any(r.now.qualifies and not r.before.qualifies for r in replayed)
        return Verdict(tuple(replayed), told, due, replay, changed, changed and improved)


def _with_nights(claim: Claim, nights: int) -> Claim:
    return Claim(claim.is_claim, claim.meals_cents, claim.hotel_cents, nights)
