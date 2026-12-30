"""One worker process for one incident.

Run with: python -m recant.worker --db PATH --workspace ID --incident N --provider URL
It can be killed at any moment. Nothing here is needed to clean up after it.
"""

from __future__ import annotations

import argparse
import os
import threading
import time
import uuid
from pathlib import Path

from recant.llm import setup
from recant.pipeline import Pipeline
from recant.provider.client import ProviderClient
from recant.settings import HEARTBEAT_SECONDS, LEASE_SECONDS, Pace
from recant.store import LeaseLost, Store


def _heartbeat(db: str, incident_id: int, owner: str, stop: threading.Event) -> None:
    store = Store(db)  # its own connection, so a long transaction elsewhere cannot block it
    while not stop.wait(HEARTBEAT_SECONDS):
        if not store.renew(incident_id, owner, LEASE_SECONDS):
            return  # someone else has it. Every write is fenced, so the main thread will find out.
    store.close()


def wait_for_lease(store: Store, incident_id: int, owner: str, patience: float) -> bool:
    """A killed worker leaves its lease behind, so its successor waits for it to run out."""
    deadline = time.monotonic() + patience
    while not store.acquire(incident_id, owner, LEASE_SECONDS):
        if time.monotonic() > deadline:
            return False
        time.sleep(0.2)
    return True


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", required=True)
    parser.add_argument("--workspace", required=True)
    parser.add_argument("--incident", type=int, required=True)
    parser.add_argument("--provider", required=True)
    parser.add_argument("--models", type=Path, help="shared record of model calls and answers")
    parser.add_argument("--pace", type=float, default=0.0)
    parser.add_argument("--screening-pace", type=float, default=0.0)
    args = parser.parse_args()

    owner = f"{os.getpid()}-{uuid.uuid4().hex[:8]}"
    store = Store(args.db)
    if not wait_for_lease(store, args.incident, owner, LEASE_SECONDS * 3):
        return 3
    stop = threading.Event()
    threading.Thread(target=_heartbeat, args=(args.db, args.incident, owner, stop), daemon=True).start()
    provider = ProviderClient(f"{args.provider}/{args.workspace}/", os.environ["RECANT_PROVIDER_SECRET"])
    brain = setup.brain(store, args.models, args.workspace, args.incident) if args.models else None
    try:
        Pipeline(store, provider, args.incident, owner, brain=brain,
                 pace=Pace(args.pace, args.screening_pace)).run()
    except LeaseLost:
        return 4
    finally:
        stop.set()
    store.release(args.incident, owner)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
