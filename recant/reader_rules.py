"""Reading a passenger's message with plain rules.

The most important thing these rules do is admit when they are unsure. A figure they cannot place is
reported as a doubt, because a figure quietly dropped is a passenger quietly underpaid.
"""

from __future__ import annotations

import re
from functools import lru_cache

from recant import figures
from recant.domain import Claim
from recant.reading import Quote, Reading

_FOOD = r"meals?|foods?|dinners?|lunch(?:es)?|breakfasts?|sandwich(?:es)?|snacks?|coffees?|drinks?|bite|caf[eé]s?|restaurants?|ate|eat|eating|pizzas?|groceries"
_HOTEL = r"hotels?|rooms?|accommodation|hostels?|inn|guest\s?house|b&b|airbnb|lodging"
# Costs we may safely ignore. Dismissing a figure can leave a passenger underpaid without anyone
# noticing, so a bare "flight" is not enough, and a taxi is left out because the law can cover it.
_OTHER = (r"tickets?|fares?|parking|baggage|luggage|suitcase|compensation|owed|entitled|insurance|"
          r"(?:paid|cost|price)\b[^.]{0,20}\bfor\s+(?:the|my|our)\s+flights?")
# These mean a figure may not be a simple cost: a price each, a sum of others, or money received.
_UNCLEAR = (r"vouchers?|per|each|apiece|total|altogether|in\s+all|a\s+day|a\s+night|nightly|a\s+head|about|around|roughly|"
            r"approximately|nearly|almost|refunded|reimbursed|already\s+(?:paid|gave)|gave\s+me|split|half|between\s+us|instead|"
            r"allowance|maximum|minimum|limit|up\s+to|at\s+least|should|would|could|seems?|fair|"
            r"(?:did\s?n[o']?t|never|not)\s+(?:pay|paid|spend|spent|cost)")
# Someone else may have paid already. One such phrase anywhere puts every cost in doubt.
_PAID_BACK = re.compile(
    r"\binsur(?:er|ers|ance)\b|\bemployer\b|\bmy\s+(?:company|work|boss|bank)\b|\ballowance\b|\bcovered\s+(?:it|that|this|my|the|our|by|everything)\b"
    r"|\b(?:already|has|have|had|was|were|been|got)\s+(?:\w+\s+)?(?:covered|reimbursed|refunded|repaid|paid\s+back)\b|\bpaid\s+(?:it|that|me|us)\s+back\b"
    r"|\b(?:airline|airport|you|they|staff|crew)\s+(?:have\s+|has\s+|had\s+)?(?:already\s+)?(?:paid|covered|reimbursed|refunded)\b", re.IGNORECASE)
_CATEGORIES = {name: re.compile(rf"\b(?:{words})\b", re.IGNORECASE)
               for name, words in {"meals": _FOOD, "hotel": _HOTEL, "other": _OTHER}.items()}
_UNCLEAR_RE = re.compile(rf"\b(?:{_UNCLEAR})\b", re.IGNORECASE)

_QUESTION = re.compile(
    r"\b(?:just|only)\s+(?:asking|wondering|checking|want\s+to\s+know|curious)|\bnot\s+(?:making\s+a\s+claim|claiming|a\s+claim)"
    r"|\b(?:do|would|did|does)\s+(?:i|we|this|that|it)\s+(?:even\s+)?(?:qualify|count)|\b(?:am\s+i|are\s+we|would\s+i\s+be)\s+(?:entitled|eligible|covered)"
    r"|\bcan\s+you\s+tell\s+me\s+(?:if|whether)|\bis\s+this\s+(?:something\s+)?covered", re.IGNORECASE)
_CLAIM = re.compile(
    r"\b(?:want|like|wish|need|writing|here)\s+to\s+(?:make\s+a\s+)?claim|\b(?:i\s*am|i'm|we\s*are|we're)\s+claiming|\bmy\s+claim\b|\bclaim\s+for\b"
    r"|\bplease\s+(?:pay|compensate|refund|reimburse|send|process|transfer)|\bpay\s+me\b|\breimburse\s+me|\bcompensate\s+me"
    r"|\brequest(?:ing)?\s+(?:my\s+)?(?:compensation|payment|reimbursement)|\bi\s+expect\s+(?:to\s+be\s+paid|compensation|payment)", re.IGNORECASE)
_NOT_CLAIMING = re.compile(r"\bnot\s+(?:making\s+a\s+claim|claiming|a\s+claim)", re.IGNORECASE)

_SENTENCE = re.compile(r"(?<=[.!?;])\s+|\n+")
_CLAUSE = re.compile(r"(?<!\d),|,(?!\d)|[;:()\n]|(?<=[.!?])\s+|\s[-–]\s|\b(?:and|plus|but|while|then|so|because|which)\b", re.IGNORECASE)


def _pieces(message: str, splitter: re.Pattern[str]) -> list[tuple[int, int]]:
    edges, start = [], 0
    for match in splitter.finditer(message):
        edges.append((start, match.start()))
        start = match.end()
    edges.append((start, len(message)))
    return edges


def _around(pieces: list[tuple[int, int]], position: int) -> tuple[int, int]:
    return next(((s, e) for s, e in pieces if s <= position < e), pieces[-1])


def _category(text: str) -> str | None:
    hits = [name for name, pattern in _CATEGORIES.items() if pattern.search(text)]
    return hits[0] if len(hits) == 1 else None


@lru_cache(maxsize=4096)
def read(message: str) -> Reading:
    doubts: list[str] = []
    quotes: list[Quote] = []
    totals = {"meals": 0, "hotel": 0, "other": 0}

    found, unread = figures.money(message)
    doubts += [f"cannot read the amount “{text}”" for text in unread]
    doubts += [f"cannot tell what the number {text} means" for text in figures.stray_numbers(message, found)]

    clauses, sentences = _pieces(message, _CLAUSE), _pieces(message, _SENTENCE)
    for figure in found:
        start, end = _around(clauses, figure.start)
        category = _category(message[start:end])
        if category is None:
            # Look at the whole sentence, but only when this is the only figure in it, and only to
            # recognise a cost. A figure is never dismissed on the strength of a distant word.
            wide_start, wide_end = _around(sentences, figure.start)
            if sum(wide_start <= f.start < wide_end for f in found) == 1:
                start, end = wide_start, wide_end
                category = _category(message[start:end])
                category = None if category == "other" else category
        words = message[start:end].strip(" ,.;:")
        if category is None:
            doubts.append(f"cannot tell what {figure.text} was for")
        elif category != "other" and _UNCLEAR_RE.search(words):
            doubts.append(f"cannot tell whether {figure.text} was a simple cost")
        else:
            totals[category] += figure.cents
            quotes.append(Quote(category, words, figure.cents))

    if (totals["meals"] or totals["hotel"]) and (paid_back := _PAID_BACK.search(message)):
        doubts.append(f"cannot tell whether someone else already paid (“{paid_back.group(0)}”)")

    stays = {count: text for count, text in figures.nights(message)}
    nights: int | None = None
    if len(stays) == 1:
        nights, text = next(iter(stays.items()))
        quotes.append(Quote("nights", text, nights))
    elif len(stays) > 1 and totals["hotel"]:
        doubts.append("cannot tell which number of nights is right")

    asks, claims = bool(_QUESTION.search(message)), bool(_CLAIM.search(_NOT_CLAIMING.sub(" ", message)))
    if asks == claims:
        doubts.append("cannot tell whether this is a claim or a question")

    return Reading(Claim(claims and not asks, totals["meals"], totals["hotel"], nights),
                   tuple(quotes), "rules", tuple(doubts))
