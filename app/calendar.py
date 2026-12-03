"""Business-day arithmetic for response deadlines.

Deadlines count US federal business days: weekends and federal holidays
(with the Saturday -> Friday, Sunday -> Monday observance rule) are skipped.
"""

from __future__ import annotations

from datetime import date, timedelta
from functools import lru_cache


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    """n-th given weekday (Mon=0) of a month; n=-1 means the last one."""
    if n > 0:
        first = date(year, month, 1)
        offset = (weekday - first.weekday()) % 7
        return first + timedelta(days=offset + 7 * (n - 1))
    nxt = date(year + (month == 12), month % 12 + 1, 1)
    last = nxt - timedelta(days=1)
    return last - timedelta(days=(last.weekday() - weekday) % 7)


def _observed(d: date) -> date:
    if d.weekday() == 5:
        return d - timedelta(days=1)
    if d.weekday() == 6:
        return d + timedelta(days=1)
    return d


@lru_cache(maxsize=64)
def federal_holidays(year: int) -> frozenset[date]:
    """Observed US federal holidays that fall inside `year`."""
    fixed = [(1, 1), (6, 19), (7, 4), (11, 11), (12, 25)]
    days = {_observed(date(year, m, d)) for m, d in fixed}
    days |= {
        _nth_weekday(year, 1, 0, 3),  # Martin Luther King Jr. Day
        _nth_weekday(year, 2, 0, 3),  # Washington's Birthday
        _nth_weekday(year, 5, 0, -1),  # Memorial Day
        _nth_weekday(year, 9, 0, 1),  # Labor Day
        _nth_weekday(year, 10, 0, 2),  # Columbus Day
        _nth_weekday(year, 11, 3, 4),  # Thanksgiving
    }
    # New Year's Day of the next year on a Saturday is observed on Dec 31 of this year.
    days.add(_observed(date(year + 1, 1, 1)))
    return frozenset(d for d in days if d.year == year)


def is_business_day(d: date) -> bool:
    return d.weekday() < 5 and d not in federal_holidays(d.year)


def add_business_days(start: date, n: int) -> date:
    """The n-th business day after `start` (start itself never counts)."""
    if n < 1:
        raise ValueError("n must be >= 1")
    d = start
    while n:
        d += timedelta(days=1)
        if is_business_day(d):
            n -= 1
    return d


def business_days_between(today: date, due: date) -> int:
    """Business days left until `due` inclusive; negative once overdue.

    Returns 0 when `due` is today, -k when `due` was k business days ago.
    """
    if due == today:
        return 0
    step = 1 if due > today else -1
    count, d = 0, today
    while d != due:
        d += timedelta(days=step)
        if is_business_day(d):
            count += step
    if step < 0 and not is_business_day(today):
        # Overdue counting from a weekend: the first business day back is the due day itself.
        count = min(count, -1)
    return count
