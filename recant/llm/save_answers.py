"""Records the model answers that ship with the public demo, so visitors do not use up the free limit.

    python -m recant.llm.save_answers

Runs the four example complaints and all four repairs on the demo's fixed data with live models, then
writes recant/demo/saved_answers.json. The dashboard says whenever an answer is a saved one.
"""

from __future__ import annotations

import json
import re
import tempfile
from pathlib import Path

from recant import env
from recant.agents.investigator import find_fault, investigate
from recant.clock import DEMO_NOW
from recant.demo.generate import build
from recant.facts import FACT_KEYS
from recant.llm import setup
from recant.llm.meter import Meter
from recant.pipeline import Pipeline
from recant.provider.client import in_process
from recant.provider.sandbox import Sandbox
from recant.scoring import score
from recant.settings import Limits
from recant.store import Store

APP = Path(__file__).resolve().parent.parent / "web" / "app.js"
NOTHING = Path("/nonexistent")


def examples() -> list[str]:
    """The complaints exactly as the page sends them, because an answer is found by its exact input."""
    block = APP.read_text().split("const EXAMPLES = [")[1].split("\n];")[0]
    return [json.loads(f'"{text}"') for text in re.findall(r'\["[^"]*", "([^"]*)"\]', block)]


def main() -> int:
    env.load()
    memory = Path("var/save-answers.db")
    memory.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as scratch:
        root = Path(scratch) / "demo"
        build(root)
        store, sandbox = Store(root / "recant.db"), Sandbox(root / "provider.db")
        for complaint in examples():
            proposal = setup.ask_detective(store, memory, "save", complaint, shipped=NOTHING)
            finding = investigate(store, complaint, proposal)
            print(finding.get("by"), finding.get("fact"), finding.get("wrong"), "->", finding.get("right"))
        for fact in FACT_KEYS:
            fault = find_fault(fact, store.history(), store.law())
            assert fault is not None
            incident = store.open_incident(fact, fault.wrong, fault.right, fault.since, DEMO_NOW, "saving answers")
            store.acquire(incident, "save", 6000)
            Pipeline(store, in_process(sandbox), incident, "save",
                     brain=setup.brain(store, memory, "save", incident, shipped=NOTHING)).run()
            result = score(store, in_process(sandbox).summary(), incident, root / "answer_key.json")
            print(fact, "calls", store.usage(incident), "held", result.held, "wrong", result.wrong_payments, "missed", result.missed)
    answers = Meter(memory, Limits().daily_calls_per_provider).export()
    setup.SHIPPED.write_text(json.dumps(answers, ensure_ascii=False, indent=0, sort_keys=True) + "\n")
    print(f"{len(answers)} answers saved")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
