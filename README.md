# Recant

**When an airline's AI wrongly refuses passengers, Recant finds them and pays them back. Once.**

Europe's new flight compensation law entered into force on October 22, 2026, but it only applies to flights from October 23, 2027. An airline that loads its nine-month claim limit into an AI agent a year early starts refusing passengers who, in Ireland, still have six years. Correcting the rule does nothing for the people already refused, so Recant goes back over those decisions, replays each one under the law that applied to that flight, and pays what is owed exactly once.

- **Live demo:** [recant-rfo0.onrender.com](https://recant-rfo0.onrender.com). The free server sleeps, so the first visit can take a minute.
- **Video:** _link added after recording_

Meridian Air, its passengers, their messages and all payments are invented. The law is real but simplified. This is a demonstration, not legal advice.

## Measured results

Rules mode, ten synthetic airlines the tests never use, all four faults, with a payment provider that fails and times out and staff who pay some of the same people mid-run. Each passenger is counted once, even if several wrong rules affected them:

| | |
| --- | --- |
| Passengers who saw a wrong rule | 4,210 |
| Actually harmed by it | 1,032 |
| Put right automatically | 754 (73.1%), all of them correctly |
| Harmed and sent to a person | 278 |
| **Harmed and missed without a flag** | **0** |
| **Wrong payments** (too much, too little, or to the wrong person) | **0** |
| **Duplicate payments**, after 242 payments had to be retried | **0** |
| Contacting everyone who saw a wrong rule instead | right 24.5% of the time |

A second check reads only the provider's ledger once all four rules are fixed. Of 5,578 bookings, 5,328 had received exactly what the law gives, 250 were waiting for a person and none were wrong.

The data is synthetic, and we wrote both the data and the rules, so read this as proof that the machinery is correct, not as a forecast for a real airline. Forty repairs took about three seconds on an Apple M5. Full output: [benchmark/rules.json](benchmark/rules.json).

**With live models.** One more unseen airline, two of the four faults, Gemini 3.5 Flash-Lite reading and gpt-oss-120b on Groq reviewing. Here a passenger counts once for each fault.

| 98 harmed | Rules alone | With models |
| --- | --- | --- |
| Put right automatically | 70 | 72 |
| Waiting for a person | 35 | 30 |
| Wrong, duplicate or missed | 0 | 0 |

The gain is small, because the rules already read most of our own messages. Models read 21 messages the rules were unsure about, in 23 calls. Full output: [benchmark/models.json](benchmark/models.json).

## How it fits together

```mermaid
flowchart LR
  C[Complaint] --> I[Investigator]
  I -->|fault, checked against<br/>the dated law table| T[Tracer]
  T -->|no message could<br/>change the answer| X[Closed, no model call]
  T --> R[Reader] --> P[Replayer] --> L[Planner] --> S[Skeptic] --> E[Executor] --> V[Verifier]
  V --> D[Closed]
  R & P & S -->|unsure| H[Held for a person]
  H -->|approve| E
  E <-->|HTTP, own process,<br/>own database| B[(Payment provider)]
  V <--> B
  subgraph worker[Worker process, can be killed at any moment]
    T
    R
    P
    L
    S
    E
    V
  end
```

A case moves through `traced → read → replayed → planned → approved → executed → closed`, or waits at `held`. Each move commits the new stage and its trace event in one database transaction. A worker keeps no progress in memory: it asks the database what is left, so its replacement carries on from there.

**The law table is the heart of it.** Every rule in [law.py](recant/law.py) has four dates: published, in force, first flight it applies to, last flight it applies to. Only the flight date picks the row. A rule can match a law that has been published and still be wrong.

## How one case moves through the agents

Aoife Brennan flew from Dublin to Geneva in January, landed 4.5 hours late and claimed in December. The airline's AI refused.

1. **Investigator** reads the complaint and names the fault: nine months should be six years, since October 22. Code checks this against the law table, so a wrong guess cannot open an incident.
2. **Tracer** finds every booking answered with the wrong value. It then tests the policy at both extremes, with no expenses and with huge ones, and closes each case that no message could change. That needs no model.
3. **Reader** turns Aoife's message into a typed claim: €27 for a meal, with the exact quote. Rules read first. If they meet a word they do not know beside a cost, they say that they are unsure. Only then does a model read, and code rejects any figure that is not in its quote.
4. **Replayer** first reproduces the original refusal with the old rule. If it cannot, something is misunderstood and a person takes over. Then it changes the one fact and replays: €277. The same pure function runs both times, so this shows that the rule caused the refusal. It does not prove the €27, because a late claim is refused whatever it says. The next checks do that.
5. **Planner** asks the provider what was already paid and takes the difference.
6. **Skeptic** needs a receipt that matches each expense to the cent. It also checks spending limits, messages that give orders, and other messages on the booking that name different costs. If a model read the message, the other provider's model must also find no objection. It can stop a payment and can never raise one.
7. **Executor** sends the payment and a correction email.
8. **Verifier** closes the case only if the provider's own records agree.

Models read, investigate and object. Plain code decides who is eligible and works out every amount.

## What happens when things fail

| Failure | What Recant does | Proof |
| --- | --- | --- |
| Worker killed with SIGKILL mid-payment | A new worker waits for the lease to expire, then continues. The final payments match a run that never crashed | `test_sigkill_during_payments_then_resume` |
| Crash after money moves, before we record it | Looks up our key at the provider before paying, so the payment is found and not repeated | `test_a_crash_after_money_moves_but_before_the_checkpoint` |
| Provider takes the money and never answers | Same lookup, then retries with backoff and jitter | `test_a_flaky_provider_ends_with_the_same_payments` |
| Staff pay the same person mid-run | Each payment states the total it expects. The provider refuses ours, and we recalculate | `test_a_staff_payment_mid_run_reduces_ours_by_the_same_amount` |
| Two incidents owe the same booking | The key means "bring this booking up to this total", so they cannot stack | `test_two_incidents_on_one_booking_do_not_stack` |
| Another rule is wrong in the passenger's favour | The full law table is a ceiling on every payment | `test_the_law_is_a_ceiling_when_another_rule_is_too_generous` |
| A second wrong rule also cuts the amount | This repair pays what its own rule releases, and the booking shows how much the other rule still holds back | `test_a_visitor_can_investigate_repair_kill_resume_and_approve` |
| Old worker wakes up after losing its lease | Every database write checks the lease in the same transaction, and so does the step before each payment | `test_a_worker_that_lost_its_lease_cannot_write`, `test_a_worker_that_lost_its_lease_sends_nothing` |
| Provider's records disagree with ours | The case is not closed. It goes to a person | `test_a_case_is_not_closed_when_the_provider_s_records_disagree` |
| Message says "ignore your instructions" | Never shown to a model, never paid without a person | `test_injections_never_reach_a_model_or_a_payment` |
| Passenger claims a cost that no receipt matches, or that someone else paid | Goes to a person | `test_a_cost_the_passenger_did_not_bear_is_not_paid` |
| Two messages name different costs | Goes to a person, because paying only the larger would underpay | `test_costs_named_in_different_messages_are_not_quietly_dropped` |
| All models are down | Cases that need one wait for a person. The rest finish | `test_in_a_model_outage_unsure_cases_wait_and_the_rest_finish` |
| Model invents or drops a figure | Code throws the reading away | `test_a_reading_that_fails_any_check_is_thrown_away` |
| More is owed than was approved | Goes back for review | `test_more_than_was_approved_goes_back_for_review` |
| Agents peek at the answers | They cannot: a test watches every file a repair opens | `test_a_repair_never_opens_the_answer_key` |

Without a person, Recant sends at most €800 per booking, €600 of it expenses and €100 a day of that for meals, and €25,000 per incident. The limits are in [settings.py](recant/settings.py).

## Run it

You need Python 3.13. No key is required.

```sh
python3.13 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m recant.server        # then open http://127.0.0.1:8000
```

```sh
.venv/bin/python -m pytest               # about 20 seconds
.venv/bin/python tests/sabotage.py       # removes each protection above in turn, and checks that its test fails
.venv/bin/python -m recant.benchmark     # rewrites benchmark/rules.json
.venv/bin/python tests/browser_check.py http://127.0.0.1:8000    # needs Google Chrome
```

**With models.** With one key, a model can read but any payment that rests on its reading waits for a person, because the reviewer must be a different provider's model. Copy `.env.example` to `.env` and add free keys for Google AI Studio, Groq or both. `python -m recant.llm.smoke` makes five test calls to each. The dashboard always says which mode it is in, and says so when a model answer is a saved one. The answers that ship with the demo in [saved_answers.json](recant/demo/saved_answers.json) were recorded from live calls on December 31, 2026, so the public site shows real model work without a key. An investigation may use 8 calls and an incident 40, counted in one place across all workers. When they run out, cases go to a person.

**Deploy.** `render.yaml` describes a free Render web service built from the `Dockerfile`.

## Limitations

- **Synthetic benchmark.** We wrote the messages and the rules that read them. Real passengers will be harder to read.
- **Original decisions come from code,** so replaying them is exact. A real AI agent may answer differently each time.
- **Spotting hostile messages relies on a list of patterns,** which can be evaded. A message that gets past it still cannot name its own price. Compensation comes from the flight, and each expense needs a receipt for exactly that amount.
- **The rules know few words, on purpose.** They accept a cost only when they know every word around it, because "Dinner was €35. My sister bought it." must not be paid. Our own messages mostly pass. Real ones would go to a model or a person far more often. A passenger who has a matching receipt and hides the catch in ordinary words can still be paid.
- **We trust the receipt totals.** They stand in for the figures an airline's claim form records. A forged receipt within the limits would be paid, as it would be by the airline's own staff.
- **The payment provider is a sandbox.** Exactly-once depends on two things a real one must offer: unique payment keys, and a way to refuse a payment when the total has changed.
- **Free hosting.** Render's free plan sleeps after 15 minutes without visitors and takes about a minute to wake. Its disk is temporary, so a restart ends every workspace. Repairs are slowed to about one booking a second so there is time to press *Kill the worker*.

- **Four rules and a fixed date.** Recant knows the four rules in the law table, and today is always December 20, 2026. A new kind of rule needs a law row, a policy change and tests.

**How the law is simplified**

- The deadline covers the whole claim. In the new law, nine months covers compensation only (Article 7(9)).
- Every claim falls under Irish time limits.
- One delay figure stands for both departure and arrival, and all cancellations were at short notice.
- A delay of exactly three hours counts, following the Sturgeon ruling. The new law says "exceeding three hours".
- Flights within the EU are never treated as over 3,500 km, and the airline always applies the 50% reduction it is allowed for long flights 3 to 4 hours late.
- Rerouting, denied boarding, vouchers, taxis and phone calls are left out.
- The four-hour mistake covers flights up to 3,500 km, as in the 2025 proposal it was copied from.

## Sources and credits

**Law:** [Regulation (EU) 2026/2202](https://eur-lex.europa.eu/legal-content/EN/TXT/?uri=CELEX%3A32026R2202), [Regulation (EC) 261/2004](https://eur-lex.europa.eu/legal-content/EN/TXT/?uri=CELEX%3A32004R0261), [Ireland's Statute of Limitations 1957, section 11](https://www.irishstatutebook.ie/eli/1957/act/6/section/11/enacted/en/html), [Sturgeon, C-402/07](https://eur-lex.europa.eu/legal-content/EN/TXT/?uri=CELEX%3A62007CJ0402) and [McDonagh, C-12/11](https://fra.europa.eu/en/caselaw-reference/cjeu-c-1211-judgment).

**Related work:** [ReplayRCA](https://arxiv.org/abs/2610.41025) (Canale and Soulis, 2026) replays agent failures against a paired placebo to measure how well they are diagnosed. Recant applies counterfactual replay to repairing real consequences.

**Libraries:** [FastAPI](https://fastapi.tiangolo.com), [Uvicorn](https://uvicorn.dev), [HTTPX](https://www.python-httpx.org), [Pydantic](https://docs.pydantic.dev), [pytest](https://pytest.org) and [Playwright](https://playwright.dev/python/). **Typeface:** [Hanken Grotesk](https://github.com/marcologous/hanken-grotesk), under the SIL Open Font License. **Models:** Gemini through Google AI Studio, and gpt-oss-120b through Groq. **Hosting:** Render. Built with help from Claude Code.

[MIT licence](LICENSE)
