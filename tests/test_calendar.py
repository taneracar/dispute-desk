from datetime import date

import pytest

from app.calendar import add_business_days, business_days_between, federal_holidays, is_business_day


def test_2026_federal_holidays_match_the_opm_calendar():
    assert sorted(federal_holidays(2026)) == [
        date(2026, 1, 1),
        date(2026, 1, 19),
        date(2026, 2, 16),
        date(2026, 5, 25),
        date(2026, 6, 19),
        date(2026, 7, 3),  # July 4 is a Saturday -> observed Friday
        date(2026, 9, 7),
        date(2026, 10, 12),
        date(2026, 11, 11),
        date(2026, 11, 26),
        date(2026, 12, 25),
    ]


def test_new_years_day_on_a_saturday_is_observed_in_the_previous_year():
    # 2028-01-01 is a Saturday.
    assert date(2027, 12, 31) in federal_holidays(2027)
    assert date(2028, 1, 1) not in federal_holidays(2028)
    assert not is_business_day(date(2027, 12, 31))


def test_sunday_holiday_moves_to_monday():
    # 2027-07-04 is a Sunday.
    assert date(2027, 7, 5) in federal_holidays(2027)


def test_window_skips_weekend_and_thanksgiving():
    # Opened Fri 2026-11-20: 23, 24, 25, (26 Thanksgiving), 27, 30, Dec 1, 2, 3, 4, 7 -> the 10th is Mon Dec 7.
    assert add_business_days(date(2026, 11, 20), 10) == date(2026, 12, 7)


def test_window_over_christmas_and_new_year():
    assert add_business_days(date(2026, 12, 23), 3) == date(2026, 12, 29)


def test_start_day_never_counts_even_on_weekends():
    assert add_business_days(date(2026, 12, 5), 1) == date(2026, 12, 7)  # Saturday -> Monday


def test_add_business_days_rejects_zero():
    with pytest.raises(ValueError):
        add_business_days(date(2026, 12, 3), 0)


@pytest.mark.parametrize(
    ("today", "due", "left"),
    [
        (date(2026, 12, 3), date(2026, 12, 3), 0),  # due today
        (date(2026, 12, 3), date(2026, 12, 7), 2),  # Fri + Mon
        (date(2026, 12, 4), date(2026, 12, 3), -1),  # one business day late
        (date(2026, 12, 7), date(2026, 12, 3), -2),  # Thu and Fri counted, weekend not
        (date(2026, 12, 5), date(2026, 12, 4), -1),  # Saturday after a Friday deadline is overdue
    ],
)
def test_business_days_between(today, due, left):
    assert business_days_between(today, due) == left
