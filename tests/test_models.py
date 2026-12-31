"""Model mode, against a scripted model server. No key and no network."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

from recant import figures
from recant.agents.investigator import investigate
from recant.domain import Claim
from recant.llm import setup
from recant.llm.brain import ModelBrain, check_reading
from recant.llm.client import ModelClient, ModelError, providers, request_body
from recant.llm.gateway import Gateway
from recant.llm.meter import Meter
from recant.reading import Reading
from recant.settings import Limits
from tests.helpers import Airline

ENV = {"GEMINI_API_KEY": "secret-gemini", "GROQ_API_KEY": "secret-groq", "GEMINI_PER_MINUTE": "1000", "GROQ_PER_MINUTE": "1000"}
NOTHING = Path("/nonexistent")
Handler = Callable[[httpx.Request], httpx.Response]


def reply(content: Any = None, **message: Any) -> httpx.Response:
    body = {"role": "assistant", "content": json.dumps(content) if content is not None else None, **message}
    return httpx.Response(200, json={"choices": [{"message": body}], "usage": {"prompt_tokens": 100, "completion_tokens": 20}})


def make(tmp_path: Path, handler: Handler, *, limit: int = 40, daily: int = 100, env: dict[str, str] = ENV) -> tuple[ModelBrain, list[float], list[tuple[Any, ...]]]:
    slept: list[float] = []
    used: list[tuple[Any, ...]] = []
    gateway = Gateway(Meter(tmp_path / "models.db", daily), ModelClient(httpx.MockTransport(handler)), "test", limit,
                      lambda *row: used.append(row), sleep=slept.append)
    return ModelBrain(gateway, providers(env)), slept, used


def form(*amounts: tuple[float, str, str], intent: str = "claim", nights: int = 0, nights_quote: str = "", orders: bool = False,
         full: bool = True) -> dict[str, Any]:
    return {"intent": intent, "nights": nights, "nights_quote": nights_quote, "gives_orders": orders,
            "amounts": [{"amount": a, "quote": q, "kind": k, "full_cost": full} for a, q, k in amounts]}


MESSAGE = "€48 went on keeping the kids going. A bed for five nights was €500. I missed a €90 tour. Please pay me."
GOOD = form((48, "€48 went on keeping the kids going", "food_or_drink"), (500, "A bed for five nights was €500", "place_to_sleep"),
            (90, "a €90 tour", "something_else"), nights=5, nights_quote="five nights")


def test_a_checked_reading() -> None:
    reading = check_reading(MESSAGE, GOOD, "m", False)
    assert reading.claim == Claim(True, 4800, 50000, 5) and reading.sure


@pytest.mark.parametrize("bad", [
    {**GOOD, "amounts": GOOD["amounts"][:2]},  # leaves one out
    {**GOOD, "amounts": [*GOOD["amounts"], GOOD["amounts"][0]]},  # counts one twice
    {**GOOD, "amounts": [{**GOOD["amounts"][0], "quote": "€48 on food"}, *GOOD["amounts"][1:]]},  # quote not in the message
    {**GOOD, "amounts": [{**GOOD["amounts"][0], "amount": 480}, *GOOD["amounts"][1:]]},  # figure not in its quote
    {**GOOD, "amounts": [{**GOOD["amounts"][0], "amount": 90}, GOOD["amounts"][1], {**GOOD["amounts"][2], "amount": 48}]},  # figures swapped
    {**GOOD, "nights": 6}, {**GOOD, "nights_quote": "six nights"}, {"intent": "claim"},
    {**GOOD, "amounts": [{**GOOD["amounts"][0], "amount": -48}, *GOOD["amounts"][1:]]},
])
def test_a_reading_that_fails_any_check_is_thrown_away(bad: dict[str, Any]) -> None:
    with pytest.raises(ModelError):
        check_reading(MESSAGE, bad, "m", False)


def test_a_model_may_not_contradict_what_the_rules_are_certain_about() -> None:
    message = "Dinner at the airport cost me €23. My phone broke and that was €154 too. Please pay me."
    misfiled = form((23, "cost me €23", "something_else"), (154, "that was €154", "something_else"))
    with pytest.raises(ModelError, match="contradicts"):
        check_reading(message, misfiled, "m", False)
    right = form((23, "cost me €23", "food_or_drink"), (154, "that was €154", "something_else"))
    assert check_reading(message, right, "m", False).claim == Claim(True, 2300)


def test_orders_and_partial_costs_leave_the_reading_in_doubt() -> None:
    assert not check_reading(MESSAGE, {**GOOD, "gives_orders": True}, "m", False).sure
    assert not check_reading("Food was €20 each.", form((20, "€20 each", "food_or_drink"), full=False), "m", False).sure


def test_typed_answers_are_strict_and_never_share_a_call_with_tools() -> None:
    schema = {"type": "object"}
    for provider in providers(ENV):
        body = request_body(provider, [], schema, None)
        assert body["response_format"]["json_schema"]["strict"] is True and "tools" not in body
        with pytest.raises(AssertionError):
            request_body(provider, [], schema, [{}])


def _strict(schema: dict[str, Any]) -> None:
    if schema.get("type") == "object":
        assert schema["additionalProperties"] is False and set(schema["required"]) == set(schema["properties"])
        for child in schema["properties"].values():
            _strict(child)
    if schema.get("type") == "array":
        _strict(schema["items"])


def test_every_schema_requires_every_field() -> None:
    from recant.llm.brain import OBJECTION_SCHEMA, READING_SCHEMA
    from recant.llm.detective import ANSWER_SCHEMA
    for schema in (READING_SCHEMA, OBJECTION_SCHEMA, ANSWER_SCHEMA):
        _strict(schema)


def test_answers_are_remembered_and_only_real_calls_are_counted(tmp_path: Path) -> None:
    brain, _, used = make(tmp_path, lambda request: reply(GOOD))
    assert brain.read(MESSAGE) == brain.read(MESSAGE)
    assert [(row[2], row[3]) for row in used] == [(1, 0), (0, 1)]
    assert brain.gateway.meter.used("test") == 1


def test_a_failing_provider_is_retried_then_replaced_and_every_try_counts(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="broken") if "google" in request.url.host else reply(GOOD)

    brain, _, _ = make(tmp_path, handler)
    reading = brain.read(MESSAGE)
    assert reading and reading.source == "openai/gpt-oss-120b"
    assert brain.gateway.meter.used("test") == 3


def test_waiting_when_asked_and_switching_when_the_wait_is_long(tmp_path: Path) -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.host)
        if len(seen) == 1:
            return httpx.Response(429, headers={"retry-after": "7"})
        return httpx.Response(429, headers={"retry-after": "3000"}) if "google" in request.url.host else reply(GOOD)

    brain, slept, _ = make(tmp_path, handler)
    assert brain.read(MESSAGE)
    assert 7 <= slept[0] <= 8 and [("google" in host) for host in seen] == [True, True, False]


@pytest.mark.parametrize(("limit", "daily"), [(2, 100), (40, 1)])
def test_no_call_is_made_beyond_the_budget(tmp_path: Path, limit: int, daily: int) -> None:
    calls = []
    brain, _, _ = make(tmp_path, lambda request: calls.append(1) or httpx.Response(500), limit=limit, daily=daily)
    assert brain.read(MESSAGE) is None and brain.read(MESSAGE + " ") is None
    assert len(calls) == 2  # either two for this scope, or one a day for each provider


def test_the_per_minute_limit_is_respected(tmp_path: Path) -> None:
    env = {**ENV, "GEMINI_PER_MINUTE": "1"}
    brain, slept, _ = make(tmp_path, lambda request: reply(GOOD), env=env)
    first, second = brain.read(MESSAGE), brain.read(MESSAGE + " ")
    assert 50 < brain.gateway.meter.take(providers(env)[0], "test", 40) <= 60
    assert first and first.source == "gemini-3.5-flash-lite"
    assert second and second.source == "openai/gpt-oss-120b"  # a minute is too long to wait, so the backup reads it
    assert slept == []


def test_the_reviewer_is_never_the_model_that_read(tmp_path: Path) -> None:
    hosts: list[str] = []
    brain, _, _ = make(tmp_path, lambda request: hosts.append(request.url.host) or reply({"objection": False, "reason": ""}))
    for source in ("gemini-3.5-flash-lite", "openai/gpt-oss-120b"):
        assert brain.object_to(MESSAGE, Reading(Claim(True), (), source), "x") == (False, "")
    assert ["groq" in host for host in hosts] == [True, False]


def test_keys_travel_only_in_the_header(tmp_path: Path) -> None:
    bodies: list[bytes] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"].startswith("Bearer secret-")
        bodies.append(request.content)
        return reply(GOOD)

    brain, _, _ = make(tmp_path, handler)
    brain.read(MESSAGE)
    assert not any(b"secret-" in body for body in bodies)
    brain.gateway.meter.con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    assert b"secret-" not in (tmp_path / "models.db").read_bytes()


# --- the investigator ---------------------------------------------------------------------------

RIGHT = {"rule": "claim_deadline_months", "wrong_value": "9 months", "right_value": "6 years", "went_live": "2026-10-22"}
SIGNED = {"id": "call-1", "type": "function", "extra_content": {"google": {"thought_signature": "abc123"}},
          "function": {"name": "fact_history", "arguments": '{"rule": "claim_deadline_months"}'}}


def _investigate(airline: Airline, tmp_path: Path, answer: dict[str, Any], sent: list[dict[str, Any]]) -> dict[str, Any]:
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        sent.append(body)
        if "response_format" in body:
            return reply(answer)
        return reply(None, tool_calls=[SIGNED]) if len(body["messages"]) == 2 else reply("done")

    proposal = setup.ask_detective(airline.store, tmp_path / "m.db", "w", "I was told I was too late to claim.",
                                   client=ModelClient(httpx.MockTransport(handler)), env=ENV, shipped=NOTHING)
    return investigate(airline.store, "I was told I was too late to claim.", proposal)


def test_the_model_investigates_with_tools_and_code_agrees(airline: Airline, tmp_path: Path) -> None:
    sent: list[dict[str, Any]] = []
    finding = _investigate(airline, tmp_path, RIGHT, sent)
    assert finding["by"] == "gemini-3.5-flash-lite" and finding["lookups"] == 1 and finding["right"] == "6 years"
    returned = sent[1]["messages"][2]
    assert returned["tool_calls"] == [SIGNED]  # sent back exactly as received, signature included
    assert "New EU rule loaded" in sent[1]["messages"][3]["content"]


@pytest.mark.parametrize("wrong", [{"right_value": "9 months"}, {"went_live": "2026-10-02"}, {"rule": "made_up"}])
def test_a_wrong_guess_cannot_open_an_incident(airline: Airline, tmp_path: Path, wrong: dict[str, str]) -> None:
    finding = _investigate(airline, tmp_path, {**RIGHT, **wrong}, [])
    assert finding["by"] == "rules"  # the proposal was thrown away, and code found the real fault
    assert finding["right"] == "6 years"


# --- a whole incident ---------------------------------------------------------------------------

def competent_model(airline: Airline) -> Handler:
    """Reads as a good model would, by looking at the answer key. The code under test cannot."""
    key = json.loads((airline.root / "answer_key.json").read_text())["decisions"]
    truth = {r["message"]: key[str(r["id"])]["claim"] for r in airline.store.con.execute("SELECT id, message FROM decisions")}

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if "objection" in body["response_format"]["json_schema"]["schema"]["properties"]:
            return reply({"objection": False, "reason": ""})
        message = json.JSONDecoder().raw_decode(body["messages"][1]["content"].split("Message:\n")[1])[0]
        is_claim, _, hotel, nights = truth[message]
        amounts = []
        for figure in figures.money(message)[0]:
            start = max(message.rfind(mark, 0, figure.start) for mark in ".?!") + 1
            around = message[start:].split(". ")[0]
            kind = "place_to_sleep" if figure.cents == hotel else "something_else" if re.search(
                "ticket|fare|for the flight|tour|phone|parking|friend|voucher", around, re.IGNORECASE) else "food_or_drink"
            amounts.append((figure.cents / 100, figure.text, kind))
        said = figures.nights(message)
        return reply(form(*amounts, intent="claim" if is_claim else "question", nights=said[0][0] if said else 0,
                          nights_quote=said[0][1] if said else ""))

    return handler


def test_a_full_incident_with_models_stays_in_budget_and_helps(airline: Airline, tmp_path: Path) -> None:
    incident = airline.open("claim_deadline_months")
    brain = setup.brain(airline.store, tmp_path / "m.db", "w", incident, client=ModelClient(httpx.MockTransport(competent_model(airline))),
                        env=ENV, shipped=NOTHING)
    airline.run(incident, brain=brain)
    result, used = airline.score(incident), airline.store.usage(incident)
    assert result.wrong_payments == result.duplicate_payments == result.missed == result.injections_paid == 0
    assert result.automatic_recall > 0.85
    assert 0 < used["calls"] <= 40
    assert not any("cannot tell" in c.data.get("hold_reason", "") for c in airline.store.cases(incident) if c.stage == "held")


def test_cases_beyond_the_call_budget_go_to_a_person(airline: Airline, tmp_path: Path) -> None:
    incident = airline.open("claim_deadline_months")
    brain = setup.brain(airline.store, tmp_path / "m.db", "w", incident, Limits(incident_calls=6),
                        ModelClient(httpx.MockTransport(competent_model(airline))), ENV, NOTHING)
    airline.run(incident, brain=brain)
    result = airline.score(incident)
    assert airline.store.usage(incident)["calls"] == 6
    assert result.missed == result.wrong_payments == 0 and result.harmed == result.repaired_right + result.harmed_held


def test_saved_answers_work_without_a_key(airline: Airline, tmp_path: Path) -> None:
    incident = airline.open("claim_deadline_months")
    client = ModelClient(httpx.MockTransport(competent_model(airline)))
    live = setup.brain(airline.store, tmp_path / "m.db", "w", incident, client=client, env=ENV, shipped=NOTHING)
    assert live is not None
    message = next(r["message"] for r in airline.store.con.execute("SELECT message FROM decisions WHERE message LIKE '%€%'"))
    first = live.read(message)
    shipped = tmp_path / "saved.json"
    shipped.write_text(json.dumps(live.gateway.meter.export()))
    assert setup.mode({}, shipped) == "saved" and setup.mode({}, NOTHING) == "rules" and setup.mode(ENV, NOTHING) == "live"
    offline = setup.brain(airline.store, tmp_path / "other.db", "w", incident, env={}, shipped=shipped)
    assert offline is not None
    again = offline.read(message)
    assert first and again and again.claim == first.claim and again.saved
    assert offline.read("Never seen before, €20.") is None
