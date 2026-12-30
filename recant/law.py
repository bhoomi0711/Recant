"""The dated law table.

Every rule carries four dates, because mixing them up is the fault this project repairs. A rule can
be published, and even be "in force", long before the first flight it applies to. Only the date of
the flight decides which row governs.

All rows were checked against the Official Journal text of Regulation (EU) 2026/2202, the text of
Regulation (EC) No 261/2004, and section 11 of Ireland's Statute of Limitations 1957.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date

from recant.domain import Facts, FactValue

FOREVER = date(9999, 12, 31)

REG_261 = "https://eur-lex.europa.eu/legal-content/EN/TXT/?uri=CELEX%3A32004R0261"
REG_2202 = "https://eur-lex.europa.eu/legal-content/EN/TXT/?uri=CELEX%3A32026R2202"
IRISH_LIMIT = "https://www.irishstatutebook.ie/eli/1957/act/6/section/11/enacted/en/html"
STURGEON = "https://eur-lex.europa.eu/legal-content/EN/TXT/?uri=CELEX%3A62007CJ0402"
MCDONAGH = "https://fra.europa.eu/en/caselaw-reference/cjeu-c-1211-judgment"


@dataclass(frozen=True, slots=True)
class LawRow:
    rule: str  # the same key the knowledge base uses
    value: FactValue
    article: str
    source: str
    published: date
    in_force: date
    applies_from: date  # first flight date
    applies_to: date  # last flight date


# Regulation 261/2004 has applied since February 17, 2005. The new text takes over for flights from
# October 23, 2027, so the old rows end the day before.
_OLD = {
    "published": date(2004, 2, 17),
    "in_force": date(2005, 2, 17),
    "applies_from": date(2005, 2, 17),
    "applies_to": date(2027, 10, 22),
}
_NEW = {
    "published": date(2026, 10, 2),
    "in_force": date(2026, 10, 22),
    "applies_from": date(2027, 10, 23),
    "applies_to": FOREVER,
}

STANDARD_ROWS: tuple[LawRow, ...] = (
    LawRow("claim_deadline_months", 72, "Ireland’s Statute of Limitations 1957, section 11", IRISH_LIMIT,
           date(1957, 5, 2), date(1959, 1, 1), date(2005, 2, 17), date(2027, 10, 22)),
    LawRow("claim_deadline_months", 9, "Regulation 261/2004 as amended by 2026/2202, Article 7(9)", REG_2202, **_NEW),
    LawRow("storm_hotel_nights", None, "Regulation 261/2004, Article 9(1)(b), and McDonagh, C-12/11", MCDONAGH, **_OLD),
    LawRow("storm_hotel_nights", 3, "Regulation 261/2004 as amended by 2026/2202, Article 9(6)", REG_2202, **_NEW),
    LawRow("min_delay_minutes", 180, "Regulation 261/2004, Article 7, and Sturgeon, C-402/07", STURGEON, **_OLD),
    LawRow("min_delay_minutes", 180, "Regulation 261/2004 as amended by 2026/2202, Article 6(4)", REG_2202, **_NEW),
    LawRow("long_delay_cents", 30_000, "Regulation 261/2004, Article 7(2)(c)", REG_261, **_OLD),
    LawRow("long_delay_cents", 30_000, "Regulation 261/2004 as amended by 2026/2202, Article 7(2)", REG_2202, **_NEW),
)


class LawTable:
    def __init__(self, rows: Iterable[LawRow] = STANDARD_ROWS) -> None:
        self._rows: dict[str, list[LawRow]] = {}
        for row in rows:
            self._rows.setdefault(row.rule, []).append(row)

    def row(self, rule: str, flight_date: date) -> LawRow:
        """The one row that governs this flight. A gap in the table is a bug, so fail loudly."""
        for row in self._rows.get(rule, ()):
            if row.applies_from <= flight_date <= row.applies_to:
                return row
        raise LookupError(f"no law for {rule!r} on a flight dated {flight_date}")

    def value(self, rule: str, flight_date: date) -> FactValue:
        return self.row(rule, flight_date).value

    def facts(self, flight_date: date) -> Facts:
        """Every rule as the law has it for one flight."""
        return Facts(**{rule: self.value(rule, flight_date) for rule in Facts.__slots__})  # type: ignore[arg-type]

    def next_row(self, rule: str, flight_date: date) -> LawRow | None:
        """The row that takes over later. This is where a rule loaded too early comes from."""
        later = [row for row in self._rows.get(rule, ()) if row.applies_from > flight_date]
        return min(later, key=lambda row: row.applies_from) if later else None
