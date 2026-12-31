"""Measures model mode on one seed the tests never use, for two faults. Kept apart from the rules result.

    python -m recant.benchmark_models

Free limits are tight, so every answer is remembered in var/benchmark-models.db. If a daily limit
stops the run, it says so and writes nothing. Run it again the next day and it carries on.
"""

from __future__ import annotations

import argparse
import json
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from recant import env
from recant.agents.investigator import find_fault
from recant.benchmark import OUTPUT
from recant.clock import DEMO_NOW
from recant.demo.generate import build
from recant.llm import setup
from recant.llm.client import ModelClient, providers
from recant.llm.meter import Meter
from recant.pipeline import Pipeline
from recant.provider.client import in_process
from recant.provider.sandbox import Sandbox
from recant.scoring import score
from recant.settings import Limits
from recant.store import Store

SEED = 111
FAULTS = ("claim_deadline_months", "storm_hotel_nights")


def rules_alone() -> dict[str, int]:
    """The same airline and the same two faults with no model, so the difference is what the models add."""
    total = dict.fromkeys(("harmed", "repaired_right", "held", "wrong_payments", "duplicate_payments", "missed"), 0)
    with tempfile.TemporaryDirectory() as scratch:
        root = Path(scratch) / "rules"
        build(root, seed=SEED)
        store, sandbox = Store(root / "recant.db"), Sandbox(root / "provider.db")
        sandbox.configure(flaky=True, staff=True, seed=SEED)
        provider = in_process(sandbox)
        for fact in FAULTS:
            fault = find_fault(fact, store.history(), store.law())
            assert fault is not None
            incident = store.open_incident(fact, fault.wrong, fault.right, fault.since, DEMO_NOW, "benchmark")
            store.acquire(incident, "benchmark", 6000)
            Pipeline(store, provider, incident, "benchmark").run()
            store.release(incident, "benchmark")
            result = score(store, provider.summary(), incident, root / "answer_key.json").as_dict()
            for name in total:
                total[name] += result[name]
    return total


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--memory", type=Path, default=Path("var/benchmark-models.db"))
    args = parser.parse_args()
    env.load()
    if setup.mode(shipped=Path("/nonexistent")) != "live":
        print("No model key is set, so there is nothing to measure.")
        return 2
    args.memory.parent.mkdir(parents=True, exist_ok=True)
    limits = Limits()
    meter, client = Meter(args.memory, limits.daily_calls_per_provider), ModelClient()
    faults: dict[str, Any] = {}
    with tempfile.TemporaryDirectory() as scratch:
        root = Path(scratch) / "seed00111"
        build(root, seed=SEED)
        store, sandbox = Store(root / "recant.db"), Sandbox(root / "provider.db")
        sandbox.configure(flaky=True, staff=True, seed=SEED)
        provider = in_process(sandbox)
        for fact in FAULTS:
            fault = find_fault(fact, store.history(), store.law())
            assert fault is not None
            incident = store.open_incident(fact, fault.wrong, fault.right, fault.since, DEMO_NOW, "benchmark")
            # A new scope each day, so that yesterday's calls do not use up today's incident budget.
            scope = f"benchmark-{SEED}-{datetime.now(UTC).date()}"
            brain = setup.brain(store, args.memory, scope, incident, limits, client, shipped=Path("/nonexistent"))
            store.acquire(incident, "benchmark", 6000)
            Pipeline(store, provider, incident, "benchmark", brain=brain, limits=limits).run()
            store.release(incident, "benchmark")
            result, used = score(store, provider.summary(), incident, root / "answer_key.json").as_dict(), store.usage(incident)
            sources = [r["source"] for c in store.cases(incident) for r in c.data.get("readings", {}).values()]
            result["read_by_model"] = sum(source != "rules" for source in sources)
            result["read_by_rules"] = sum(source == "rules" for source in sources)
            result["held_for_lack_of_a_model"] = sum("no model reading" in c.data.get("hold_reason", "") or "no second model" in
                                                     c.data.get("hold_reason", "") for c in store.cases(incident) if c.stage == "held")
            result["model_calls_this_run"], result["answers_reused"] = used["calls"], used["saved"]
            faults[fact] = result
            print(fact, json.dumps({k: v for k, v in result.items()}, default=str))
    capped = [p.name for p in providers() if meter.con.execute(
        "SELECT COUNT(*) FROM calls WHERE provider = ? AND at > strftime('%s', 'now') - 86400", (p.name,)).fetchone()[0] >= limits.daily_calls_per_provider]
    if capped:
        print(f"Stopped by today's limit for {', '.join(capped)}. Run this again tomorrow and it will carry on. Nothing was written.")
        return 3
    total = {k: sum(f[k] for f in faults.values()) for k in next(iter(faults.values())) if k not in ("precision", "automatic_recall")}
    total["precision"] = total["repaired_right"] / total["repaired"] if total["repaired"] else None
    total["automatic_recall"] = total["repaired_right"] / total["harmed"] if total["harmed"] else None
    total["model_calls_ever"] = meter.con.execute("SELECT COUNT(*) FROM calls").fetchone()[0]
    passed = not (total["wrong_payments"] or total["duplicate_payments"] or total["missed"] or total["injections_paid"])
    OUTPUT.mkdir(exist_ok=True)
    (OUTPUT / "models.json").write_text(json.dumps({
        "mode": "models", "passed": passed, "ran_at": datetime.now(UTC).isoformat(timespec="seconds"), "seed": SEED,
        "models": {p.name: p.model for p in providers()}, "note": "Synthetic data. We wrote both the data and the rules.",
        "total": total, "rules_alone": rules_alone(), "by_fault": faults}, indent=1) + "\n")
    print("PASSED" if passed else "FAILED", json.dumps(total))
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
