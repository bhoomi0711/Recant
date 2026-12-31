"""Shapes the database into what the dashboard shows. Reads only."""

from __future__ import annotations

from typing import Any

from recant.agents.executor import reference
from recant.agents.replayer import describe
from recant.clock import DEMO_NOW
from recant.domain import Claim, Flight, Outcome, OutcomeKind, euros
from recant.facts import LABELS, say
from recant.policy import compensation_cents, decide, expenses_cents
from recant.provider.client import ProviderClient, ProviderUnavailable
from recant.reading import Reading
from recant.review import NothingToApprove, propose, replayer_for
from recant.store import BookingFile, Case, Incident, Store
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


def _working(store: Store, incident: Incident, file: BookingFile, data: dict[str, Any]) -> tuple[list[dict[str, str]], int]:
    """The amount owed, line by line, from the same policy that decided it, and what another wrong rule still
    holds back. Lines that do not add up are never shown."""
    flight, due = file.booking.flight, data["verdict"]["due_cents"]
    replayer, law = replayer_for(store, incident), store.law().facts(flight.flight_date)
    lines: list[tuple[int, str]] = []
    lawful = 0
    for decision in file.decisions:
        raw = data["readings"].get(str(decision.id))
        if not raw or not due:
            continue
        claim, asked_on = Reading.from_dict(raw).claim, decision.decided_at.date()
        nights = claim.hotel_nights
        if claim.hotel_cents and nights is None:  # the replay has already checked that the number is irrelevant
            claim = Claim(claim.is_claim, claim.meals_cents, claim.hotel_cents, 1)
        lawful = max(lawful, decide(flight, claim, law, asked_on).amount_cents)
        for facts in (replayer.facts_now(decision, flight), law):
            if not lines and decide(flight, claim, facts, asked_on).amount_cents == due:
                expenses = expenses_cents(flight, claim, facts)
                meals = min(claim.meals_cents, expenses)
                lines = [(compensation_cents(flight, facts), _event(flight)), (meals, "Meals, matched to a receipt"),
                         (expenses - meals, f"Hotel{_nights(nights, facts.storm_hotel_nights, flight)}, matched to a receipt")]
    return [{"amount": euros(cents), "say": what} for cents, what in lines if cents], max(0, lawful - due)


def _event(flight: Flight) -> str:
    late = "a cancelled flight" if flight.cancelled else f"arriving {round(flight.delay_minutes / 60, 1):g} hours late"
    return f"Compensation for {late}, {flight.distance_km:,} km"


def _nights(nights: int | None, limit: int | None, flight: Flight) -> str:
    if nights is None:
        return ""
    if flight.extraordinary and limit is not None and nights > limit:
        return f", {limit} of {nights} nights"
    return f", {nights} night" + ("" if nights == 1 else "s")


def case_view(store: Store, provider: ProviderClient, incident: Incident, case: Case) -> dict[str, Any]:
    file = store.file(case.booking, incident.started_at, incident.ended_at)
    booking, flight = file.booking, file.booking.flight
    offer, worked_out = _offer(store, provider, case) if case.stage == "held" else ({}, {})
    readings, verdict = case.data.get("readings", {}), (worked_out or case.data).get("verdict", {})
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
    working, held_back = _working(store, incident, file, worked_out or case.data) if verdict else ([], 0)
    law = store.law().row(incident.fact, flight.flight_date)
    view = {
        "id": case.id, "booking": booking.ref, "passenger": booking.passenger, "stage": case.stage, "status": case.status, "version": case.version,
        "flight": {"from": booking.origin, "to": booking.destination, "date": flight.flight_date.isoformat(),
                   "km": flight.distance_km, "delay_minutes": flight.delay_minutes, "cancelled": flight.cancelled, "cause": booking.cause},
        "decisions": decisions, "due": euros(verdict["due_cents"]) if verdict else None,
        "working": working, "held_back": euros(held_back) if held_back else None,
        "law": {"label": LABELS[incident.fact], "right": say(incident.fact, law.value), "article": law.article, "source": law.source},
        "trace": store.case_events(case.id),
        "payments": [{"amount": euros(p.amount_cents), "by": p.sent_by, "note": p.note, "ours": p.sent_by == "recant"} for p in record.payments],
        "emails": [{"subject": e["subject"], "body": e["body"]} for e in record.emails],
        "hold": None,
    }
    if case.stage == "held":
        view["hold"] = {"reason": case.data.get("hold_reason", ""), "suspicious": bool(case.data.get("suspicious")), **offer}
    return view


def _offer(store: Store, provider: ProviderClient, case: Case) -> tuple[dict[str, Any], dict[str, Any]]:
    """What a person could approve, and the readings and replay behind it."""
    try:
        proposal, data = propose(store, provider, case)
    except NothingToApprove:
        return {"can_approve": False}, {}
    offer = {"can_approve": True, "amount": euros(proposal.amount_cents) if proposal.amount_cents else None,
            "partial": proposal.partial, "above_limit": proposal.above_limit, "due": euros(proposal.due_cents), "paid": euros(proposal.paid_cents)}
    return offer, dict(data)
