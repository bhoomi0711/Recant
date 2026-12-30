"""The web server: a small JSON API and three static files."""

from __future__ import annotations

import json
import os
import threading
import time
from collections import OrderedDict
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from recant import env, review, views
from recant.agents.investigator import investigate, open_incident
from recant.clock import DEMO_NOW
from recant.llm import setup
from recant.provider.client import ProviderUnavailable
from recant.scoring import score
from recant.settings import DEMO_PACE, Pace
from recant.store import StaleCase
from recant.workspaces import Busy, Expired, Workspaces

HERE = Path(__file__).resolve().parent
WEB = HERE / "web"
BENCHMARK = HERE.parent / "benchmark" / "rules.json"

class RateLimit:
    """A token bucket per visitor. The oldest visitors are forgotten first, so memory stays bounded."""

    def __init__(self, per_second: float, burst: int, visitors: int = 2000) -> None:
        self.per_second, self.burst, self.visitors = per_second, burst, visitors
        self._buckets: OrderedDict[str, tuple[float, float]] = OrderedDict()
        self._lock = threading.Lock()

    def allow(self, who: str) -> bool:
        now = time.monotonic()
        with self._lock:
            tokens, then = self._buckets.pop(who, (float(self.burst), now))
            tokens = min(self.burst, tokens + (now - then) * self.per_second)
            self._buckets[who] = (tokens - 1 if tokens >= 1 else tokens, now)
            while len(self._buckets) > self.visitors:
                self._buckets.popitem(last=False)
            return tokens >= 1


class BodyLimit:
    """Counts the bytes that really arrive, because a caller can leave the length out or lie about it."""

    def __init__(self, app: ASGIApp, limit: int = 20_000) -> None:
        self.app, self.limit = app, limit

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        body, more = bytearray(), True
        while more:
            message = await receive()
            if message["type"] == "http.disconnect":
                return None
            body += message.get("body", b"")
            more = message.get("more_body", False)
            if len(body) > self.limit:
                return await problem(413, "too_large", "That message is too long.")(scope, receive, send)
        given = False

        async def replay() -> Message:
            nonlocal given
            if given:
                return await receive()
            given = True
            return {"type": "http.request", "body": bytes(body), "more_body": False}

        await self.app(scope, replay, send)


class Complaint(BaseModel):
    text: str = Field(min_length=1, max_length=2000)


class Repair(BaseModel):
    """No amounts, facts or values: only which investigation, and how awkward the world should be."""

    investigation: int
    flaky: bool = True
    staff: bool = True


def problem(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse({"error": code, "message": message}, status_code=status)


def create_app(root: Path, template: Path | None = None, pace: Pace = DEMO_PACE) -> FastAPI:
    spaces = Workspaces(root, template, pace=pace)
    requests, creations = RateLimit(20, 120), RateLimit(0.5, 12)
    results: dict[tuple[str, int, int], dict[str, Any]] = {}

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        spaces.start()
        yield
        spaces.stop()

    app = FastAPI(title="Recant", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)

    def visitor(request: Request) -> str:
        # Cloudflare sits in front of Render and sets the first of these itself, so a caller cannot forge it.
        # Without it, only the last forwarded entry was added by a proxy. Earlier ones can be forged.
        if real := request.headers.get("cf-connecting-ip", "").strip():
            return real
        forwarded = request.headers.get("x-forwarded-for", "")
        return forwarded.split(",")[-1].strip() or (request.client.host if request.client else "unknown")

    @app.middleware("http")
    async def guard(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        if request.url.path.startswith("/api/") and not requests.allow(visitor(request)):
            return problem(429, "slow_down", "Too many requests. Please wait a moment.")
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = "default-src 'self'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers.setdefault("Cache-Control", "no-cache")
        return response

    app.add_middleware(BodyLimit)  # added last, so it runs first

    @app.exception_handler(Expired)
    async def expired(_: Request, __: Expired) -> JSONResponse:
        return problem(410, "expired", "This workspace has expired.")

    @app.exception_handler(Busy)
    async def busy(_: Request, __: Busy) -> JSONResponse:
        return problem(503, "busy", "Several people are using the demo right now. Please try again in a minute.")

    @app.exception_handler(LookupError)
    async def missing(_: Request, __: LookupError) -> JSONResponse:
        return problem(404, "not_found", "That does not exist in this workspace.")

    @app.exception_handler(ProviderUnavailable)
    async def no_provider(_: Request, __: ProviderUnavailable) -> JSONResponse:
        return problem(503, "provider", "The payment provider is not answering. Please try again.")

    @app.exception_handler(StaleCase)
    async def stale(_: Request, __: StaleCase) -> JSONResponse:
        return problem(409, "changed", "This booking just changed. Here is the latest.")

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/api/workspaces")
    def create(request: Request) -> Any:
        if not creations.allow(visitor(request)):
            return problem(429, "slow_down", "Too many new workspaces from this address. Please wait a minute.")
        return {"id": spaces.create(visitor(request)).id, "mode": setup.mode()}

    @app.get("/api/workspaces/{wid}")
    def reopen(wid: str) -> dict[str, Any]:
        store = spaces.get(wid).store()
        try:
            incidents = store.incidents()
            return {"id": wid, "mode": setup.mode(), "incident": incidents[-1].id if incidents else None}
        finally:
            store.close()

    @app.post("/api/workspaces/{wid}/investigations")
    def ask(wid: str, complaint: Complaint) -> dict[str, Any]:
        store = spaces.get(wid).store()
        try:
            finding = investigate(store, complaint.text, setup.ask_detective(store, spaces.models, wid, complaint.text))
            return {**finding, "id": store.add_investigation(complaint.text, finding)}
        finally:
            store.close()

    @app.post("/api/workspaces/{wid}/incidents")
    def repair(wid: str, body: Repair) -> Any:
        workspace = spaces.get(wid)
        store, provider = workspace.store(), spaces.provider(workspace)
        try:
            finding = store.finding(body.investigation)
            if not finding or not finding["found"]:
                return problem(409, "no_fault", "There is no fault to repair.")
            if any(i.status != "finished" and i.fact != finding["fact"] for i in store.incidents()):
                return problem(409, "running", "Another repair is still open. Let it finish first.")
            provider.configure(flaky=body.flaky, staff=body.staff, seed=7)
            incident_id = open_incident(store, finding, DEMO_NOW)
            if store.incident(incident_id).status != "finished":
                spaces.start_worker(workspace, incident_id)
            return {"incident": incident_id}
        finally:
            store.close()

    @app.get("/api/workspaces/{wid}/incidents/{iid}")
    def watch(wid: str, iid: int, after: int = 0, selected: str = "") -> dict[str, Any]:
        workspace = spaces.get(wid)
        store, provider = workspace.store(), spaces.provider(workspace)
        try:
            incident = store.incident(iid)
            view = views.board(store, provider, workspace, incident, after, selected)
            if after == 0:
                view["rule"] = views.rule(store, incident)
            if incident.status == "finished":
                memo = (wid, iid, view["last_event"])
                if memo not in results:
                    results[memo] = score(store, provider.summary(), iid, spaces.template / "answer_key.json").as_dict()
                    while len(results) > 200:
                        results.pop(next(iter(results)))
                view["result"] = results[memo]
            return view
        finally:
            store.close()

    @app.get("/api/workspaces/{wid}/incidents/{iid}/cases/{ref}")
    def case(wid: str, iid: int, ref: str) -> dict[str, Any]:
        workspace = spaces.get(wid)
        store, provider = workspace.store(), spaces.provider(workspace)
        try:
            return views.case_view(store, provider, store.incident(iid), store.case_for(iid, ref))
        finally:
            store.close()

    @app.post("/api/workspaces/{wid}/incidents/{iid}/kill")
    def kill(wid: str, iid: int) -> dict[str, Any]:
        return {"killed": spaces.kill_worker(spaces.get(wid))}

    @app.post("/api/workspaces/{wid}/incidents/{iid}/start")
    def start(wid: str, iid: int) -> dict[str, bool]:
        workspace = spaces.get(wid)
        store = workspace.store()
        try:
            store.incident(iid)  # raises when there is no such incident
        finally:
            store.close()
        spaces.start_worker(workspace, iid)
        return {"started": True}

    @app.post("/api/workspaces/{wid}/incidents/{iid}/cases/{ref}/{choice}")
    def decide(wid: str, iid: int, ref: str, choice: str) -> Any:
        workspace = spaces.get(wid)
        store, provider = workspace.store(), spaces.provider(workspace)
        try:
            held = store.case_for(iid, ref)
            if held.stage != "held":
                return problem(409, "changed", "This booking is no longer waiting for a decision.")
            if choice == "approve":
                spaces.check_room(workspace)  # before the decision is saved, so a refusal changes nothing
                was_finished = store.incident(iid).status == "finished"
                try:
                    review.approve(store, provider, held)
                except review.NothingToApprove:
                    return problem(409, "nothing", "Recant has no amount to offer for this booking.")
                spaces.start_worker(workspace, iid, after_finish=was_finished)
            elif choice == "dismiss":
                review.dismiss(store, held)
            else:
                return problem(404, "not_found", "Unknown choice.")
            return {"ok": True}
        finally:
            store.close()

    @app.get("/api/benchmark")
    def benchmark() -> Any:
        if not BENCHMARK.exists():
            return problem(404, "not_found", "No benchmark has been saved.")
        saved = json.loads(BENCHMARK.read_text())
        return {key: saved[key] for key in ("mode", "passed", "ran_at", "seeds", "passengers", "cases", "final_state", "note")}

    @app.get("/")
    def index() -> FileResponse:
        return FileResponse(WEB / "index.html")

    app.mount("/static", StaticFiles(directory=WEB), name="static")
    return app


def main() -> None:
    import uvicorn

    env.load()
    template = os.environ.get("RECANT_TEMPLATE")
    app = create_app(Path(os.environ.get("RECANT_ROOT", "var")), Path(template) if template else None)
    uvicorn.run(app, host=os.environ.get("HOST", "127.0.0.1"), port=int(os.environ.get("PORT", "8000")), log_level="warning")


if __name__ == "__main__":
    main()
