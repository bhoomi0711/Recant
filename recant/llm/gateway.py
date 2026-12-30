"""Asks one provider one question: from memory if possible, within budget, and politely."""

from __future__ import annotations

import hashlib
import json
import random
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from recant.llm.client import ModelClient, ModelError, Provider, RateLimited, request_body
from recant.llm.meter import Meter, OutOfBudget

ATTEMPTS = 2
LONGEST_WAIT = 25.0  # beyond this, the backup is a better use of time


@dataclass(frozen=True, slots=True)
class Result:
    message: dict[str, Any]
    saved: bool


# agent, provider, calls, cache hits, tokens in, tokens out
Record = Callable[[str, str, int, int, int, int], None]


class Gateway:
    def __init__(self, meter: Meter, client: ModelClient, scope: str, scope_limit: int, record: Record,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        self.meter, self.client, self.scope, self.scope_limit, self.record, self.sleep = meter, client, scope, scope_limit, record, sleep

    def ask(self, agent: str, provider: Provider, messages: list[dict[str, Any]], *, schema: dict[str, Any] | None = None,
            tools: list[dict[str, Any]] | None = None) -> Result:
        """Raises ModelError when this provider cannot answer. The caller decides who to try next."""
        body = request_body(provider, messages, schema, tools)
        key = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
        saved = self.meter.recall(key)
        if saved:
            self.record(agent, provider.name, 0, 1, 0, 0)
            return Result(saved.message, saved.shipped)
        if not provider.key:
            raise ModelError(f"no key for {provider.name}")
        last: ModelError = ModelError("not tried")
        for attempt in range(ATTEMPTS):
            self._wait_for_turn(provider)
            try:
                answer = self.client.call(provider, body)
            except RateLimited as error:
                self.record(agent, provider.name, 1, 0, 0, 0)
                wait = error.retry_after if error.retry_after is not None else 5.0 * (attempt + 1)
                if wait > LONGEST_WAIT:
                    raise
                last = error
                self.sleep(wait + random.uniform(0, 1))
            except ModelError as error:
                self.record(agent, provider.name, 1, 0, 0, 0)
                last = error
                self.sleep(random.uniform(0.3, 1.5))
            else:
                self.record(agent, provider.name, 1, 0, answer.tokens_in, answer.tokens_out)
                self.meter.remember(key, provider, answer.message)
                return Result(answer.message, False)
        raise last

    def _wait_for_turn(self, provider: Provider) -> None:
        waited = 0.0
        while True:
            try:
                wait = self.meter.take(provider, self.scope, self.scope_limit)
            except OutOfBudget as error:
                raise ModelError(str(error)) from error
            if not wait:
                return
            waited += wait
            if waited > LONGEST_WAIT * 2:
                raise ModelError(f"{provider.name} is too busy")
            self.sleep(wait)
