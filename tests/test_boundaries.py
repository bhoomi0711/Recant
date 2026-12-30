"""What the agents may see, and what may open an incident."""

from __future__ import annotations

import ast
import sys
from pathlib import Path

import pytest

import recant
from recant.agents.investigator import investigate, open_incident
from recant.clock import DEMO_NOW
from tests.helpers import Airline

SOURCE = Path(recant.__file__).parent
_opened: list[str] = []


def _watch(event: str, args: tuple[object, ...]) -> None:
    if event == "open":
        _opened.append(str(args[0]))


def test_a_repair_never_opens_the_answer_key(airline: Airline) -> None:
    incident = airline.open("claim_deadline_months")
    sys.addaudithook(_watch)  # sees every file this process opens, however it is opened
    _opened.clear()
    airline.run(incident)
    assert not [path for path in _opened if "answer_key" in path]
    airline.score(incident)
    assert [path for path in _opened if "answer_key" in path]  # proves that the watch works


def test_no_agent_can_import_the_scoring() -> None:
    modules = [*(SOURCE / "agents").glob("*.py"), SOURCE / "pipeline.py", SOURCE / "worker.py", SOURCE / "replay.py", SOURCE / "review.py"]
    for path in modules:
        names = {alias.name for node in ast.walk(ast.parse(path.read_text())) if isinstance(node, (ast.Import, ast.ImportFrom))
                 for alias in node.names} | {node.module for node in ast.walk(ast.parse(path.read_text()))
                                             if isinstance(node, ast.ImportFrom)}
        assert not any("scoring" in str(name) or "demo.generate" in str(name) for name in names), path
        assert "answer_key" not in path.read_text(), path


@pytest.mark.parametrize(("complaint", "fact", "wrong", "right"), [
    ("Your assistant said I was too late to claim. My flight was eleven months ago.", "claim_deadline_months", "9 months", "6 years"),
    ("I was stranded for five nights by the storm and you only paid three hotel nights.", "storm_hotel_nights", "3 nights", "No fixed limit"),
    ("My flight was 3.5 hours late and I was told it was not late enough.", "min_delay_minutes", "4 hours", "3 hours"),
    ("We seem to have overpaid New York passengers, €600 where half was due.", "long_delay_cents", "€600", "€300")])
def test_a_complaint_leads_to_the_fault(airline: Airline, complaint: str, fact: str, wrong: str, right: str) -> None:
    finding = investigate(airline.store, complaint)
    assert (finding["fact"], finding["wrong"], finding["right"]) == (fact, wrong, right)


def test_no_fault_when_the_complaint_is_about_something_else(airline: Airline) -> None:
    assert not investigate(airline.store, "The seat was dirty and nobody smiled.")["found"]


def test_a_rule_that_matches_the_law_cannot_open_an_incident(airline: Airline) -> None:
    finding = investigate(airline.store, "I was told I was too late to claim.")
    first = open_incident(airline.store, finding, DEMO_NOW)
    assert open_incident(airline.store, finding, DEMO_NOW) == first  # the same fault, not a second incident
    assert airline.store.history().at("claim_deadline_months", DEMO_NOW).value == 72
