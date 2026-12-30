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
# A cost counts only when the rules know every word around it. There are endless ways to say that somebody
# else paid ("My sister bought it."), so a list of phrases to refuse would always miss one. An unknown word
# is a doubt, which costs a second look instead of a wrong payment.
_PLAIN = frozenset(  # allowed in a sentence that names a figure
    "a an the this that there it i we my our me at in on of to for by near with and then while until after before "
    "is was were are be had have has spent spend paid pay cost costs costing came come bought buy grabbed charged ordered needed "
    "bill bills price receipt receipts euro euros eur airport terminal gate station city town nearby next same first last second third "
    "day days night nights morning evening afternoon hour hours time waiting waited wait stuck stranded stay stayed staying slept sleep "
    "ticket tickets fare fares flight flights parking some something quick small simple cheap basic hot cold single double plus also just "
    "because so which".split())
_SPENDING = frozenset("spent spend paid pay cost costs costing bought buy grabbed charged ordered needed bill bills price ticket tickets fare fares".split())
_TALK = (_PLAIN - _SPENDING) | frozenset(  # allowed in the other sentences. Nothing about spending, other people or refusing.
    "hello hi hey dear good team sir madam regards thanks kind best sincerely here am i'm we're i've "
    "flew fly flying flown plane aircraft landed arrived arrive arriving departed late delay delayed delays cancelled canceled schedule behind "
    "end got get boarding crew pilot captain storm weather bad fog snow wind strike air traffic control technical fault part replaced repaired "
    "closed airport's somewhere else incoming short said told apparently blame due during long whole from had "
    "booking reference number claim claiming claims compensation owed entitled any what process send request requesting please reimburse "
    "compensate want would like make writing write wrote about as expect hope hear soon message following up earlier nowhere dragged enough "
    "attached how much many minutes january february march april may june july august september october november december".split())
_HARMLESS = re.compile(  # phrases that are fine whole, though one of their words is not allowed alone
    r"\bno\s+crew\b|\bas\s+well\b|\b(?:but\s+)?never\s+mind\s+that\b|\bin\s+the\s+first\s+place\b|\bthank\s+you\b|\bplease\s+pay\s+me\b|\b(?:from|to|with)\s+you\b"
    r"|\bthey\s+(?:said|were|told\s+us)\b|\b(?:said|told)\s+(?:to\s+)?us\b|\byou\s+cancell?ed\b|\byour\s+(?:\w+\s+to\s+\w+\s+)?flight\b|\b\w*\d\w*\b",
    re.IGNORECASE)
_KNOWN = re.compile(rf"\b(?:{_FOOD}|{_HOTEL}|{figures.WORD_NUMBER})\b", re.IGNORECASE)
# Money that may have come back, said anywhere in the message.
_PAID_BACK = re.compile(
    r"\binsur\w+|\bemployer|\bmy\s+(?:company|work|boss|bank|card)\b|\ballowance|\bcover(?:s|ed|ing)?\b|\bcredit\w*|\bmoney\b|\bback\b|\bfree\b"
    r"|\bcomplimentary\b|\bvouchers?\b|\bclaimed\b|\bgave\b|\breimbursed\b|\brepaid\b|\brefunded\b|(?<!please )\brefunds?\b"
    r"|\bcancel\w*\b[^.!?]*\b(?:room|hotel|reservation|booking\s+there)\b|\b(?:room|hotel|reservation|booking\s+there)\b[^.!?]*\bcancel\w*"
    r"|\b(?:airline|airport|hotel|you|they|staff|crew)\s+(?:have\s+|has\s+|had\s+)?(?:already\s+)?paid\b", re.IGNORECASE)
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


def _unknown_word(text: str, known: frozenset[str], names: frozenset[str]) -> str | None:
    for word in re.findall(r"[^\W\d_]+(?:['’][^\W\d_]+)?", _KNOWN.sub(" ", _HARMLESS.sub(" ", text))):
        if word.lower().replace("’", "'") not in known and word.lower() not in names:
            return word
    return None


@lru_cache(maxsize=4096)
def read(message: str, names: frozenset[str] = frozenset()) -> Reading:
    """`names` are words from the booking itself, such as the passenger's name and the two cities."""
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
        elif category != "other" and (_UNCLEAR_RE.search(words) or _unknown_word(message[slice(*_around(sentences, figure.start))], _PLAIN, names)):
            doubts.append(f"cannot tell whether {figure.text} was a simple cost")
        else:
            totals[category] += figure.cents
            quotes.append(Quote(category, words, figure.cents))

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

    if claims and (totals["meals"] or totals["hotel"]):
        if paid_back := _PAID_BACK.search(message):
            doubts.append(f"cannot tell whether someone else already paid (“{paid_back.group(0)}”)")
        else:
            named = {_around(sentences, figure.start) for figure in found}
            unknown = (_unknown_word(message[start:end], _PLAIN if (start, end) in named else _TALK, names) for start, end in sentences)
            if word := next(filter(None, unknown), None):
                doubts.append(f"cannot tell what “{word}” means for the costs")

    return Reading(Claim(claims and not asks, totals["meals"], totals["hotel"], nights),
                   tuple(quotes), "rules", tuple(doubts))
