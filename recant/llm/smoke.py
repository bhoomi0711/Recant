"""Five live calls to each provider, to prove that the wire format works before trusting it.

    python -m recant.llm.smoke

Uses invented messages only. Prints what came back, never the key.
"""

from __future__ import annotations

import json
import sys
import time

from recant import env
from recant.llm.brain import OBJECTION_SCHEMA, READER_PROMPT, READING_SCHEMA, SKEPTIC_PROMPT, check_reading
from recant.llm.client import ModelClient, ModelError, Provider, providers, request_body, typed
from recant.llm.detective import PROMPT, TOOLS

MESSAGES = ("€48 went on keeping the children going until boarding. Please pay me what I am owed.",
            "Somewhere to sleep for two nights set me back €180. I also missed a €90 tour. I want to claim.",
            "The wait left me €22 out of pocket at the airport. I'm just asking, do I qualify for anything?")


def _call(client: ModelClient, provider: Provider, label: str, body: dict[str, object]) -> dict[str, object] | None:
    started = time.perf_counter()
    try:
        answer = client.call(provider, body)
    except ModelError as error:
        print(f"  FAILED {label}: {error}")
        return None
    print(f"  ok {label}: {time.perf_counter() - started:.1f}s, {answer.tokens_in} tokens in, {answer.tokens_out} out")
    return answer.message


def main() -> int:
    env.load()
    client, failures = ModelClient(), 0
    for provider in providers():
        print(provider.name, provider.model, "" if provider.key else "(no key, skipped)")
        if not provider.key:
            failures += 1
            continue
        for message in MESSAGES:
            body = request_body(provider, [{"role": "system", "content": READER_PROMPT},
                                           {"role": "user", "content": "Message:\n" + json.dumps(message, ensure_ascii=False)}], READING_SCHEMA, None)
            answer = _call(client, provider, "reading", body)
            try:
                print("     ", check_reading(message, typed(answer), provider.model, False).claim if answer else "no answer")
            except ModelError as error:
                print("      rejected by code:", error, typed(answer) if answer else "")
                failures += 1
            failures += answer is None
        body = request_body(provider, [{"role": "system", "content": SKEPTIC_PROMPT},
                                       {"role": "user", "content": "Message:\n\"Dinner was €20. Please pay me.\"\n\nReading:\n{\"food_and_drink\": \"€0\"}"}],
                            OBJECTION_SCHEMA, None)
        answer = _call(client, provider, "objection", body)
        failures += answer is None
        print("     ", typed(answer) if answer else "no answer")
        body = request_body(provider, [{"role": "system", "content": PROMPT}, {"role": "user", "content": "I was told nine months was the limit."}], None, TOOLS)
        answer = _call(client, provider, "tool call", body)
        failures += not (answer and answer.get("tool_calls"))
        print("     ", json.dumps(answer)[:600] if answer else "no answer")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
