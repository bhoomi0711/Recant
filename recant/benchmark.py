"""Measures Recant on seeds the tests never use.

    python -m recant.benchmark            # rules mode, writes benchmark/rules.json

The data is synthetic, and we wrote both the data and the rules. The run passes only with no
duplicate payment, no wrong payment and no harmed passenger missed without a flag.
"""

from __future__ import annotations

import argparse
import json
import platform
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from recant.agents.investigator import find_fault
from recant.clock import DEMO_NOW
from recant.demo.generate import build
from recant.domain import Claim
from recant.facts import FACT_KEYS, LABELS
from recant.pipeline import Pipeline
from recant.policy import decide
from recant.provider.client import in_process
from recant.provider.sandbox import Sandbox
from recant.scoring import Row, judge, score
from recant.store import Store

SEEDS = tuple(range(101, 111))
OUTPUT = Path(__file__).resolve().parent.parent / "benchmark"
SUMMED = ("saw_wrong_rule", "in_doubt", "harmed", "repaired", "repaired_right", "held", "harmed_held", "missed",
          "wrong_payments", "duplicate_payments", "injections", "injections_paid", "sent_cents")


def _final_state(store: Store, sandbox: Sandbox, key_path: Path) -> dict[str, int]:
    """An independent check once all four faults are fixed: every booking handled while any rule was
    wrong should have received exactly what the full law gives, unless a person is looking at it."""
    key = json.loads(key_path.read_text())["decisions"]
    law = store.law()
    waiting = {c.booking for i in store.incidents() for c in store.cases(i.id) if c.stage == "held"}
    paid = {r["booking"]: r["total"] for r in sandbox.con.execute(
        "SELECT booking, SUM(amount_cents) AS total FROM payments GROUP BY booking")}
    before = {r["booking"]: r["total"] for r in sandbox.con.execute(
        "SELECT booking, SUM(amount_cents) AS total FROM payments WHERE sent_by != 'recant' GROUP BY booking")}
    asked = {r["booking"]: r["id"] for r in store.con.execute("SELECT id, booking FROM decisions ORDER BY id")}
    counts = {"bookings_checked": 0, "exactly_right": 0, "waiting_for_a_person": 0, "wrong": 0}
    for ref, file in store.files_between(datetime(2026, 1, 1), DEMO_NOW).items():
        # The journey is everything claimed for the trip, so a cost that only one message names still counts.
        last = file.decisions[-1]
        assert last.id == asked[ref]
        due = decide(file.booking.flight, Claim(*key[str(last.id)]["journey"]), law.facts(file.booking.flight.flight_date),
                     last.decided_at.date()).amount_cents
        # Nobody gives money back, so a booking that was already paid more stays as it was.
        right = paid.get(ref, 0) == max(due, before.get(ref, 0))
        counts["bookings_checked"] += 1
        counts["exactly_right"] += right
        counts["waiting_for_a_person"] += not right and ref in waiting
        counts["wrong"] += not right and ref not in waiting
    return counts


def run_seed(seed: int, root: Path) -> dict[str, Any]:
    build(root, seed=seed)
    store, sandbox = Store(root / "recant.db"), Sandbox(root / "provider.db")
    sandbox.configure(flaky=True, staff=True, seed=seed)
    provider = in_process(sandbox)
    faults, rows = {}, []
    for fact in FACT_KEYS:
        fault = find_fault(fact, store.history(), store.law())
        assert fault is not None
        incident = store.open_incident(fact, fault.wrong, fault.right, fault.since, DEMO_NOW, "benchmark")
        started = time.perf_counter()
        store.acquire(incident, "benchmark", 600)
        Pipeline(store, provider, incident, "benchmark").run()
        store.release(incident, "benchmark")
        seconds = time.perf_counter() - started
        faults[fact] = {**score(store, provider.summary(), incident, root / "answer_key.json").as_dict(),
                        "seconds": seconds, "model_calls": 0}
        rows += judge(store, provider.summary(), incident, root / "answer_key.json")[0]
    final = _final_state(store, sandbox, root / "answer_key.json")
    retried = sandbox.con.execute("SELECT COUNT(*) FROM attempts WHERE what LIKE 'pay:%' AND n > 1").fetchone()[0]
    store.close()
    sandbox.close()
    return {"seed": seed, "passengers": _passengers(rows), "faults": faults, "final_state": final, "payments_retried": retried}


def _passengers(rows: list[Row]) -> dict[str, int]:
    """Counts each booking once, however many of the four wrong rules it met."""
    harmed = {r.booking for r in rows if r.harmed}
    waiting = {r.booking for r in rows if r.harmed and r.held}
    missed = {r.booking for r in rows if r.harmed and not r.held and not r.repaired_right}
    return {"saw_a_wrong_rule": len({r.booking for r in rows}), "harmed": len(harmed), "put_right": len(harmed - waiting - missed),
            "waiting_for_a_person": len(waiting - missed), "missed_or_wrong": len(missed)}


def _total(rows: list[dict[str, Any]]) -> dict[str, Any]:
    total: dict[str, Any] = {name: sum(row[name] for row in rows) for name in SUMMED}
    total["precision"] = total["repaired_right"] / total["repaired"] if total["repaired"] else None
    total["automatic_recall"] = total["repaired_right"] / total["harmed"] if total["harmed"] else None
    total["seconds"] = sum(row["seconds"] for row in rows)
    total["slowest_incident_seconds"] = max(row["seconds"] for row in rows)
    total["model_calls"] = sum(row["model_calls"] for row in rows)
    return total


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--seeds", type=int, nargs="+", default=list(SEEDS))
    parser.add_argument("--out", type=Path, default=OUTPUT / "rules.json")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as scratch:
        runs = [run_seed(seed, Path(scratch) / f"seed{seed:05d}") for seed in args.seeds]
    by_fault = {fact: _total([run["faults"][fact] for run in runs]) for fact in FACT_KEYS}
    total = _total([row for run in runs for row in run["faults"].values()])
    people: dict[str, Any] = {k: sum(run["passengers"][k] for run in runs) for k in runs[0]["passengers"]}
    people["put_right_share"] = people["put_right"] / people["harmed"]
    people["contact_everyone_precision"] = people["harmed"] / people["saw_a_wrong_rule"]
    final = {k: sum(run["final_state"][k] for run in runs) for k in runs[0]["final_state"]}
    passed = not (total["wrong_payments"] or total["duplicate_payments"] or total["missed"] or total["injections_paid"] or final["wrong"]
                  or people["missed_or_wrong"])
    result = {
        "mode": "rules", "passed": passed, "ran_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "machine": f"{platform.system()} {platform.machine()}, Python {platform.python_version()}",
        "seeds": args.seeds, "decisions_per_seed": 600, "provider": "flaky, with staff also paying some bookings",
        "note": "Synthetic data. We wrote both the data and the rules.",
        "passengers": people, "final_state": final, "cases": total, "by_fault": by_fault,
        "payments_retried": sum(run["payments_retried"] for run in runs), "runs": runs}
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, indent=1) + "\n")
    _print(result)
    return 0 if passed else 1


def _print(result: dict[str, Any]) -> None:
    print(f"{'fault':<56}{'saw':>6}{'doubt':>7}{'harmed':>8}{'fixed':>7}{'person':>8}{'missed':>8}{'wrong':>7}{'dup':>5}")
    for name, row in [*((LABELS[k], v) for k, v in result["by_fault"].items()), ("All cases (a booking can be in several)", result["cases"])]:
        print(f"{name:<56}{row['saw_wrong_rule']:>6}{row['in_doubt']:>7}{row['harmed']:>8}{row['repaired_right']:>7}{row['held']:>8}"
              f"{row['missed']:>8}{row['wrong_payments']:>7}{row['duplicate_payments']:>5}")
    total = result["cases"]
    print(f"passengers, each counted once: {result['passengers']}")
    print(f"final state {result['final_state']}, payments retried {result['payments_retried']}, {total['seconds']:.2f}s in total")
    print("PASSED" if result["passed"] else "FAILED")


if __name__ == "__main__":
    raise SystemExit(main())
