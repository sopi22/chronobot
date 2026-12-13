"""Tests for chrono_engine/dates.py. Today is fixed so every answer is known."""
from __future__ import annotations

from datetime import date

import pytest

from chrono_engine.canonical import Status
from chrono_engine.dates import find_date, format_date

TODAY = date(2026, 12, 14)  # a Monday


def _date(text, today=TODAY):
    match = find_date(text, today)
    assert match is not None, text
    return match.parsed


class TestExactDates:
    @pytest.mark.parametrize(
        "text",
        ["2028.06.02", "2028-06-02", "2028/06/02", "2028-6-2", "June 2, 2028", "June 2 2028",
         "2 June 2028", "2nd June 2028", "2nd of June 2028", "Jun 2, 2028", "Fri 2 Jun 2028",
         "Friday, June 2, 2028"],
    )
    def test_reads_2_june_2028(self, text):
        parsed = _date(text)
        assert parsed.status == Status.NORMALIZED
        assert parsed.date == date(2028, 6, 2)

    @pytest.mark.parametrize("text", ["Sept 5", "sep 5", "September 5th", "5 Sept"])
    def test_month_short_forms(self, text):
        assert _date(text).candidates[0].date == date(2027, 9, 5)

    def test_month_day_still_ahead_this_year(self):
        assert _date("Dec 20").date == date(2026, 12, 20)

    def test_month_day_today_is_today(self):
        assert _date("December 14").date == TODAY

    def test_passed_month_day_offers_next_year(self):
        parsed = _date("June 2")
        assert parsed.status == Status.CLARIFY
        assert parsed.reason == "next year"
        assert [c.date for c in parsed.candidates] == [date(2027, 6, 2)]

    def test_feb_29_without_year_finds_next_leap_year(self):
        assert _date("Feb 29").candidates[0].date == date(2028, 2, 29)

    def test_cut_out_of_a_sentence(self):
        text = "remind me to study C# on June 2, 2028 at 9am"
        match = find_date(text, TODAY)
        assert text[match.start:match.end] == "June 2, 2028"


class TestDayMonthOrder:
    def test_both_12_or_under_asks(self):
        parsed = _date("2/6/2028")
        assert parsed.status == Status.CLARIFY
        assert parsed.reason == "day/month order"
        assert [c.date for c in parsed.candidates] == [date(2028, 6, 2), date(2028, 2, 6)]

    def test_no_year_uses_next_time_each_reading_comes(self):
        parsed = _date("02/06")
        assert [c.date for c in parsed.candidates] == [date(2027, 6, 2), date(2027, 2, 6)]

    @pytest.mark.parametrize("text", ["13/6/2028", "6/13/2028", "13.06.2028"])
    def test_one_number_over_12_has_one_reading(self, text):
        assert _date(text).date == date(2028, 6, 13)

    def test_same_numbers_do_not_ask(self):
        assert _date("6/6/2028").date == date(2028, 6, 6)

    def test_day_name_picks_the_reading(self):
        assert _date("Fri 2/6/2028").date == date(2028, 6, 2)


class TestRelativeDates:
    @pytest.mark.parametrize(
        "text, expected",
        [
            ("today", date(2026, 12, 14)),
            ("tomorrow", date(2026, 12, 15)),
            ("day after tomorrow", date(2026, 12, 16)),
            ("the day after tomorrow", date(2026, 12, 16)),
            ("in 3 days", date(2026, 12, 17)),
            ("in three days", date(2026, 12, 17)),
            ("4 days from now", date(2026, 12, 18)),
            ("3 weeks from today", date(2027, 1, 4)),
            ("in 2 weeks", date(2026, 12, 28)),
            ("in a week", date(2026, 12, 21)),
            ("in one week", date(2026, 12, 21)),
            ("in 6 months", date(2027, 6, 14)),
            ("in 2 years", date(2028, 12, 14)),
            ("in twelve months", date(2027, 12, 14)),
        ],
    )
    def test_relative(self, text, expected):
        parsed = _date(text)
        assert parsed.status == Status.NORMALIZED
        assert parsed.date == expected

    @pytest.mark.parametrize(
        "text, expected",
        [
            ("after 172 days", date(2027, 6, 4)),
            ("2 weeks and 3 days from now", date(2026, 12, 31)),
            ("in 1 year, 2 months and 5 days", date(2028, 2, 19)),
            ("1 year, 2 months, and 5 days later", date(2028, 2, 19)),
            ("after two months", date(2027, 2, 14)),
            ("a week later", date(2026, 12, 21)),
        ],
    )
    def test_amounts_joined_together(self, text, expected):
        match = find_date(text, TODAY)
        assert (match.start, match.end) == (0, len(text))
        assert match.parsed.date == expected

    def test_month_end_overflow_offers_last_day(self):
        parsed = _date("in 1 month", today=date(2027, 1, 31))
        assert parsed.reason == "month end"
        assert [c.date for c in parsed.candidates] == [date(2027, 2, 28)]

    def test_leap_day_plus_one_year(self):
        parsed = _date("in 1 year", today=date(2028, 2, 29))
        assert [c.date for c in parsed.candidates] == [date(2029, 2, 28)]

    def test_next_week_on_a_monday_is_one_answer(self):
        assert _date("next week").date == date(2026, 12, 21)

    def test_next_week_midweek_asks(self):
        parsed = _date("next week", today=date(2026, 12, 16))
        assert parsed.reason == "start or same day"
        assert [c.date for c in parsed.candidates] == [date(2026, 12, 21), date(2026, 12, 23)]

    def test_next_month_asks_unless_today_is_the_first(self):
        assert [c.date for c in _date("next month").candidates] == [date(2027, 1, 1), date(2027, 1, 14)]
        assert _date("next month", today=date(2027, 1, 1)).date == date(2027, 2, 1)


class TestDayNames:
    def test_plain_day_is_the_next_one(self):
        assert _date("Friday").date == date(2026, 12, 18)

    def test_plain_day_said_on_that_day_asks(self):
        parsed = _date("Monday")
        assert parsed.reason == "which day"
        assert [c.date for c in parsed.candidates] == [TODAY, date(2026, 12, 21)]

    def test_this_day_includes_today(self):
        assert _date("this Monday").date == TODAY
        assert _date("this Fri").date == date(2026, 12, 18)

    def test_next_day_asks(self):
        parsed = _date("next Tuesday")  # tomorrow, or a week later?
        assert [c.date for c in parsed.candidates] == [date(2026, 12, 15), date(2026, 12, 22)]

    def test_next_day_said_on_that_day_is_a_week_later(self):
        assert _date("next Monday").date == date(2026, 12, 21)

    def test_sat_and_sun_need_a_helper_word(self):
        assert find_date("watch the sun rise", TODAY) is None
        assert _date("on sat").date == date(2026, 12, 19)


class TestRefusals:
    @pytest.mark.parametrize("text", ["February 30", "June 31", "February 29, 2027", "2027-02-29"])
    def test_dates_that_do_not_exist(self, text):
        parsed = _date(text)
        assert parsed.status == Status.REJECT
        assert parsed.reason == "no such date"

    def test_leap_year_hint(self):
        assert "not a leap year" in _date("February 29, 2027").message

    @pytest.mark.parametrize("text", ["2026-12-13", "June 2, 2025", "1/2/2026"])
    def test_past_dates(self, text):
        assert _date(text).reason == "past"

    def test_past_year_that_could_be_a_time_gets_a_hint(self):
        assert "20:00" in _date("June 2 2000").message

    @pytest.mark.parametrize("text", ["2/6/28", "2028.13.45", "June 2:30", "June 2028", "31/31"])
    def test_unreadable_gives_the_hint(self, text):
        parsed = _date(text)
        assert parsed.reason == "unreadable date"
        assert parsed.message == "I didn't get the date. Try 2028.06.02."

    def test_two_dates(self):
        assert _date("June 2 and June 3").reason == "two dates"

    def test_yesterday(self):
        assert _date("yesterday").reason == "past"

    def test_too_far(self):
        assert _date("in 200 years").reason == "too far"
        assert _date("in 999999 days").reason == "too far"
        assert _date("3000-01-01").reason == "too far"

    def test_wrong_day_name(self):
        assert _date("Mon 2 Jun 2028").reason == "wrong day name"


class TestLeavesClockTimesAlone:
    @pytest.mark.parametrize(
        "text", ["13.54", "13:54", "1548H", "1548 LT", "13:00/1400", "call May 5pm", "5pm", "half past two"]
    )
    def test_no_date_found(self, text):
        assert find_date(text, TODAY) is None


def test_format_date():
    assert format_date(date(2028, 6, 2)) == "Fri 2 Jun 2028"
