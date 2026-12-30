"""How Recant talks to the payment provider: over HTTP, with timeouts, and never on trust."""

from __future__ import annotations

import json
import random
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

import httpx

from recant.provider.sandbox import Sandbox

TIMEOUT = httpx.Timeout(1.5, connect=1.0)
READ_ATTEMPTS = 6


class ProviderUnavailable(RuntimeError):
    """The provider did not answer a question, even after retries."""


class Uncertain(RuntimeError):
    """We asked for something to be done and do not know whether it was. Look before asking again."""


class PaidMeanwhile(RuntimeError):
    """The booking's total changed since we last looked."""


@dataclass(frozen=True, slots=True)
class Payment:
    key: str
    booking: str
    amount_cents: int
    sent_by: str
    note: str
    at: float

    @classmethod
    def parse(cls, row: dict[str, Any]) -> Payment:
        return cls(row["key"], row["booking"], row["amount_cents"], row["sent_by"], row["note"], row["at"])


@dataclass(frozen=True, slots=True)
class Record:
    payments: tuple[Payment, ...]
    emails: tuple[dict[str, Any], ...]

    @property
    def paid_cents(self) -> int:
        return sum(p.amount_cents for p in self.payments)


def backoff(attempt: int, rng: random.Random) -> float:
    """Exponential with full jitter, so many workers do not retry in step."""
    return rng.uniform(0, min(2.0, 0.1 * 2**attempt))


class ProviderClient:
    def __init__(self, base_url: str, secret: str, transport: httpx.BaseTransport | None = None,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        # Preparing TLS takes longer than the request itself, and a loopback address never uses it.
        self._http = httpx.Client(base_url=base_url, timeout=TIMEOUT, transport=transport, verify=not base_url.startswith("http://"),
                                  headers={"Authorization": f"Bearer {secret}"})
        self._sleep = sleep
        self._rng = random.Random()

    def close(self) -> None:
        self._http.close()

    def pause(self, attempt: int) -> None:
        self._sleep(backoff(attempt, self._rng))

    def _ask(self, route: str, body: dict[str, Any]) -> dict[str, Any]:
        """Questions change nothing, so they are safe to repeat."""
        for attempt in range(READ_ATTEMPTS):
            try:
                response = self._http.post(route, json=body)
                if response.status_code < 400:
                    return response.json()
                if response.status_code < 500:
                    raise ProviderUnavailable(f"{route}: {response.status_code} {response.text[:200]}")
            except httpx.TransportError:
                pass
            self.pause(attempt)
        raise ProviderUnavailable(f"{route}: no answer after {READ_ATTEMPTS} attempts")

    def _tell(self, route: str, body: dict[str, Any]) -> httpx.Response:
        """Instructions are sent once. The caller decides what to do about silence."""
        try:
            response = self._http.post(route, json=body)
        except httpx.TransportError as error:
            raise Uncertain(route) from error
        if response.status_code >= 500:
            raise Uncertain(f"{route}: {response.status_code}")
        return response

    def balances(self, bookings: Sequence[str]) -> dict[str, int]:
        paid = self._ask("balances", {"bookings": list(bookings)})["paid"]
        return {ref: paid.get(ref, 0) for ref in bookings}

    def record(self, booking: str) -> Record:
        body = self._ask("record", {"booking": booking})
        return Record(tuple(Payment.parse(p) for p in body["payments"]), tuple(body["emails"]))

    def find_payment(self, key: str) -> Payment | None:
        row = self._ask("payments/find", {"key": key})["payment"]
        return Payment.parse(row) if row else None

    def summary(self) -> Record:
        body = self._ask("summary", {})
        return Record(tuple(Payment.parse(p) for p in body["payments"]), tuple(body["emails"]))

    def tally(self, reference: str) -> dict[str, int]:
        return self._ask("tally", {"reference": reference})

    def configure(self, *, flaky: bool, staff: bool, seed: int) -> None:
        self._ask("settings", {"flaky": flaky, "staff": staff, "seed": seed})

    def pay(self, key: str, booking: str, amount_cents: int, expected_paid_cents: int, reference: str) -> Payment:
        response = self._tell("payments", {"key": key, "booking": booking, "amount_cents": amount_cents,
                                           "expected_paid_cents": expected_paid_cents, "reference": reference})
        if response.status_code == 409:
            raise PaidMeanwhile(booking)
        response.raise_for_status()
        return Payment.parse(response.json()["payment"])

    def send_email(self, key: str, booking: str, recipient: str, subject: str, body: str) -> None:
        self._tell("emails", {"key": key, "booking": booking, "recipient": recipient,
                              "subject": subject, "body": body}).raise_for_status()


class InProcessTransport(httpx.BaseTransport):
    """Runs the sandbox without a network, for tests and the benchmark. Same client code either way."""

    def __init__(self, sandbox: Sandbox) -> None:
        self.sandbox = sandbox

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        reply = self.sandbox.handle(request.method, request.url.path.strip("/"), json.loads(request.content or b"{}"))
        if reply.hang:
            raise httpx.ReadTimeout("the provider took the request and never answered", request=request)
        return httpx.Response(reply.status, json=reply.body)


def in_process(sandbox: Sandbox) -> ProviderClient:
    return ProviderClient("http://sandbox/", "", InProcessTransport(sandbox), sleep=lambda _: None)
