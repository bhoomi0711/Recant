"""Decides which mode Recant is in, and wires the model parts together."""

from __future__ import annotations

import os
import uuid
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from recant.llm import detective
from recant.llm.brain import ModelBrain
from recant.llm.client import ModelClient, ModelError, providers
from recant.llm.gateway import Gateway
from recant.llm.meter import Meter
from recant.settings import Limits
from recant.store import Store

SHIPPED = Path(__file__).resolve().parent.parent / "demo" / "saved_answers.json"
KEYS = ("GEMINI_API_KEY", "GROQ_API_KEY")


def mode(env: Mapping[str, str] = os.environ, shipped: Path = SHIPPED) -> str:
    """live: a key is set. saved: only the answers that ship with the demo. rules: neither."""
    if any(env.get(key, "").strip() for key in KEYS):
        return "live"
    return "saved" if shipped.exists() else "rules"


def _gateway(store: Store, meter: Meter, client: ModelClient, scope: str, limit: int, incident_id: int | None) -> Gateway:
    def record(agent: str, provider: str, calls: int, hits: int, tokens_in: int, tokens_out: int) -> None:
        store.add_usage(incident_id, agent, provider, calls, hits, tokens_in, tokens_out)

    return Gateway(meter, client, scope, limit, record)


def brain(store: Store, meter_path: Path, workspace: str, incident_id: int, limits: Limits = Limits(),
          client: ModelClient | None = None, env: Mapping[str, str] = os.environ, shipped: Path = SHIPPED) -> ModelBrain | None:
    if mode(env, shipped) == "rules":
        return None
    meter = Meter(meter_path, limits.daily_calls_per_provider, shipped)
    gateway = _gateway(store, meter, client or ModelClient(), f"{workspace}:incident:{incident_id}", limits.incident_calls, incident_id)
    return ModelBrain(gateway, providers(env))


def ask_detective(store: Store, meter_path: Path, workspace: str, complaint: str, limits: Limits = Limits(),
                  client: ModelClient | None = None, env: Mapping[str, str] = os.environ,
                  shipped: Path = SHIPPED) -> dict[str, Any] | None:
    """A model's proposed fault, or None when no model could answer."""
    if mode(env, shipped) == "rules":
        return None
    meter = Meter(meter_path, limits.daily_calls_per_provider, shipped)
    scope = f"{workspace}:investigation:{uuid.uuid4().hex[:8]}"
    gateway = _gateway(store, meter, client or ModelClient(), scope, limits.investigation_calls, None)
    for provider in providers(env):
        try:
            answer, steps, saved = detective.propose(store, gateway, provider, complaint)
            return {"answer": answer, "steps": steps, "saved": saved, "model": provider.model}
        except ModelError:
            continue
    return None
