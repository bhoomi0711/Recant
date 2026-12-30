"""Calendar arithmetic, and the one place that knows what "today" is in the demo."""

from __future__ import annotations

import calendar
from datetime import date, datetime

# The demo is frozen at this moment so that "flew 11 months ago" stays true for every visitor.
DEMO_NOW = datetime(2026, 12, 20, 18, 0)
DEMO_TODAY = DEMO_NOW.date()


def add_months(start: date, months: int) -> date:
    """Move by calendar months. January 31 plus one month is the last day of February."""
    index = start.year * 12 + (start.month - 1) + months
    year, month = divmod(index, 12)
    month += 1
    return date(year, month, min(start.day, calendar.monthrange(year, month)[1]))
