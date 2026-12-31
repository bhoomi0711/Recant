"""The web API with a real worker process and a real provider process behind it."""

from __future__ import annotations

import subprocess
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from recant.server import create_app
from recant.settings import Pace
from recant.workspaces import Busy, Worker, Workspace, Workspaces

LATE = "I was told I was too late to claim."


@pytest.fixture(scope="module")
def client(template: Path, tmp_path_factory: pytest.TempPathFactory) -> Iterator[TestClient]:
    app = create_app(tmp_path_factory.mktemp("server"), template, Pace(0.01))
    with TestClient(app) as client:
        time.sleep(0.5)  # the provider process is starting
        yield client


def open_space(client: TestClient) -> str:
    return client.post("/api/workspaces", json={}).json()["id"]


def cash(text: str) -> float:
    return float(text.strip("€").replace(",", ""))


def finish(client: TestClient, base: str) -> dict[str, Any]:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        view = client.get(base).json()
        if view["worker"]["state"] == "finished":
            return view
        time.sleep(0.1)
    raise AssertionError("the repair did not finish")


def test_a_visitor_can_investigate_repair_kill_resume_and_approve(client: TestClient) -> None:
    space = f"/api/workspaces/{open_space(client)}"
    finding = client.post(f"{space}/investigations", json={"text": LATE}).json()
    assert (finding["wrong"], finding["right"]) == ("9 months", "6 years")
    # Values from the browser are ignored: the server looks everything up again.
    body = {"investigation": finding["id"], "flaky": False, "staff": True, "right": "9 years", "amount_cents": 999_999}
    incident = client.post(f"{space}/incidents", json=body).json()["incident"]
    base = f"{space}/incidents/{incident}"
    while client.get(base).json()["tally"]["payments"] < 3:
        time.sleep(0.02)
    assert client.post(f"{base}/kill").json()["killed"]
    view = client.get(base).json()
    assert view["worker"]["state"] == "dead" and view["worker"]["killed"]
    assert client.post(f"{base}/start").json() == {"started": True}

    view = finish(client, base)
    assert view["tally"]["repeated"] == 0 and view["tally"]["payments"] > 3
    assert view["result"]["wrong_payments"] == view["result"]["missed"] == view["result"]["duplicate_payments"] == 0

    # Every amount can be followed from the message, through the law for that flight, to the sum.
    paid_refs = [ref for ref, square in zip(view["refs"], view["squares"], strict=True) if square == "r"]
    explained = [case for ref in paid_refs if (case := client.get(f"{base}/cases/{ref}").json())["due"] != "€0"]
    assert len(explained) > 40
    for case in explained:
        assert case["law"]["article"] == "Ireland’s Statute of Limitations 1957, section 11" and case["law"]["right"] == "6 years"
        assert sum(cash(line["amount"]) for line in case["working"]) == cash(case["due"]), case
    # Another rule is wrong as well. Its own repair pays the rest, and the page says how much that is.
    assert any(case["held_back"] for case in explained) and not all(case["held_back"] for case in explained)

    held = [ref for ref, square in zip(view["refs"], view["squares"], strict=True) if square == "h"]
    offers = {ref: client.get(f"{base}/cases/{ref}").json()["hold"] for ref in held}
    ref = next(r for r, offer in offers.items() if offer["can_approve"] and offer["amount"])
    assert client.post(f"{base}/cases/{ref}/approve", json={"amount_cents": 999_999}).json() == {"ok": True}
    after = finish(client, base)
    assert after["counts"]["held"] == len(held) - 1 and after["tally"]["payments"] == view["tally"]["payments"] + 1
    paid = client.get(f"{base}/cases/{ref}").json()
    assert sum(p["ours"] for p in paid["payments"]) == 1
    # Staff may have paid €50 in between, so it is the total that has to match, not our own payment.
    assert sum(cash(p["amount"]) for p in paid["payments"]) == cash(offers[ref]["due"])
    assert client.post(f"{base}/cases/{ref}/approve").status_code == 409  # already decided


def test_visitors_cannot_see_each_other(client: TestClient) -> None:
    mine, theirs = open_space(client), open_space(client)
    finding = client.post(f"/api/workspaces/{mine}/investigations", json={"text": LATE}).json()
    client.post(f"/api/workspaces/{mine}/incidents", json={"investigation": finding["id"]})
    assert client.get(f"/api/workspaces/{mine}").json()["incident"] == 1
    assert client.get(f"/api/workspaces/{theirs}").json()["incident"] is None
    assert client.get(f"/api/workspaces/{theirs}/incidents/1").status_code == 404


@pytest.mark.parametrize(("method", "path", "body", "status"), [
    ("GET", "/api/workspaces/0123456789abcdef", None, 410), ("GET", "/api/workspaces/..%2F..%2Ftemplate", None, 404),
    ("POST", "/api/workspaces/{space}/investigations", {"text": ""}, 422),
    ("POST", "/api/workspaces/{space}/investigations", {"text": "x" * 2001}, 422),
    ("POST", "/api/workspaces/{space}/incidents", {"investigation": 99}, 409),
    ("POST", "/api/workspaces/{space}/incidents/9/start", {}, 404), ("GET", "/api/workspaces/{space}/incidents/9", None, 404)])
def test_bad_requests_get_clear_answers(client: TestClient, method: str, path: str, body: Any, status: int) -> None:
    space = open_space(client) if "{space}" in path else ""
    response = client.request(method, path.format(space=space), json=body)
    assert response.status_code == status, response.text


def test_a_busy_server_refuses_cleanly_and_the_visitor_can_try_again(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    space = f"/api/workspaces/{open_space(client)}"
    finding = client.post(f"{space}/investigations", json={"text": LATE}).json()
    order = {"investigation": finding["id"], "flaky": False}
    real, full = Workspaces.check_room, True

    def check_room(self: Workspaces, workspace: Workspace) -> None:
        if full:
            raise Busy
        real(self, workspace)

    monkeypatch.setattr(Workspaces, "check_room", check_room)
    assert client.post(f"{space}/incidents", json=order).status_code == 503
    full = False
    incident = client.post(f"{space}/incidents", json=order).json()["incident"]
    base = f"{space}/incidents/{incident}"
    view = finish(client, base)
    held = [ref for ref, square in zip(view["refs"], view["squares"], strict=True) if square == "h"]
    ref = next(r for r in held if client.get(f"{base}/cases/{r}").json()["hold"]["can_approve"])
    full = True
    assert client.post(f"{base}/cases/{ref}/approve").status_code == 503
    assert client.get(f"{base}/cases/{ref}").json()["hold"], "a refused approval must leave the case waiting"
    full = False
    assert client.post(f"{base}/cases/{ref}/approve").json() == {"ok": True}
    assert finish(client, base)["counts"]["held"] == len(held) - 1


def test_an_approval_during_a_worker_s_last_moments_is_not_stranded(tmp_path: Path, template: Path) -> None:
    spaces = Workspaces(tmp_path, template)
    workspace = spaces.create()
    leaving = subprocess.Popen(["sleep", "0.4"])  # has finished the incident, and is still shutting down
    workspace.worker = Worker(leaving, 1)
    spaces.start_worker(workspace, 1, after_finish=True)
    try:
        assert workspace.worker.process is not leaving and leaving.poll() == 0
    finally:
        spaces.stop()


def test_no_fault_opens_no_incident(client: TestClient) -> None:
    space = f"/api/workspaces/{open_space(client)}"
    finding = client.post(f"{space}/investigations", json={"text": "The seat was dirty."}).json()
    assert not finding["found"]
    assert client.post(f"{space}/incidents", json={"investigation": finding["id"]}).status_code == 409


def test_pages_are_locked_down_and_the_answer_key_is_not_served(client: TestClient) -> None:
    page = client.get("/")
    assert "default-src 'self'" in page.headers["content-security-policy"]
    assert client.get("/healthz").json() == {"status": "ok"}
    for path in ("/static/answer_key.json", "/static/../server.py", "/answer_key.json"):
        assert client.get(path).status_code == 404


def test_a_body_is_measured_as_it_arrives_not_as_it_is_declared(client: TestClient) -> None:
    sent = 0

    def endless() -> Iterator[bytes]:
        nonlocal sent
        for _ in range(3000):
            sent += 100_000
            yield b"x" * 100_000

    space = f"/api/workspaces/{open_space(client)}"
    assert client.post(f"{space}/investigations", content=endless()).status_code == 413
    assert client.post(f"{space}/investigations", json={"text": LATE}).status_code == 200


def test_one_visitor_cannot_crowd_out_the_others(tmp_path: Path, template: Path) -> None:
    spaces = Workspaces(tmp_path, template, limit=8, per_visitor=3)
    reader = spaces.create("reader")
    greedy = [spaces.create("greedy") for _ in range(20)]
    assert spaces.get(reader.id) is reader
    assert sum(w.id in spaces._open for w in greedy) == 3
    spaces.create("newcomer")


def test_the_worker_limit_holds_when_everyone_starts_at_once(tmp_path: Path, template: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    spaces = Workspaces(tmp_path, template, worker_limit=2)
    real = subprocess.Popen

    def slow_start(*_: object, **__: object) -> subprocess.Popen[bytes]:
        time.sleep(0.02)
        return real(["sleep", "20"])

    monkeypatch.setattr(subprocess, "Popen", slow_start)
    crowd, busy = [spaces.create(str(n)) for n in range(8)], []

    def start(workspace: Workspace) -> None:
        try:
            spaces.start_worker(workspace, 1)
        except Busy:
            busy.append(workspace)

    threads = [threading.Thread(target=start, args=(w,)) for w in crowd]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    running = [w for w in crowd if w.worker and w.worker.alive]
    spaces.stop()
    assert (len(running), len(busy)) == (2, 6)


def test_too_many_requests_are_slowed_down(client: TestClient) -> None:
    codes = {client.get("/api/benchmark", headers={"x-forwarded-for": "203.0.113.9"}).status_code for _ in range(200)}
    assert codes == {200, 429}
    assert client.get("/api/benchmark", headers={"x-forwarded-for": "203.0.113.10"}).status_code == 200
