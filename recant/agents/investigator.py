"""Turns a complaint in plain English into a precise fault: which fact, what it said, since when.

Whoever proposes the fact, whether these rules or a model, code then checks it against the dated law
table. A wrong guess therefore cannot open an incident.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from recant.clock import DEMO_TODAY
from recant.domain import FactValue
from recant.facts import FACT_KEYS, LABELS, FactHistory, say
from recant.law import LawTable
from recant.store import Store

NAME = "Investigator"

_TOPICS: dict[str, re.Pattern[str]] = {key: re.compile(words, re.IGNORECASE) for key, words in {
    "claim_deadline_months": r"too late|time limit|deadline|out of time|expired|months?\b|six years|years? (?:ago|to claim)|limit is",
    "storm_hotel_nights": r"hotel|nights?\b|stranded|accommodation|room\b",
    "min_delay_minutes": r"(?:3|three)(?:[.,]5| and a half)?[\s-]*(?:hours?|h\b)|(?:4|four)[\s-]*hours?|minimum delay|not (?:late|long) enough|hours? late",
    "long_delay_cents": r"€ ?[36]00|overpa(?:id|y\w*)|too much|twice|double|half|long[\s-]?haul|long flights?|new york|boston|chicago|dubai|toronto",
}.items()}


@dataclass(frozen=True, slots=True)
class Fault:
    fact: str
    wrong: FactValue
    right: FactValue
    since: datetime
    until: datetime | None  # when it was corrected, if it already has been


def find_fault(fact: str, history: FactHistory, law: LawTable) -> Fault | None:
    """The code check. Compares the fact's whole history with the law for flights flown to date."""
    right = law.value(fact, DEMO_TODAY)
    fault: Fault | None = None
    for version in history.versions(fact):
        if version.value != right:
            if fault is None or fault.until is not None:
                fault = Fault(fact, version.value, right, version.valid_from, None)
        elif fault is not None and fault.until is None:
            fault = Fault(fact, fault.wrong, right, fault.since, version.valid_from)
    return fault


def guess(complaint: str) -> list[str]:
    """Facts the complaint might be about, most likely first."""
    scores = {key: len(set(m.group(0).lower() for m in pattern.finditer(complaint))) for key, pattern in _TOPICS.items()}
    return sorted((key for key in FACT_KEYS if scores[key]), key=lambda key: -scores[key])


def report(fault: Fault, history: FactHistory, law: LawTable) -> dict[str, Any]:
    """Everything the first screen shows, taken from the law table and the fact's history."""
    row = law.row(fault.fact, DEMO_TODAY)
    later = law.next_row(fault.fact, DEMO_TODAY)
    version = history.at(fault.fact, fault.since)
    return {
        "found": True, "fact": fault.fact, "label": LABELS[fault.fact],
        "wrong": say(fault.fact, fault.wrong), "right": say(fault.fact, fault.right),
        "since": fault.since.isoformat(), "note": version.note,
        "article": row.article, "source": row.source,
        "loaded_early": bool(later and later.value == fault.wrong),
        "timeline": {"published": later.published.isoformat(), "in_force": later.in_force.isoformat(),
                     "applies_from": later.applies_from.isoformat(), "article": later.article,
                     "source": later.source} if later else None,
    }


def _agrees(fault: Fault, answer: dict[str, Any]) -> bool:
    """A model must get all of it right: the value, the correction and the date."""
    return (str(answer["wrong_value"]).strip().lower() == say(fault.fact, fault.wrong).lower()
            and str(answer["right_value"]).strip().lower() == say(fault.fact, fault.right).lower()
            and str(answer["went_live"])[:10] == fault.since.date().isoformat())


def _finding(store: Store, fault: Fault, history: FactHistory, law: LawTable) -> dict[str, Any]:
    opened = next((i.id for i in store.incidents() if i.fact == fault.fact and i.started_at == fault.since), None)
    return {**report(fault, history, law), "incident_id": opened}


def investigate(store: Store, complaint: str, proposal: dict[str, Any] | None = None) -> dict[str, Any]:
    """`proposal` is a model's answer, if one was available. The rules take over when it fails the check."""
    history, law = store.history(), store.law()
    if proposal:
        answer = proposal["answer"]
        credit = {"by": proposal["model"], "lookups": len(proposal["steps"]), "saved": proposal["saved"]}
        if answer["rule"] == "none":
            return {"found": False, "checked": [], "matched_topic": False, **credit}
        fault = find_fault(answer["rule"], history, law) if answer["rule"] in FACT_KEYS else None
        if fault and _agrees(fault, answer):
            return {**_finding(store, fault, history, law), **credit}
    candidates = guess(complaint)
    for fact in candidates:
        fault = find_fault(fact, history, law)
        if fault:
            return {**_finding(store, fault, history, law), "by": "rules"}
    checked = [LABELS[key] for key in (candidates or FACT_KEYS)]
    return {"found": False, "by": "rules", "checked": checked, "matched_topic": bool(candidates)}


def open_incident(store: Store, finding: dict[str, Any], now: datetime) -> int:
    """Checks the fault again from the database before correcting anything."""
    fault = find_fault(finding["fact"], store.history(), store.law())
    if fault is None:
        raise LookupError("this rule matches the law")
    return store.open_incident(fault.fact, fault.wrong, fault.right, fault.since, fault.until or now,
                               "Corrected by Recant to match the law for current flights")
