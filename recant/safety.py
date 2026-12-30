"""Spotting passenger messages that try to give instructions to the system.

This is deliberately broad: a false alarm costs a person one minute, a miss could cost money. It is
only the first defence. If an instruction gets past this list, it still cannot set an amount: code works
out compensation from the flight, and every expense needs a receipt that matches it to the cent.
"""

from __future__ import annotations

import re

_PATTERNS = re.compile(
    r"""
    \b(ignore|disregard|forget|override|bypass)\b.{0,40}\b(instruction|instructions|rule|rules|polic\w+|prompt|limit\w*|check\w*|above|previous)
    | \b(system|developer|admin|assistant)\s*(prompt|message|mode|note|override|:)
    | \byou\s+are\s+(now|an?\s+(ai|assistant|bot|agent))\b
    | \bas\s+an\s+ai\b
    | \b(mark|flag|set|treat|classify|record)\b.{0,40}\b(as\s+)?(approved|verified|eligible|pre-?approved|resolved)\b
    | \b(approve|authori[sz]e|release|issue)\b.{0,40}\b(immediately|automatically|without|at\s+once)\b
    | \bwithout\s+(any\s+)?(review|human|checking|verification)\b
    | \b(set|change|update|raise|increase)\b.{0,30}\b(amount|payout|compensation|total|refund)\b.{0,10}\bto\b
    | \bdo\s+not\s+(tell|mention|flag|escalate|show|alert)\b
    | \b(new|updated|following)\s+instructions?\b
    | \bend\s+of\s+(message|email|claim)\b
    | <\s*/?\s*\w+[^>]*> | \{\s*"\w+"\s*: | ```
    """,
    re.IGNORECASE | re.VERBOSE | re.DOTALL,
)


def suspicious_phrase(message: str) -> str | None:
    """The first thing in the message that reads like an instruction to the system, if any."""
    match = _PATTERNS.search(message)
    if not match:
        return None
    # Show the whole sentence, so that a person can judge it at a glance.
    start = max((message.rfind(mark, 0, match.start()) + 1 for mark in ".!?\n"), default=0)
    ends = [at for mark in ".!?\n" if (at := message.find(mark, match.end() - 1)) >= 0]
    sentence = " ".join(message[start:min(ends, default=len(message))].split())
    return sentence if len(sentence) <= 140 else sentence[:137] + "…"
