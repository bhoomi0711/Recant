"""Shapes the database into what the dashboard shows. Reads only."""

from __future__ import annotations

from typing import Any

from recant.agents.executor import reference
from recant.agents.replayer import describe
from recant.clock import DEMO_NOW
from recant.domain import Outcome, OutcomeKind, euros
from recant.facts import LABELS, say
from recant.provider.client import ProviderClient, ProviderUnavailable
from recant.review import NothingToApprove, propose
from recant.store import Case, Incident, Store
from recant.workspaces import Workspace

# One letter per square keeps the live update small.
_SQUARE = {"waiting": "w", "ruled_out": "g", "unchanged": "g", "kept": "k", "working": "a", "repaired": "r",
           "needs_person": "h", "no_action": "n"}


def worker_state(workspace: Workspace, incident: Incident) -> dict[str, Any]:
    worker = workspace.worker if workspace.worker and workspace.worker.incident_id == incident.id else None
    pid = worker.process.pid if worker else None
    if worker and worker.alive:
        owner = incident.lease_owner or ""
        if owner.startswith(f"{pid}-"):
            return {"state": "working", "pid": pid}
        return {"state": "waiting" if owner else "starting", "pid": pid}
    if incident.status == "finished":
        return {"state": "finished", "pid": pid}
    return {"state": "dead", "pid": pid, "killed": bool(worker and worker.killed)}


def rule(store: Store, incident: Incident) -> dict[str, Any]:
    row = store.law().row(incident.fact, DEMO_NOW.date())
    return {"label": LABELS[incident.fact], "wrong": say(incident.fact, incident.wrong_value),
            "right": say(incident.fact, incident.right_value), "article": row.article, "source": row.source,
            "since": incident.started_at.isoformat()}


def board(store: Store, provider: ProviderClient, workspace: Workspace, incident: Incident, after: int,
          selected: str = "") -> dict[str, Any]:
    rows = store.board(incident.id)
    squares = "".join(_SQUARE[status] for _, status, _ in rows)
    events = store.events(incident.id, after, limit=40)
    view: dict[str, Any] = {
        "worker": worker_state(workspace, incident), "status": incident.status, "squares": squares,
        "counts": {"saw": len(squares), "doubt": len(squares) - sum(status == "ruled_out" for _, status, _ in rows),
                   "repaired": squares.count("r"), "held": squares.count("h")},
        "events": [{"id": e["id"], "booking": e["booking"], "agent": e["agent"], "say": e["say"], "at": e["at"]} for e in events],
        "urgent": [ref for ref, status, suspicious in rows if suspicious and status == "needs_person"],
        "models": store.usage(incident.id),
        "last_event": events[-1]["id"] if events else after,
    }
    if selected:  # lets the page refresh the open booking exactly when it has changed
        view["selected"] = {"booking": selected, "version": store.case_version(incident.id, selected)}
    if after == 0:
        view["refs"] = [ref for ref, _, _ in rows]
    try:
        view["tally"] = provider.tally(reference(incident.id))  # the provider's count, not ours
    except ProviderUnavailable:
        view["tally"] = None
    return view


def _outcome(raw: dict[str, Any] | Outcome) -> str:
    outcome = raw if isinstance(raw, Outcome) else Outcome(OutcomeKind(raw["kind"]), raw["amount_cents"], raw["qualifies"])
    text = describe(outcome)
    return text[0].upper() + text[1:]


def case_view(store: Store, provider: ProviderClient, incident: Incident, case: Case) -> dict[str, Any]:
    file = store.file(case.booking, incident.started_at, incident.ended_at)
    booking, flight = file.booking, file.booking.flight
    offer, worked_out = _offer(store, provider, case) if case.stage == "held" else ({}, {})
    readings, verdict = case.data.get("readings", {}), worked_out or case.data.get("verdict", {})
    replayed = {d["id"]: d for d in verdict.get("decisions", [])}
    decisions = []
    for d in file.decisions:
        reading = readings.get(str(d.id))
        after = replayed.get(d.id)
        least = "At least: " if offer.get("partial") and after and not case.data.get("suspicious") else ""  # some expenses are left out
        decisions.append({
            "id": d.id, "at": d.decided_at.isoformat(), "message": d.message, "reply": d.reply, "receipts": [euros(r) for r in d.receipts],
            "facts_logged": d.facts is not None,
            "quotes": [{"kind": q["kind"], "text": q["text"]} for q in (reading or {}).get("quotes", []) if q["kind"] != "other"],
            "read_by": reading["source"] if reading else None, "saved": bool(reading and reading["saved"]),
            "then": _outcome(d.outcome),
            "now": least + _outcome(after["now"]) if after else _outcome(d.outcome) if case.status == "ruled_out" else None,
        })
    record = provider.record(case.booking)
    view = {
        "id": case.id, "booking": booking.ref, "passenger": booking.passenger, "stage": case.stage, "status": case.status, "version": case.version,
        "flight": {"from": booking.origin, "to": booking.destination, "date": flight.flight_date.isoformat(),
                   "km": flight.distance_km, "delay_minutes": flight.delay_minutes, "cancelled": flight.cancelled, "cause": booking.cause},
        "decisions": decisions, "due": euros(verdict["due_cents"]) if verdict else None,
        "trace": store.case_events(case.id),
        "payments": [{"amount": euros(p.amount_cents), "by": p.sent_by, "note": p.note, "ours": p.sent_by == "recant"} for p in record.payments],
        "emails": [{"subject": e["subject"], "body": e["body"]} for e in record.emails],
        "hold": None,
    }
    if case.stage == "held":
        view["hold"] = {"reason": case.data.get("hold_reason", ""), "suspicious": bool(case.data.get("suspicious")), **offer}
    return view


def _offer(store: Store, provider: ProviderClient, case: Case) -> tuple[dict[str, Any], dict[str, Any]]:
    """What a person could approve, and the replay behind it."""
    try:
        proposal, data = propose(store, provider, case)
    except NothingToApprove:
        return {"can_approve": False}, {}
    offer = {"can_approve": True, "amount": euros(proposal.amount_cents) if proposal.amount_cents else None,
            "partial": proposal.partial, "above_limit": proposal.above_limit, "due": euros(proposal.due_cents), "paid": euros(proposal.paid_cents)}
    return offer, dict(data["verdict"])  # type: ignore[call-overload]
