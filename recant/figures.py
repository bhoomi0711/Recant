"""Finding every number in a message. Shared by the rules reader and the check on model answers."""

from __future__ import annotations

import re
from dataclasses import dataclass

_UNITS = {w: i for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen "
    "sixteen seventeen eighteen nineteen".split())}
_TENS = {w: (i + 2) * 10 for i, w in enumerate("twenty thirty forty fifty sixty seventy eighty ninety".split())}
_WORD = "|".join(sorted([*_UNITS, *_TENS, "hundred"], key=len, reverse=True))
WORD_NUMBER = rf"(?:a\s+hundred|(?:{_WORD})(?:[\s-]+(?:and\s+)?(?:{_WORD}))*)"
_DIGITS = r"\d+(?:[.,]\d+)*"

_MONEY = re.compile(
    rf"(?:€|\beur(?:os?)?)\s?(?P<a>{_DIGITS})"
    rf"|(?<![\w.,])(?P<b>{_DIGITS})\s?(?:€|eur(?:os?)?\b)"
    rf"|\b(?P<c>{WORD_NUMBER})\s+euros?\b", re.IGNORECASE)
_FOREIGN = re.compile(rf"[£$]\s?{_DIGITS}|(?<![\w.,]){_DIGITS}\s?(?:pounds?|dollars?|gbp|usd)\b", re.IGNORECASE)
NIGHTS = re.compile(rf"(?<!\w)(?P<n>\d+|{WORD_NUMBER}|a|another)\s+(?:extra\s+|more\s+)?nights?\b", re.IGNORECASE)
_BARE = re.compile(rf"(?<![\w.,/:-]){_DIGITS}(?![\w/:-])")

_MONTH = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*"
# Numbers that are plainly not money, judged by the words right beside them.
_HARMLESS_AFTER = re.compile(
    rf"\s*-?\s*(?:hours?|hrs?|h|minutes?|mins?|days?|weeks?|months?|years?|nights?|km|kilomet\w+|people|of\s+us|"
    rf"passengers?|adults?|children|kids|receipts?|am|pm|st|nd|rd|th|times?|{_MONTH})\b", re.IGNORECASE)
_HARMLESS_BEFORE = re.compile(
    rf"(?:flight|gate|seat|row|terminal|regulation|article|eu|ec|no\.?|number|{_MONTH}|in)\s*$", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class Figure:
    cents: int
    start: int
    end: int
    text: str


def word_value(text: str) -> int | None:
    """'five' is 5, 'twenty-seven' is 27, 'a hundred and ten' is 110."""
    total = current = 0
    for word in re.split(r"[\s-]+", text.lower().strip()):
        if word in _UNITS:
            current += _UNITS[word]
        elif word in _TENS:
            current += _TENS[word]
        elif word == "hundred":
            current = max(current, 1) * 100
        elif word not in ("and", "a"):
            return None
    total += current
    return total


def parse_cents(text: str) -> int | None:
    """Reads 1,250.50 and 1.250,50 and 35,5 alike, and refuses anything ambiguous."""
    if re.fullmatch(r"\d+", text):
        return int(text) * 100
    if re.fullmatch(r"\d{1,3}(?:([.,])\d{3})(?:\1\d{3})*", text):
        return int(re.sub(r"[.,]", "", text)) * 100
    match = re.fullmatch(r"(\d{1,3}(?:[.,]\d{3})*|\d+)[.,](\d{1,2})", text)
    if not match:
        return None
    return int(re.sub(r"[.,]", "", match[1])) * 100 + int(match[2].ljust(2, "0"))


def money(message: str) -> tuple[list[Figure], list[str]]:
    """Every euro figure, plus any we can see but cannot turn into a number."""
    found: list[Figure] = []
    unread: list[str] = []
    for match in _MONEY.finditer(message):
        digits = match["a"] or match["b"]
        cents = parse_cents(digits) if digits else None
        if match["c"]:
            value = word_value(match["c"])
            cents = value * 100 if value is not None else None
        if cents is None:
            unread.append(match.group(0).strip())
        else:
            found.append(Figure(cents, match.start(), match.end(), match.group(0).strip()))
    unread += [m.group(0).strip() for m in _FOREIGN.finditer(message)]
    return found, unread


def nights(message: str) -> list[tuple[int, str]]:
    found = []
    for match in NIGHTS.finditer(message):
        text = match["n"].lower()
        value = int(text) if text.isdigit() else 1 if text in ("a", "another") else word_value(text)
        if value:
            found.append((value, match.group(0)))
    return found


def stray_numbers(message: str, known: list[Figure]) -> list[str]:
    """Numbers that are neither euros nor plainly something else. The rules must own up to these."""
    spans = [(f.start, f.end) for f in known]
    stray = []
    for match in _BARE.finditer(message):
        if any(start <= match.start() < end for start, end in spans):
            continue
        if _HARMLESS_AFTER.match(message, match.end()):
            continue
        if re.search(r"[£$]\s?$", message[: match.start()]) or _HARMLESS_BEFORE.search(message[: match.start()]):
            continue
        stray.append(match.group(0))
    return stray
