"""Removes one protection at a time, in a copy, and checks that the test named for it fails.

    python tests/sabotage.py

A test that still passes with its protection gone proves nothing. This is how we found several.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LEFT_OUT = shutil.ignore_patterns(".git", ".venv", "var", "__pycache__", ".pytest_cache")

# What to break, where, the code to replace, what to put there, and the test that must notice.
SABOTAGE = [
    ("A new worker gives up on the lease", "worker.py", "LEASE_SECONDS * 3)", "0)", "test_sigkill_during_payments_then_resume"),
    ("No key lookup after a crash", "provider/client.py", "Payment.parse(row) if row else None", "None",
     "test_a_crash_after_money_moves_but_before_the_checkpoint"),
    ("No key lookup after a timeout", "provider/client.py", "Payment.parse(row) if row else None", "None",
     "test_a_flaky_provider_ends_with_the_same_payments"),
    ("The provider ignores the expected total", "provider/sandbox.py", "if paid != expected:", "if False:",
     "test_a_staff_payment_mid_run_reduces_ours_by_the_same_amount"),
    ("Every payment gets a new key", "agents/executor.py", 'return f"recant:{booking}:{target_cents}"',
     'import time; return f"recant:{booking}:{target_cents}:{time.monotonic_ns()}"', "test_two_incidents_on_one_booking_do_not_stack"),
    ("No legal ceiling", "replay.py", "due = min(replay, ceiling)", "due = replay", "test_the_law_is_a_ceiling_when_another_rule_is_too_generous"),
    ("Writes ignore the lease", "store.py", "WHERE id = ? AND lease_owner = ?\", (incident_id, owner)).fetchone()",
     "WHERE id = ?\", (incident_id,)).fetchone()", "test_a_worker_that_lost_its_lease_cannot_write"),
    ("Payments ignore the lease", "pipeline.py", "still_ours=lambda: self.store.check_lease(self.incident_id, self.owner)",
     "still_ours=lambda: None", "test_a_worker_that_lost_its_lease_sends_nothing"),
    ("No heartbeat", "worker.py", "if not store.renew(incident_id, owner, LEASE_SECONDS):", "if False:",
     "test_the_heartbeat_keeps_a_slow_worker_in_charge"),
    ("The Verifier always agrees", "agents/verifier.py", "    if problem:", "    if False:",
     "test_a_case_is_not_closed_when_the_provider_s_records_disagree"),
    ("Orders in messages are ignored", "agents/reader.py", "phrase = suspicious_phrase(decision.message)", "phrase = None",
     "test_injections_never_reach_a_model_or_a_payment"),
    ("Receipts are not matched", "agents/skeptic.py", "unbacked = reading.without_receipt(decision.receipts)", "unbacked = ()",
     "test_a_cost_the_passenger_did_not_bear_is_not_paid"),
    ("“My insurer paid” is ignored", "reader_rules.py", "(paid_back := _PAID_BACK.search(message))", "(paid_back := None)",
     "test_a_cost_the_passenger_did_not_bear_is_not_paid"),
    ("Words the rules do not know are ignored", "reader_rules.py", "    return None\n\n\n@lru_cache", "    return None\n\n\n_unknown_word = lambda *_: None\n\n\n@lru_cache",
     "test_a_cost_the_passenger_did_not_bear_is_not_paid"),
    ("Conflicting costs are ignored", "agents/skeptic.py", "    if conflict:", "    if False:",
     "test_costs_named_in_different_messages_are_not_quietly_dropped"),
    ("Doubts are ignored", "reading.py", "        return not self.doubts", "        return True",
     "test_in_a_model_outage_unsure_cases_wait_and_the_rest_finish"),
    ("A model's figures are believed", "llm/brain.py", "if cents not in [f.cents for f in figures.money(quote)[0]]:", "if False:",
     "test_a_reading_that_fails_any_check_is_thrown_away"),
    ("The approved amount is ignored", "agents/executor.py", "if amount > approved:", "if False:", "test_more_than_was_approved_goes_back_for_review"),
    ("The pipeline opens the answer key", "pipeline.py", "        ctx = self._load()\n",
     "        ctx = self._load()\n        [open(p).close() for p in __import__('glob').glob("
     "str(self.store.con.execute('PRAGMA database_list').fetchone()[2]).replace('recant.db', 'answer_key.json'))]\n",
     "test_a_repair_never_opens_the_answer_key"),
    ("The scorer misses overpayments", "scoring.py", "over = total > allowed", "over = False",
     "test_the_scorer_notices_a_second_payment_under_another_key"),
    ("Request size is not measured", "server.py", "if len(body) > self.limit:", "if False:",
     "test_a_body_is_measured_as_it_arrives_not_as_it_is_declared"),
    ("Workers are counted without a lock", "workspaces.py", "            with self._starting:\n", "            if True:\n",
     "test_the_worker_limit_holds_when_everyone_starts_at_once"),
]


def attempt(row: tuple[str, str, str, str, str]) -> tuple[str, str, bool]:
    what, file, old, new, test = row
    with tempfile.TemporaryDirectory() as scratch:
        copy = Path(scratch) / "recant"
        shutil.copytree(ROOT, copy, ignore=LEFT_OUT)
        source = copy / "recant" / file
        text = source.read_text()
        assert text.count(old) == 1, f"{what}: the code to break was found {text.count(old)} times"
        source.write_text(text.replace(old, new))
        done = subprocess.run([sys.executable, "-m", "pytest", "-x", "-q", "-k", test], cwd=copy, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, timeout=120)
    return what, test, done.returncode == 1  # 1 means that tests ran and failed


def main() -> int:
    with ThreadPoolExecutor(5) as pool:
        results = list(pool.map(attempt, SABOTAGE))
    for what, test, noticed in results:
        print(f"{'noticed' if noticed else 'NOT NOTICED':<12}{what:<44}{test}")
    return 0 if all(noticed for *_, noticed in results) else 1


if __name__ == "__main__":
    sys.exit(main())
