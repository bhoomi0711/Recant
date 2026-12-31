"""Every number and test name we publish must match the saved benchmark, the code or the demo."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from recant.demo.generate import build
from recant.llm import setup
from recant.settings import Limits
from tests.helpers import Airline

ROOT = Path(__file__).resolve().parent.parent
SAVED = json.loads((ROOT / "benchmark" / "rules.json").read_text())
CASES, PEOPLE, FINAL = SAVED["cases"], SAVED["passengers"], SAVED["final_state"]


def read(name: str) -> str:
    return (ROOT / name).read_text()


def test_the_saved_benchmark_passed() -> None:
    assert SAVED["passed"] and len(SAVED["seeds"]) >= 5
    assert CASES["wrong_payments"] == CASES["duplicate_payments"] == CASES["missed"] == CASES["injections_paid"] == 0
    assert FINAL["wrong"] == PEOPLE["missed_or_wrong"] == 0
    assert PEOPLE["harmed"] == PEOPLE["put_right"] + PEOPLE["waiting_for_a_person"]
    assert PEOPLE["saw_a_wrong_rule"] <= FINAL["bookings_checked"]  # nobody is counted twice


def test_the_benchmark_seeds_are_not_used_by_any_test() -> None:
    used = {int(n) for path in (ROOT / "tests").glob("*.py") for n in re.findall(r"seed=(\d+)|\[(\d+(?:, \d+)*)\]\)\ndef", path.read_text())
            for n in n if n.isdigit()}
    assert not used & set(SAVED["seeds"])


@pytest.mark.parametrize("name", ["README.md", "docs/devpost.md"])
def test_benchmark_numbers_in_the_text(name: str) -> None:
    text = read(name)
    for number in (f"{PEOPLE['saw_a_wrong_rule']:,}", f"{PEOPLE['harmed']:,}", str(PEOPLE["put_right"]), str(PEOPLE["waiting_for_a_person"]),
                   f"{PEOPLE['contact_everyone_precision']:.1%}"):
        assert number in text, number


def test_the_live_model_results_in_the_text() -> None:
    saved = json.loads((ROOT / "benchmark" / "models.json").read_text())
    models, rules = saved["total"], saved["rules_alone"]
    assert saved["passed"] and models["held_for_lack_of_a_model"] == 0 and models["harmed"] == rules["harmed"]
    for result in (models, rules):
        assert result["wrong_payments"] == result["duplicate_payments"] == result["missed"] == 0
    text = read("README.md")
    assert f"| {models['harmed']} harmed | Rules alone | With models |" in text
    assert f"| Put right automatically | {rules['repaired_right']} | {models['repaired_right']} |" in text
    assert f"| Waiting for a person | {rules['held']} | {models['held']} |" in text
    assert f"Models read {models['read_by_model']} messages the rules were unsure about, in {models['model_calls_ever']} calls" in text
    assert (f"{models['repaired_right']} cases were put right against {rules['repaired_right']} with rules alone, and {models['held']} waited "
            f"for a person instead of {rules['held']}") in read("docs/devpost.md")


def test_readme_details() -> None:
    text, limits = read("README.md"), Limits()
    assert f"{PEOPLE['put_right_share']:.1%}" in text
    for number in (f"{FINAL['bookings_checked']:,}", f"{FINAL['exactly_right']:,}", str(FINAL["waiting_for_a_person"])):
        assert number in text, number
    assert f"after {SAVED['payments_retried']} payments had to be retried" in text
    for amount in (limits.remedy_cents, limits.expenses_cents, limits.meals_per_day_cents, limits.incident_cents):
        assert f"€{amount // 100:,}" in text
    assert f"may use {limits.investigation_calls} calls and an incident {limits.incident_calls}" in text
    tests = "".join(path.read_text() for path in (ROOT / "tests").glob("test_*.py"))
    named = re.findall(r"`(test_\w+)`", text)
    assert len(named) == 17 and all(f"def {test}(" in tests for test in named)


def test_the_video_script_matches_the_demo_and_the_benchmark(tmp_path: Path) -> None:
    text = read("docs/video.md")
    build(tmp_path / "airline0001")
    demo = Airline(tmp_path / "airline0001")
    demo.sandbox.configure(flaky=True, staff=True, seed=7)
    incident = demo.open("claim_deadline_months")
    # Exactly what a visitor gets: the shipped model answers and no key, so a changed prompt or model shows up here.
    brain = setup.brain(demo.store, tmp_path / "memory.db", "visitor", incident, env={})
    demo.run(incident, brain=brain)
    result, used = demo.score(incident), demo.store.usage(incident)
    assert used["calls"] == 0 and used["saved"] > 0, used
    assert result.wrong_payments == result.duplicate_payments == result.missed == 0
    assert f"{result.saw_wrong_rule} bookings saw the wrong rule" in text
    assert f"{result.in_doubt} are in doubt" in text
    assert f"{result.repaired} bookings put right, {len(demo.ours())} of them with money" in text
    assert demo.paid("KXTMR4") == 27700
    assert [c.booking for c in demo.store.cases(incident) if c.stage == "held" and c.data.get("suspicious")] == ["VHQNR3"]
    assert f"{PEOPLE['saw_a_wrong_rule']:,} passengers saw a wrong rule" in text
    assert 0.2 < PEOPLE["waiting_for_a_person"] / PEOPLE["harmed"] < 0.3  # "about one in four"


def test_no_key_is_in_the_repository() -> None:
    looks_like_a_key = re.compile(r"AIza[\w-]{30,}|AQ\.[\w-]{30,}|gsk_\w{20,}")
    for path in ROOT.rglob("*"):
        if path.is_file() and not {".git", ".venv", "var", "node_modules"} & set(path.parts) and path.name != ".env" and path.suffix != ".woff2":
            assert not looks_like_a_key.search(path.read_text(errors="ignore")), path
