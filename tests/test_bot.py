"""Tests for the bot's pure logic only (message splitting, reply formatting).
No live Telegram connection is needed or used here."""
from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from chrono_engine.canonical import Candidate, ParsedTime, Status, TzPolicy
from chrono_engine.parser import parse_time
from bot.bot import (
    _extract_today,
    _extract_tomorrow,
    _format_reply,
    _split_description_and_time,
    _strip_hours_suffix,
    plan_reminder,
)


class TestSplitDescriptionAndTime:
    def test_with_description(self):
        desc, time_part = _split_description_and_time("call mom at 154")
        assert desc == "call mom"
        assert time_part == "154"

    def test_without_description(self):
        desc, time_part = _split_description_and_time("1354")
        assert desc is None
        assert time_part == "1354"

    def test_case_insensitive_at(self):
        desc, time_part = _split_description_and_time("call mom AT 1pm")
        assert desc == "call mom"
        assert time_part == "1pm"

    def test_time_first_no_at(self):
        desc, time_part = _split_description_and_time("10:24am remind me to call Sophie")
        assert desc == "remind me to call Sophie"
        assert time_part == "10:24am"

    def test_time_first_bare_ambiguous(self):
        desc, time_part = _split_description_and_time("154 remind me to call mom")
        assert desc == "remind me to call mom"
        assert time_part == "154"

    def test_time_first_multiword_lexicon(self):
        desc, time_part = _split_description_and_time("half past two pm call mom")
        assert desc == "call mom"
        assert time_part == "half past two pm"

    def test_no_time_anywhere_falls_back_to_whole_text(self):
        desc, time_part = _split_description_and_time("how are you doing today")
        assert desc is None
        assert time_part == "how are you doing today"

    def test_at_still_wins_over_leading_time_heuristic(self):
        desc, time_part = _split_description_and_time("call mom at 5pm")
        assert desc == "call mom"
        assert time_part == "5pm"

    def test_on_works_same_as_at(self):
        desc, time_part = _split_description_and_time("remind me to check my notes on 10:15 pm")
        assert desc == "remind me to check my notes"
        assert time_part == "10:15 pm"

    def test_rightmost_separator_wins_when_both_present(self):
        # "on" earlier in the description shouldn't be mistaken for the
        # time-introducing separator -- only the last "at"/"on" is.
        desc, time_part = _split_description_and_time("put the report on my desk at 5pm")
        assert desc == "put the report on my desk"
        assert time_part == "5pm"


class TestExtractTomorrow:
    def test_strips_trailing_tomorrow(self):
        time_part, tomorrow = _extract_tomorrow("7am tomorrow")
        assert time_part == "7am"
        assert tomorrow is True

    def test_case_insensitive(self):
        time_part, tomorrow = _extract_tomorrow("7am TOMORROW")
        assert time_part == "7am"
        assert tomorrow is True

    def test_no_tomorrow_present(self):
        time_part, tomorrow = _extract_tomorrow("7am")
        assert time_part == "7am"
        assert tomorrow is False

    def test_tomorrow_mid_string_not_stripped(self):
        # Only a trailing "tomorrow" is a date modifier; elsewhere in the
        # text it's just part of the words being parsed (and chrono_engine
        # will REJECT it as a time on its own merits, not this function's
        # job to decide).
        time_part, tomorrow = _extract_tomorrow("tomorrow at 7am")
        assert time_part == "tomorrow at 7am"
        assert tomorrow is False


class TestExtractToday:
    def test_strips_trailing_today(self):
        assert _extract_today("3:48 pm today") == ("3:48 pm", True)

    def test_case_insensitive(self):
        assert _extract_today("3:48pm TODAY") == ("3:48pm", True)

    def test_no_today_present(self):
        assert _extract_today("3:48 pm") == ("3:48 pm", False)


class TestStripHoursSuffix:
    @pytest.mark.parametrize("raw", ["1548H", "1548h", "1548 H", "1548 hrs", "1548hr"])
    def test_suffix_dropped(self, raw):
        assert _strip_hours_suffix(raw) == "1548"

    def test_timezone_after_suffix_kept(self):
        assert _strip_hours_suffix("1548H LT") == "1548 LT"

    def test_plain_times_untouched(self):
        assert _strip_hours_suffix("3:48 pm") == "3:48 pm"
        assert _strip_hours_suffix("1548") == "1548"


class TestFormatReply:
    def test_normalized_reply(self):
        result = parse_time("1pm", default_tz="Asia/Manila")
        text = _format_reply(result, "call mom")
        assert "call mom" in text
        assert "13:00" in text
        assert "✅" in text

    def test_clarify_reply_lists_candidates(self):
        result = parse_time("154", default_tz="Asia/Manila")
        text = _format_reply(result, None)
        assert "❓" in text
        assert "01:54" in text
        assert "13:54" in text

    def test_reject_reply(self):
        result = parse_time("25:00", default_tz="Asia/Manila")
        text = _format_reply(result, None)
        assert "❌" in text

    def test_warn_reply_mentions_default_tz(self):
        result = parse_time("13:54", default_tz="Asia/Manila")
        text = _format_reply(result, None)
        assert "⚠️" in text
        assert "Asia/Manila" in text


TZ = "Asia/Manila"
NOW = datetime(2026, 12, 14, 10, 0, tzinfo=ZoneInfo(TZ))  # Monday 10:00


def _local(plan):
    return plan.fire_at_utc.astimezone(ZoneInfo(TZ)).strftime("%Y-%m-%d %H:%M")


class TestDateAndTimeTogether:
    @pytest.mark.parametrize(
        "text, description",
        [
            ("remind me to study C# on June 2, 2028 at 9am", "remind me to study C#"),
            ("9am June 2, 2028 study", "study"),
            ("study June 2 2028 9am", "study"),
            ("2028.06.02 0900 study", "study"),
            ("study 2028-06-02 at 9:00 am", "study"),
            ("2 June 2028, 0900H, study", "study"),
        ],
    )
    def test_any_order(self, text, description):
        plan = plan_reminder(text, TZ, NOW)
        assert plan.kind == "set"
        assert _local(plan) == "2028-06-02 09:00"
        assert plan.description == description

    def test_reply_shows_the_date(self):
        plan = plan_reminder("dentist 2028.06.02 13:00", TZ, NOW)
        assert plan.reply.startswith("⚠️ 'dentist' on Fri 2 Jun 2028 at 13:00.")

    def test_on_before_the_date_is_not_part_of_the_description(self):
        assert plan_reminder("pay rent on Friday at 5pm", TZ, NOW).description == "pay rent"

    def test_time_only_messages_unchanged(self):
        assert plan_reminder("call mom at 1pm", TZ, NOW).reply == "✅ 'call mom' at 13:00 (Asia/Manila)"
        assert plan_reminder("wake me up at 7am tomorrow", TZ, NOW).reply == "✅ 'wake me up' at 07:00 (Asia/Manila)"

    def test_tomorrow_first_now_works_too(self):
        plan = plan_reminder("tomorrow 7am call mom", TZ, NOW)
        assert (_local(plan), plan.description) == ("2026-12-15 07:00", "call mom")

    def test_new_york_daylight_saving_on_a_future_date(self):
        ny = "America/New_York"
        plan = plan_reminder("call 2027-07-04 at 1300", ny, NOW)
        assert plan.fire_at_utc.strftime("%Y-%m-%d %H:%M") == "2027-07-04 17:00"  # EDT, UTC-4
        plan = plan_reminder("call 2027-01-04 at 1300", ny, NOW)
        assert plan.fire_at_utc.strftime("%Y-%m-%d %H:%M") == "2027-01-04 18:00"  # EST, UTC-5


def _ready_lines(plan):
    return [line.strip()[2:] for line in plan.reply.splitlines() if line.strip().startswith("• ")]


class TestAskWithReadyLines:
    @pytest.mark.parametrize(
        "text, reason, lines",
        [
            ("call mom 2/6/2028 at 1pm", "day/month order",
             ["call mom 2028-06-02 at 1300", "call mom 2028-02-06 at 1300"]),
            ("gym next Tuesday 0700", "which day", ["gym 2026-12-15 at 0700", "gym 2026-12-22 at 0700"]),
            ("dentist 2028-06-02", "time", ["dentist 2028-06-02 at 0900"]),
            ("dentist June 2 at 1300", "next year", ["dentist 2027-06-02 at 1300"]),
            ("4 days from now after 1pm call mom", "exact time", ["call mom 2026-12-18 at 1300"]),
            ("call mom tonight", "exact time", ["call mom 2026-12-14 at 2000"]),
            ("call mom 2028-06-02 at 5", "am/pm", ["call mom 2028-06-02 at 0500", "call mom 2028-06-02 at 1700"]),
        ],
    )
    def test_asks_and_offers_lines(self, text, reason, lines):
        plan = plan_reminder(text, TZ, NOW)
        assert plan.kind == "ask"
        assert reason in plan.reasons
        assert _ready_lines(plan) == lines
        assert plan.fire_at_utc is None

    def test_month_end(self):
        jan31 = datetime(2027, 1, 31, 10, 0, tzinfo=ZoneInfo(TZ))
        plan = plan_reminder("pay rent in 1 month at 0900", TZ, jan31)
        assert plan.reasons == ("month end",)
        assert _ready_lines(plan) == ["pay rent 2027-02-28 at 0900"]

    def test_dst_gap_offers_the_time_that_exists(self):
        plan = plan_reminder("x 2027-03-14 at 0230", "America/New_York", NOW)
        assert plan.reasons == ("dst gap",)
        assert _ready_lines(plan) == ["x 2027-03-14 at 0330"]

    def test_dst_overlap_offers_both_in_utc(self):
        plan = plan_reminder("x 2027-11-07 at 0130", "America/New_York", NOW)
        assert plan.reasons == ("dst overlap",)
        assert _ready_lines(plan) == ["x 2027-11-07 at 0530 UTC", "x 2027-11-07 at 0630 UTC"]

    @pytest.mark.parametrize(
        "text, tz",
        [
            ("call mom 2/6/2028 at 1pm", TZ),
            ("call mom 02/06", TZ),
            ("gym next Friday", TZ),
            ("Monday standup at 5", TZ),
            ("call mom next week", TZ),
            ("call mom next month after 5", TZ),
            ("call mom in the evening", TZ),
            ("call mom after 9", TZ),
            ("x 2027-03-14 at 0230", "America/New_York"),
            ("x 2027-11-07 at 1:30", "America/New_York"),
        ],
    )
    def test_every_offered_line_sets_a_reminder_when_sent_back(self, text, tz):
        plan = plan_reminder(text, tz, NOW)
        assert plan.kind == "ask"
        lines = _ready_lines(plan)
        assert lines
        for line in lines:
            again = plan_reminder(line, tz, NOW)
            assert again.kind == "set", (line, again.reply)

    def test_no_line_when_the_offered_time_already_passed(self):
        plan = plan_reminder("call mom today", TZ, NOW)  # 09:00 is gone at 10:00
        assert plan.kind == "ask"
        assert _ready_lines(plan) == []
        assert "later time" in plan.reply


class TestRefuse:
    @pytest.mark.parametrize(
        "text, reason",
        [
            ("dentist February 30 at 9am", "no such date"),
            ("dentist June 31 at 9am", "no such date"),
            ("dentist February 29, 2027 at 9am", "no such date"),
            ("dentist 2025-06-02 at 0900", "past"),
            ("dentist 2026-12-14 at 0900", "past"),
            ("dentist 2/6/28 at 0900", "unreadable date"),
            ("dentist June 2 and June 3", "two dates"),
            ("dentist in 200 years", "too far"),
            ("dentist June 2 2028 at 25:00", "bad time"),
            ("call mom after 25", "bad time"),
            ("   ", "empty"),
            ("x" * 501, "too long"),
        ],
    )
    def test_refusals(self, text, reason):
        plan = plan_reminder(text, TZ, NOW)
        assert plan.kind == "refuse"
        assert plan.reasons == (reason,)
        assert plan.reply.startswith("❌ ")

    def test_unreadable_date_hint(self):
        assert plan_reminder("dentist 2/6/28", TZ, NOW).reply == "❌ I didn't get the date. Try 2028.06.02."

    def test_500_characters_is_still_fine(self):
        text = "x" * 484 + " call mom at 1pm"
        assert len(text) == 500
        assert plan_reminder(text, TZ, NOW).kind != "refuse"


class TestSafetyNet:
    @pytest.mark.parametrize(
        "text, part",
        [("call mom 172 days at 1300", "172 days"), ("call mom days in 3 weeks at 0900", "days")],
    )
    def test_unread_amount_asks_and_sets_nothing(self, text, part):
        plan = plan_reminder(text, TZ, NOW)
        assert (plan.kind, plan.reasons, plan.fire_at_utc) == ("ask", ("unclear date",), None)
        assert f"I didn't understand '{part}'" in plan.reply

    def test_the_two_phrases_from_review(self):
        plan = plan_reminder("call mom after 172 days at 1300", TZ, NOW)
        assert (_local(plan), plan.description) == ("2027-06-04 13:00", "call mom")
        plan = plan_reminder("dentist 2 weeks and 3 days from now at 1500", TZ, NOW)
        assert (_local(plan), plan.description) == ("2026-12-31 15:00", "dentist")
