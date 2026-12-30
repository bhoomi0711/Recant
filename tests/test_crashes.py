"""Killing things at the worst moment."""

from __future__ import annotations

import os
import shutil
import signal
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from recant.provider.client import ProviderClient
from recant.store import Case, LeaseLost, StaleCase, Step, Store
from tests.helpers import Airline

SECRET = "test-secret"


@pytest.fixture
def provider_url(tmp_path: Path) -> Iterator[str]:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    process = subprocess.Popen([sys.executable, "-m", "recant.provider.server", "--root", str(tmp_path), "--port", str(port)],
                               env={**os.environ, "RECANT_PROVIDER_SECRET": SECRET})
    for _ in range(100):
        try:
            socket.create_connection(("127.0.0.1", port), 0.2).close()
            break
        except OSError:
            time.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    process.kill()
    process.wait()


def start_worker(airline: Airline, incident: int, url: str) -> subprocess.Popen[bytes]:
    return subprocess.Popen(
        [sys.executable, "-m", "recant.worker", "--db", str(airline.root / "recant.db"), "--workspace", airline.root.name,
         "--incident", str(incident), "--provider", url, "--pace", "0.03"],
        env={**os.environ, "RECANT_PROVIDER_SECRET": SECRET})


def test_sigkill_during_payments_then_resume(airline: Airline, template: Path, tmp_path: Path, provider_url: str) -> None:
    calm_root = tmp_path / "calm000001"
    shutil.copytree(template, calm_root)
    calm = Airline(calm_root)
    calm.run(calm.open("claim_deadline_months"))

    incident = airline.open("claim_deadline_months")
    worker = start_worker(airline, incident, provider_url)
    deadline = time.monotonic() + 15
    while len(airline.ours()) < 8 and time.monotonic() < deadline:
        time.sleep(0.01)
    os.kill(worker.pid, signal.SIGKILL)
    assert worker.wait() == -signal.SIGKILL
    paid_before = airline.ours()
    assert 8 <= len(paid_before) < len(calm.ours())
    assert airline.store.incident(incident).lease_owner is not None  # nothing was cleaned up

    successor = start_worker(airline, incident, provider_url)
    assert successor.wait(timeout=30) == 0
    assert airline.ours()[: len(paid_before)] == paid_before
    assert sorted(airline.ours()) == sorted(calm.ours())
    assert airline.score(incident) == calm.score(incident)


class DiesAfterPaying(BaseException):
    """Stands in for the process dying, so nothing may catch it."""


def test_a_crash_after_money_moves_but_before_the_checkpoint(airline: Airline, monkeypatch: pytest.MonkeyPatch) -> None:
    incident = airline.open("claim_deadline_months")
    real_pay, seen = ProviderClient.pay, []

    def pay_then_die(self: ProviderClient, key: str, *args: object) -> object:
        real_pay(self, key, *args)  # type: ignore[arg-type]
        seen.append(key)
        raise DiesAfterPaying

    monkeypatch.setattr(ProviderClient, "pay", pay_then_die)
    with pytest.raises(DiesAfterPaying):
        airline.run(incident)
    monkeypatch.setattr(ProviderClient, "pay", real_pay)
    ref = seen[0].split(":")[1]
    assert airline.case(incident, ref).stage == "approved"  # money moved, and our own records do not know
    airline.run(incident)
    assert sum(key == seen[0] for key, _ in airline.ours()) == 1
    assert airline.case(incident, ref).status == "repaired"
    result = airline.score(incident)
    assert (result.duplicate_payments, result.wrong_payments, result.missed) == (0, 0, 0)


def test_one_broken_booking_does_not_stop_the_others(airline: Airline, monkeypatch: pytest.MonkeyPatch) -> None:
    incident = airline.open("claim_deadline_months")
    real_pay = ProviderClient.pay

    def pay(self: ProviderClient, key: str, *args: object) -> object:
        if ":KXTMR4:" in key:
            raise RuntimeError("a bug nobody expected")
        return real_pay(self, key, *args)  # type: ignore[arg-type]

    monkeypatch.setattr(ProviderClient, "pay", pay)
    airline.run(incident)
    broken = airline.case(incident, "KXTMR4")
    assert broken.stage == "held" and "something unexpected" in broken.data["hold_reason"]
    result = airline.score(incident)
    assert result.repaired > 20 and result.missed == result.wrong_payments == 0


def test_only_one_worker_holds_an_incident(airline: Airline) -> None:
    incident = airline.open("claim_deadline_months")
    assert airline.store.acquire(incident, "a", 30)
    assert not airline.store.acquire(incident, "b", 30)
    assert airline.store.acquire(incident, "a", -1)  # already ours, and now expired
    assert airline.store.acquire(incident, "b", 30)
    assert not airline.store.renew(incident, "a", 30)


def test_a_worker_that_lost_its_lease_cannot_write(airline: Airline) -> None:
    incident = airline.open("claim_deadline_months")
    airline.store.acquire(incident, "old", 30)
    airline.store.open_cases(incident, ["KXTMR4"], "old", "found")
    case = airline.case(incident, "KXTMR4")
    airline.store.acquire(incident, "old", -1)
    airline.store.acquire(incident, "new", 30)
    with pytest.raises(LeaseLost):
        airline.store.advance([(case, Step("Reader", "read", "working", "late"))], "old")
    assert airline.case(incident, "KXTMR4").stage == "traced"


def _one_case(airline: Airline) -> tuple[Store, Case]:
    incident = airline.open("claim_deadline_months")
    airline.store.acquire(incident, "w", 30)
    airline.store.open_cases(incident, ["KXTMR4"], "w", "found")
    return airline.store, airline.case(incident, "KXTMR4")


def test_a_stage_and_its_event_commit_together_or_not_at_all(airline: Airline) -> None:
    store, case = _one_case(airline)
    store.con.execute("CREATE TRIGGER break_events BEFORE INSERT ON events BEGIN SELECT RAISE(ABORT, 'disk full'); END")
    with pytest.raises(Exception, match="disk full"):
        store.advance([(case, Step("Reader", "read", "working", "x"))], "w")
    assert store.case(case.id).stage == "traced"


def test_illegal_and_stale_moves_are_refused(airline: Airline) -> None:
    store, case = _one_case(airline)
    with pytest.raises(ValueError, match="not a legal move"):
        store.advance([(case, Step("Executor", "executed", "working", "x"))], "w")
    stale = store.case(case.id)
    store.advance([(case, Step("Reader", "read", "working", "x"))], "w")
    with pytest.raises(StaleCase):
        store.advance([(stale, Step("Reader", "read", "working", "x"))], "w")


def test_history_cannot_be_edited(airline: Airline) -> None:
    _one_case(airline)
    for statement in ("UPDATE facts SET value = '1'", "DELETE FROM facts", "UPDATE events SET say = ''", "DELETE FROM events"):
        with pytest.raises(Exception, match="append-only"):
            airline.store.con.execute(statement)
