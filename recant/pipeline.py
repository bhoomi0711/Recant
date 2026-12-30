"""Moves every case of one incident through the agents.

There is no in-memory progress to lose. Each pass asks the database which cases are at which stage,
so a new worker continues exactly where a dead one stopped.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import datetime

from recant.agents import executor, planner, reader, replayer, skeptic, tracer, verifier
from recant.agents.context import Brain, Context, hold
from recant.facts import LABELS, say
from recant.provider.client import ProviderClient, ProviderUnavailable
from recant.replay import Replayer
from recant.settings import Limits, Pace
from recant.store import Case, LeaseLost, Step, Store

SCREEN_BATCH = 20
CATCH_UP_SECONDS = 5.0


class Pipeline:
    def __init__(self, store: Store, provider: ProviderClient, incident_id: int, owner: str, *,
                 brain: Brain | None = None, limits: Limits = Limits(), pace: Pace = Pace(),
                 sleep: Callable[[float], None] = time.sleep) -> None:
        self.store, self.provider, self.incident_id, self.owner = store, provider, incident_id, owner
        self.brain, self.limits, self.pace, self.sleep = brain, limits, pace, sleep
        self._due = time.monotonic()

    def run(self) -> None:
        ctx = self._load()
        if not ctx.incident.traced:
            rule = LABELS[ctx.incident.fact].lower()
            self.store.open_cases(self.incident_id, sorted(ctx.files), self.owner,
                                  f"Found {len(ctx.files)} bookings answered while the {rule} was "
                                  f"“{say(ctx.incident.fact, ctx.incident.wrong_value)}”")
        while not self.store.finish(self.incident_id, self.owner):
            self._pass(ctx)
            ctx.replayer = self._replayer(ctx)  # another incident may have corrected a rule meanwhile

    def _load(self) -> Context:
        incident = self.store.incident(self.incident_id)
        files = self.store.files_between(incident.started_at, incident.ended_at)
        first = Replayer(incident, frozenset(), self.store.history(), self.store.law())
        ctx = Context(incident, tracer.affected(files, first), first, self.provider, self.limits, self.brain,
                      requests=lambda ref: self.store.file(ref, datetime.min, incident.ended_at).decisions,
                      still_ours=lambda: self.store.check_lease(self.incident_id, self.owner))
        ctx.replayer = self._replayer(ctx)
        return ctx

    def _replayer(self, ctx: Context) -> Replayer:
        others = frozenset(i.fact for i in self.store.incidents() if i.id != self.incident_id)
        return Replayer(ctx.incident, others, ctx.replayer.history, ctx.replayer.law)

    # --- one pass over the stages, in order ----------------------------------------------------

    def _pass(self, ctx: Context) -> None:
        doubtful = self._screen(ctx, self._at("traced"))
        for case in doubtful:
            self._commit(case, self._safely(reader.NAME, lambda: reader.read(ctx, case)))
        for case in self._at("read"):
            self._commit(case, self._safely(replayer.NAME, lambda: replayer.replay(ctx, case)))
        self._plan(ctx, self._at("replayed"))
        self._review(ctx, self._at("planned"))
        for case in self._at("approved"):
            self._beat(self.pace.payment_seconds)
            self._commit(case, self._safely(executor.NAME, lambda: executor.execute(ctx, case)))
            if case.stage == "executed":
                self._commit(case, self._safely(verifier.NAME, lambda: verifier.verify(ctx, case)))
        for case in self._at("executed"):  # left behind by a worker that died in between
            self._commit(case, self._safely(verifier.NAME, lambda: verifier.verify(ctx, case)))

    @staticmethod
    def _safely(agent: str, work: Callable[[], Step]) -> Step:
        """One booking that breaks an agent goes to a person. Without this, it would stop every worker
        that came after, and nobody behind it would be paid. Commits stay outside, so losing the
        lease or the database still stops the worker."""
        try:
            return work()
        except LeaseLost:
            raise
        except Exception as error:
            return hold(agent, f"something unexpected went wrong ({type(error).__name__}), so nothing more was done")

    def _beat(self, seconds: float) -> None:
        """Keeps the live demo to a schedule. Time lost to a slow server or a silent provider is caught up,
        so a repair takes about as long on a small server as on a fast one."""
        if seconds:
            now = time.monotonic()
            self._due = max(self._due + seconds, now - CATCH_UP_SECONDS)
            self.sleep(max(0.0, self._due - now))

    def _at(self, stage: str) -> list[Case]:
        return self.store.cases(self.incident_id, stage)

    def _commit(self, case: Case, step: Step) -> None:
        self.store.advance([(case, step)], self.owner)

    def _screen(self, ctx: Context, cases: list[Case]) -> list[Case]:
        doubtful: list[Case] = []
        for start in range(0, len(cases), SCREEN_BATCH):
            moves = []
            for case in cases[start:start + SCREEN_BATCH]:
                step = tracer.screen(ctx, case)
                if step:
                    moves.append((case, step))
                else:
                    doubtful.append(case)
            self.store.advance(moves, self.owner)
            self._beat(self.pace.screening_seconds)
        return doubtful

    def _plan(self, ctx: Context, cases: list[Case]) -> None:
        if not cases:
            return
        try:
            paid = self.provider.balances([c.booking for c in cases])  # one question for all of them
        except ProviderUnavailable:
            reason = "the payment provider could not say what was already paid"
            for case in cases:
                self._commit(case, hold(planner.NAME, reason))
            return
        for case in cases:
            self._commit(case, self._safely(planner.NAME, lambda: planner.plan(ctx, case, paid[case.booking])))

    def _review(self, ctx: Context, cases: list[Case]) -> None:
        if not cases:
            return
        # The budget counts everything approved by code so far, including before a crash.
        spent = sum(c.data["approval"]["amount_cents"] for c in self.store.cases(self.incident_id)
                    if c.stage in ("approved", "executed", "closed") and c.data.get("approval", {}).get("by") == "code")
        for case in cases:
            step = self._safely(skeptic.NAME, lambda: skeptic.review(ctx, case, spent))
            self._commit(case, step)
            if step.stage == "approved":
                spent += case.data["approval"]["amount_cents"]
