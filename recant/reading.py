"""A typed reading of one passenger message, and the checks any reading must pass."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from recant.domain import Claim


@dataclass(frozen=True, slots=True)
class Quote:
    """The exact words a figure came from."""

    kind: str  # meals, hotel, nights or other
    text: str
    value: int  # cents, or a number of nights


@dataclass(frozen=True, slots=True)
class Reading:
    claim: Claim
    quotes: tuple[Quote, ...]
    source: str  # "rules", or the name of the model
    doubts: tuple[str, ...] = ()
    saved: bool = False  # answered from a stored model reply

    @property
    def sure(self) -> bool:
        return not self.doubts

    @property
    def costs(self) -> tuple[Quote, ...]:
        """Every expense in the claim, each with the words it came from."""
        return tuple(q for q in self.quotes if q.kind in ("meals", "hotel"))

    def without_receipt(self, receipts: Sequence[int]) -> tuple[Quote, ...]:
        """The expenses that no receipt matches to the cent. Each receipt can back only one."""
        left, unbacked = list(receipts), []
        for cost in self.costs:
            if cost.value in left:
                left.remove(cost.value)
            else:
                unbacked.append(cost)
        return tuple(unbacked)

    def as_dict(self) -> dict[str, Any]:
        return {
            "claim": {"is_claim": self.claim.is_claim, "meals_cents": self.claim.meals_cents,
                      "hotel_cents": self.claim.hotel_cents, "hotel_nights": self.claim.hotel_nights},
            "quotes": [{"kind": q.kind, "text": q.text, "value": q.value} for q in self.quotes],
            "source": self.source, "doubts": list(self.doubts), "saved": self.saved,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> Reading:
        return cls(Claim(**raw["claim"]), tuple(Quote(**q) for q in raw["quotes"]), raw["source"],
                   tuple(raw["doubts"]), raw["saved"])
