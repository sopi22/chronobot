"""Tests for the bot's pure logic only (message splitting, reply formatting).
No live Telegram connection is needed or used here."""
from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from bot.bot import _strip_hours_suffix, plan_reminder


class TestStripHoursSuffix:
    @pytest.mark.parametrize("raw", ["1548H", "1548h", "1548 H", "1548 hrs", "1548hr"])
    def test_suffix_dropped(self, raw):
        assert _strip_hours_suffix(raw) == "1548"

    def test_timezone_after_suffix_kept(self):
        assert _strip_hours_suffix("1548H LT") == "1548 LT"

    def test_plain_times_untouched(self):
        assert _strip_hours_suffix("3:48 pm") == "3:48 pm"
        assert _strip_hours_suffix("1548") == "1548"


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

    def test_time_only_messages_show_the_date_too(self):
        assert plan_reminder("call mom at 1pm", TZ, NOW).reply == "✅ 'call mom' on Mon 14 Dec 2026 at 13:00 (Asia/Manila)"
        assert plan_reminder("call mom at 9am", TZ, NOW).reply == "✅ 'call mom' on Tue 15 Dec 2026 at 09:00 (Asia/Manila)"
        assert plan_reminder("13:54", TZ, NOW).reply == (
            "⚠️ Reminder on Mon 14 Dec 2026 at 13:54. No timezone given, so I used Asia/Manila. "
            "Add 'LT' or a timezone if that's wrong."
        )

    @pytest.mark.parametrize("text", ["call mom at 3:48 pm today", "call mom at 1548H today", "call mom 1548H today"])
    def test_passed_time_today_is_one_plain_refusal(self, text):
        night = datetime(2026, 12, 13, 23, 4, tzinfo=ZoneInfo(TZ))
        plan = plan_reminder(text, TZ, night)
        assert plan.reply == "❌ That time has already passed. Send a later date or time."
        assert plan.fire_at_utc is None

    def test_am_pm_question_gives_ready_lines_that_work(self):
        plan = plan_reminder("take meds at 154", TZ, NOW)
        assert plan.reply == (
            "❓ '154' could be 01:54 or 13:54. Send one of these:\n"
            "  • take meds 2026-12-15 at 0154\n"
            "  • take meds 2026-12-14 at 1354"
        )
        for line in _ready_lines(plan):
            assert plan_reminder(line, TZ, NOW).kind == "set"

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


class TestOnStaysInTheText:
    @pytest.mark.parametrize(
        "text, when, description",
        [
            ("turn the oven on at 5pm", "2026-12-14 17:00", "turn the oven on"),
            ("turn the oven on 5pm", "2026-12-14 17:00", "turn the oven on"),
            ("5pm turn the oven on", "2026-12-14 17:00", "turn the oven on"),
            ("log on at 9am", "2026-12-15 09:00", "log on"),
            ("turn the lights on tomorrow at 5pm", "2026-12-15 17:00", "turn the lights on"),
            ("switch it on today 1700", "2026-12-14 17:00", "switch it on"),
            ("turn the heater on in 3 days at 0900", "2026-12-17 09:00", "turn the heater on"),
        ],
    )
    def test_on_is_part_of_the_text(self, text, when, description):
        plan = plan_reminder(text, TZ, NOW)
        assert (_local(plan), plan.description) == (when, description)

    @pytest.mark.parametrize(
        "text, when",
        [
            ("dentist on Friday at 5pm", "2026-12-18 17:00"),
            ("dentist on 2028.06.02 at 1pm", "2028-06-02 13:00"),
            ("study on June 2, 2028 at 9am", "2028-06-02 09:00"),
            ("call mom at 5pm on Friday", "2026-12-18 17:00"),
        ],
    )
    def test_on_before_a_day_or_a_date_still_goes(self, text, when):
        plan = plan_reminder(text, TZ, NOW)
        assert _local(plan) == when
        assert not plan.description.endswith(" on")


class TestTwoTimes:
    def test_two_times_ask_and_set_nothing(self):
        plan = plan_reminder("call mom at 5pm and dad at 6pm", TZ, NOW)
        assert (plan.kind, plan.reasons, plan.fire_at_utc) == ("ask", ("two times",), None)
        assert "more than one time in that (17:00, 18:00)" in plan.reply
        assert plan.reply.splitlines()[1:] == [
            "  • call mom at 5pm and dad at 6pm 2026-12-14 at 1700",
            "  • call mom at 5pm and dad at 6pm 2026-12-14 at 1800",
        ]

    def test_an_offered_line_keeps_the_whole_text(self):
        plan = plan_reminder("call mom at 5pm and dad at 6pm 2026-12-14 at 1700", TZ, NOW)
        assert (plan.kind, _local(plan), plan.description) == (
            "set", "2026-12-14 17:00", "call mom at 5pm and dad at 6pm",
        )

    def test_open_am_pm_lists_both_hours(self):
        plan = plan_reminder("call mom at 5 and dad at 6pm", TZ, NOW)
        assert plan.reasons == ("two times",)
        assert "(05:00, 17:00, 18:00)" in plan.reply
        assert len(plan.reply.splitlines()) == 4

    def test_unclear_date_and_two_times_ask_together(self):
        plan = plan_reminder("dentist 2/6/2028 9am or 10am", TZ, NOW)
        assert plan.reasons == ("day/month order", "two times")
        assert len(plan.reply.splitlines()) == 5  # 2 dates x 2 times

    @pytest.mark.parametrize(
        "text, description",
        [
            ("call 911 at 5pm", "call 911"),
            ("pay 13.54 for lunch at 5pm", "pay 13.54 for lunch"),
            ("call mom at 5pm, yes at 5pm", "call mom at 5pm, yes"),
        ],
    )
    def test_an_amount_or_the_same_time_twice_is_not_a_second_time(self, text, description):
        plan = plan_reminder(text, TZ, NOW)
        assert (plan.kind, _local(plan), plan.description) == ("set", "2026-12-14 17:00", description)


class TestFromNow:
    def test_counted_from_the_current_minute(self):
        now = datetime(2026, 12, 14, 10, 0, 40, tzinfo=ZoneInfo(TZ))
        plan = plan_reminder("test reminder in 2 minutes", TZ, now)
        assert (plan.kind, plan.description) == ("set", "test reminder")
        assert plan.fire_at_utc == datetime(2026, 12, 14, 10, 2, tzinfo=ZoneInfo(TZ))
        assert plan.reply == "✅ 'test reminder' on Mon 14 Dec 2026 at 10:02 (Asia/Manila)"

    def test_hours_are_real_hours_across_a_clock_change(self):
        # New York, 1 Nov 2026: at 02:00 the clocks go back to 01:00.
        zone = ZoneInfo("America/New_York")
        now = datetime(2026, 11, 1, 0, 30, tzinfo=zone)
        plan = plan_reminder("call mom in 3 hours", "America/New_York", now)
        assert (plan.fire_at_utc - now).total_seconds() == 3 * 3600
        assert "at 02:30" in plan.reply

    def test_on_before_the_time_stays_in_the_text(self):
        plan = plan_reminder("turn the oven on in 10 minutes", TZ, NOW)
        assert (_local(plan), plan.description) == ("2026-12-14 10:10", "turn the oven on")
        plan = plan_reminder("remind me, in 5 minutes, to check the rice!", TZ, NOW)
        assert plan.description == "remind me to check the rice"

    def test_a_name_that_looks_like_a_minute_is_not_one(self):
        plan = plan_reminder("dinner in Amin house", TZ, NOW)
        assert plan.kind == "refuse" and "bad time" in plan.reasons

    def test_text_on_two_lines_gives_one_line_to_send_back(self):
        plan = plan_reminder("call mom at 5pm\nand dad at 6pm", TZ, NOW)
        assert plan.reply.splitlines()[1] == "  • call mom at 5pm and dad at 6pm 2026-12-14 at 1700"

    def test_a_very_long_number_is_refused_not_a_crash(self):
        plan = plan_reminder(f"call in {'9' * 300}.5 hours", TZ, NOW)
        assert (plan.kind, plan.reasons) == ("refuse", ("too far",))

    def test_part_of_a_decimal_is_not_read_alone(self):
        # "1,5 hours from now" must never become "5 hours from now".
        plan = plan_reminder("call in 1,5 hours from now", TZ, NOW)
        assert (plan.kind, plan.fire_at_utc) == ("refuse", None)

    def test_no_text_still_sets_a_reminder(self):
        plan = plan_reminder("in 2 minutes", TZ, NOW)
        assert (plan.kind, _local(plan), plan.description) == ("set", "2026-12-14 10:02", "in 2 minutes")

    def test_mixed_with_a_clock_time_asks_and_sets_nothing(self):
        plan = plan_reminder("call mom in 30 mins at 5pm", TZ, NOW)
        assert (plan.kind, plan.reasons, plan.fire_at_utc) == ("ask", ("two times",), None)
        assert "'in 30 mins'" in plan.reply

    @pytest.mark.parametrize(
        "text, reason", [("call in 0 minutes", "bad time"), ("call in 10081 minutes", "too far")]
    )
    def test_zero_and_more_than_seven_days_are_refused(self, text, reason):
        plan = plan_reminder(text, TZ, NOW)
        assert (plan.kind, plan.reasons) == ("refuse", (reason,))

    def test_seven_days_is_still_fine(self):
        assert _local(plan_reminder("call in 10080 minutes", TZ, NOW)) == "2026-12-21 10:00"


class TestPendingAndCancel:
    @staticmethod
    def _waiting(count):
        # one reminder every 30 minutes from Fri 19 Dec 2026, 21:00 Manila
        from datetime import timedelta
        first = datetime(2026, 12, 19, 21, 0, tzinfo=ZoneInfo(TZ))
        return [(first + timedelta(minutes=30 * n), f"task {n + 1}") for n in range(count)]

    def test_list_groups_reminders_at_the_same_time(self):
        from bot.bot import pending_reply

        when = datetime(2026, 12, 19, 21, 27, tzinfo=ZoneInfo(TZ))
        later = datetime(2027, 6, 3, 13, 0, tzinfo=ZoneInfo(TZ))
        reply = pending_reply([(when, "call dad"), (when, "finish project"), (later, "call mom")], TZ)
        assert reply.splitlines() == [
            "Your reminders (3), times in Asia/Manila:",
            "Sat 19 Dec 2026, 21:27",
            "  1. call dad",
            "  2. finish project",
            "Thu 3 Jun 2027, 13:00",
            "  3. call mom",
            "",
            "/cancel 1 removes number 1. /move 1 to 6pm changes its time.",
        ]

    def test_no_reminders(self):
        from bot.bot import NO_REMINDERS_TEXT, cancel_choice, pending_reply

        assert pending_reply([], TZ) == NO_REMINDERS_TEXT
        assert cancel_choice([], TZ, "1") == (None, NO_REMINDERS_TEXT)

    def test_ten_on_a_page_and_the_numbers_run_on(self):
        from bot.bot import pending_reply

        waiting = self._waiting(23)
        first = pending_reply(waiting, TZ)
        assert "  10. task 10" in first and "task 11" not in first
        assert first.splitlines()[-1] == (
            "Page 1 of 3. Send /pending 2 for the next page. /pending and a word finds one: /pending dentist."
        )
        last = pending_reply(waiting, TZ, "3")
        assert "  21. task 21" in last and "  23. task 23" in last and "task 20" not in last
        assert last.splitlines()[-2:] == [
            "/cancel 21 removes number 21. /move 21 to 6pm changes its time.",
            "Page 3 of 3. /pending and a word finds one: /pending dentist.",
        ]

    @pytest.mark.parametrize("argument", ["4", "0", "99999999999999999999"])
    def test_a_page_that_does_not_exist_gets_a_plain_answer(self, argument):
        from bot.bot import pending_reply

        reply = pending_reply(self._waiting(23), TZ, argument)
        assert reply.startswith("There is no page")

    def test_a_full_page_of_the_longest_texts_fits_in_one_telegram_message(self):
        from bot.bot import pending_reply

        waiting = [(when, "x" * 500) for when, _ in self._waiting(10)]
        reply = pending_reply(waiting, TZ)
        assert len(reply) < 4096
        assert "x" * 100 + "..." in reply and "x" * 101 not in reply

    @pytest.mark.parametrize("argument", ["", "  ", "two", "9.5", "-9", "#99", "zzz"])
    def test_cancel_with_nothing_or_words_that_fit_no_reminder_says_how(self, argument):
        from bot.bot import CANCEL_USAGE_TEXT, cancel_choice

        index, reply = cancel_choice(self._waiting(3), TZ, argument)
        assert index is None and reply.endswith(CANCEL_USAGE_TEXT)

    @pytest.mark.parametrize("argument", ["0", "4", "99999999999999999999"])
    def test_cancel_a_number_that_is_not_in_the_list(self, argument):
        from bot.bot import cancel_choice

        index, reply = cancel_choice(self._waiting(3), TZ, argument)
        assert index is None
        assert reply == f"There is no reminder {argument}. You have 3 reminders: send /pending to see the numbers."

    def test_cancel_counts_from_one(self):
        from bot.bot import cancel_choice

        assert cancel_choice(self._waiting(3), TZ, "1") == (0, "")
        assert cancel_choice(self._waiting(3), TZ, "3") == (2, "")

    def test_the_answer_names_what_was_cancelled_and_its_line_sets_it_again(self):
        from bot.bot import cancelled_reply

        when = datetime(2026, 12, 19, 21, 27, tzinfo=ZoneInfo(TZ))
        reply = cancelled_reply(when, "call mom at 5pm and dad", TZ)
        assert reply.splitlines()[0] == "Cancelled: 'call mom at 5pm and dad' on Sat 19 Dec 2026 at 21:27 (Asia/Manila)."
        line = reply.splitlines()[-1].strip()[2:]
        again = plan_reminder(line, TZ, NOW)
        assert (again.kind, _local(again), again.description) == ("set", "2026-12-19 21:27", "call mom at 5pm and dad")

    def test_commands_are_read_with_a_bot_name_and_in_capitals(self):
        from bot.bot import ONLINE_ONLY_TEXT, command_reply, split_command

        assert split_command("/Cancel@ChronoSopiBot  2") == ("/cancel", "2")
        assert split_command("/pending") == ("/pending", "")
        # the local bot keeps no reminders, and says so
        assert command_reply("/pending") == ONLINE_ONLY_TEXT
        assert command_reply("/cancel 2") == ONLINE_ONLY_TEXT


class TestTimezone:
    AT = datetime(2026, 12, 26, 6, 5, tzinfo=ZoneInfo("UTC"))

    @pytest.mark.parametrize(
        "argument, zone",
        [
            ("Oslo", "Europe/Oslo"), ("oslo", "Europe/Oslo"), ("Europe/Oslo", "Europe/Oslo"),
            ("asia/manila", "Asia/Manila"), ("new york", "America/New_York"), ("New_York", "America/New_York"),
            ("Ho Chi Minh", "Asia/Ho_Chi_Minh"), ("Mumbai", "Asia/Kolkata"), ("Cebu", "Asia/Manila"),
            ("Istanbul", "Europe/Istanbul"), ("Buenos Aires", "America/Argentina/Buenos_Aires"),
            ("utc", "UTC"), ("EST", "America/New_York"),
            ("+8", "Etc/GMT-8"), ("UTC+8", "Etc/GMT-8"), ("gmt +08", "Etc/GMT-8"), ("-3", "Etc/GMT+3"),
            ("+0", "UTC"), ("+14", "Etc/GMT-14"), ("-12", "Etc/GMT+12"),
        ],
    )
    def test_cities_zone_names_and_hours_from_utc(self, argument, zone):
        from bot.bot import find_zone

        assert find_zone(argument) == (zone, "")
        ZoneInfo(zone)  # a name the computer really knows

    @pytest.mark.parametrize(
        "argument, part_of_answer",
        [
            ("+5:30", "whole hours"), ("+15", "from -12 to +14"), ("-13", "from -12 to +14"),
            ("xyzzy", "I do not know the time zone 'xyzzy'"), ("MST", "I do not know"), ("8", "I do not know"),
            ("Asia/Manila; rm -rf", "I do not know"), ("../../etc/passwd", "I do not know"),
        ],
    )
    def test_what_it_cannot_read_is_refused_with_a_reason(self, argument, part_of_answer):
        from bot.bot import find_zone

        zone, why_not = find_zone(argument)
        assert zone is None and part_of_answer in why_not

    def test_a_misspelled_city_gets_lines_to_send_back(self):
        from bot.bot import find_zone, split_command

        zone, why_not = find_zone("osloo")
        assert zone is None
        line = why_not.splitlines()[-1].strip()[2:]
        assert line == "/timezone Europe/Oslo"
        assert find_zone(split_command(line)[1])[0] == "Europe/Oslo"

    def test_hours_from_utc_are_shown_the_right_way_round(self):
        from bot.bot import timezone_reply, zone_label

        # "Etc/GMT-8" is 8 hours AHEAD of UTC; nobody should have to know that.
        assert zone_label("Etc/GMT-8") == "UTC+8"
        assert zone_label("Etc/GMT+3") == "UTC-3"
        assert zone_label("Europe/Oslo") == "Europe/Oslo"
        zone, reply = timezone_reply("+8", "Asia/Manila", False, self.AT)
        assert zone == "Etc/GMT-8"
        assert reply.splitlines()[0] == "Your time zone is now UTC+8. It is 14:05 there now (Sat 26 Dec 2026)."
        assert "no daylight saving" in reply

    def test_no_argument_shows_the_zone_and_saves_nothing(self):
        from bot.bot import timezone_reply

        zone, reply = timezone_reply("", "Asia/Manila", False, self.AT)
        assert zone is None
        assert reply.startswith("You have not set a time zone, so I use Asia/Manila. It is 14:05 there now")
        zone, reply = timezone_reply("  ", "Europe/Oslo", True, self.AT)
        assert zone is None and reply.startswith("Your time zone is Europe/Oslo. It is 07:05 there now")

    def test_a_new_zone_says_old_reminders_keep_their_moment(self):
        from bot.bot import timezone_reply

        zone, reply = timezone_reply("Oslo", "Asia/Manila", False, self.AT)
        assert zone == "Europe/Oslo"
        assert reply.splitlines() == [
            "Your time zone is now Europe/Oslo. It is 07:05 there now (Sat 26 Dec 2026).",
            "Reminders you already set keep their moment. /pending shows them in the new time.",
        ]

    def test_a_very_long_argument_is_refused(self):
        from bot.bot import timezone_reply

        zone, reply = timezone_reply("x" * 400, "Asia/Manila", False, self.AT)
        assert zone is None and reply.startswith("That is too long")

    def test_a_reminder_is_read_in_the_chats_own_zone(self):
        # 10:00 in Manila is 03:00 in Oslo: "at 5pm" is today 17:00 Oslo time.
        plan = plan_reminder("call mom at 5pm", "Europe/Oslo", NOW)
        assert plan.reply == "✅ 'call mom' on Mon 14 Dec 2026 at 17:00 (Europe/Oslo)"
        assert plan.fire_at_utc == datetime(2026, 12, 14, 16, 0, tzinfo=ZoneInfo("UTC"))
        plan = plan_reminder("call mom at 1700 LT", "Etc/GMT-8", NOW)
        assert plan.reply == "✅ 'call mom' on Mon 14 Dec 2026 at 17:00 (UTC+8)"

    def test_the_local_bot_says_it_keeps_no_zone(self):
        from bot.bot import ONLINE_ONLY_TEXT, command_reply

        assert command_reply("/timezone Oslo") == ONLINE_ONLY_TEXT


class TestButtons:
    FOR = datetime(2026, 12, 14, 9, 0, tzinfo=ZoneInfo(TZ))          # the reminder was for Monday 09:00
    TAP = datetime(2026, 12, 14, 9, 3, 40, tzinfo=ZoneInfo(TZ))      # tapped at 09:03:40

    def test_a_button_carries_its_kind_and_the_reminders_time(self):
        from bot.bot import BUTTONS, button_data, read_button

        for kind, _ in BUTTONS:
            data = button_data(kind, self.FOR)
            assert len(data.encode()) <= 64  # Telegram's limit for a button
            assert read_button(data) == (kind, self.FOR)

    @pytest.mark.parametrize("data", ["", "done", "delete:1", "done:abc", "snooze:-5", "done:" + "9" * 30, "tomorrow:1:2"])
    def test_anything_else_is_not_a_button(self, data):
        from bot.bot import read_button

        assert read_button(data) == (None, None)

    def test_done_sets_nothing(self):
        from bot.bot import button_outcome

        assert button_outcome("done", "call mom", self.FOR, TZ, self.TAP) == (None, "✅ Done: call mom")

    def test_snooze_is_ten_minutes_from_the_tap(self):
        from bot.bot import button_outcome

        again, text = button_outcome("snooze", "call mom", self.FOR, TZ, self.TAP)
        assert again == datetime(2026, 12, 14, 9, 13, tzinfo=ZoneInfo(TZ))
        assert text == "😴 Snoozed: call mom\nI'll remind you again on Mon 14 Dec 2026 at 09:13 (Asia/Manila)."

    def test_tomorrow_keeps_the_clock_time_of_the_reminder(self):
        from bot.bot import button_outcome

        again, text = button_outcome("tomorrow", "call mom", self.FOR, TZ, self.TAP)
        assert again == datetime(2026, 12, 15, 9, 0, tzinfo=ZoneInfo(TZ))
        assert text.endswith("on Tue 15 Dec 2026 at 09:00 (Asia/Manila).")

    def test_tomorrow_tapped_days_later_is_the_day_after_the_tap(self):
        from bot.bot import button_outcome

        late_tap = datetime(2026, 12, 16, 23, 50, tzinfo=ZoneInfo(TZ))
        again, _ = button_outcome("tomorrow", "call mom", self.FOR, TZ, late_tap)
        assert again == datetime(2026, 12, 17, 9, 0, tzinfo=ZoneInfo(TZ))

    def test_tomorrow_uses_the_chats_zone_and_real_hours_across_a_clock_change(self):
        from bot.bot import button_outcome

        # New York: clocks go back on 1 Nov 2026. 09:00 the day before, 09:00 the day after.
        zone = ZoneInfo("America/New_York")
        was_for = datetime(2026, 10, 31, 9, 0, tzinfo=zone)
        again, text = button_outcome("tomorrow", "call mom", was_for, "America/New_York", was_for)
        assert again == datetime(2026, 11, 1, 9, 0, tzinfo=zone)
        assert (again - was_for).total_seconds() == 25 * 3600
        assert "Sun 1 Nov 2026 at 09:00 (America/New_York)" in text


class TestRepeating:
    def test_a_repeating_reminder_says_so_and_carries_its_rule(self):
        plan = plan_reminder("take medicine every day at 8pm", TZ, NOW)
        assert plan.reply == (
            "🔁 'take medicine' every day at 20:00 (Asia/Manila). First on Mon 14 Dec 2026.\n"
            "/pending shows it, /cancel stops it."
        )
        assert (plan.kind, _local(plan), plan.description) == ("set", "2026-12-14 20:00", "take medicine")
        assert plan.repeat == ("d", 20, 0, "Asia/Manila")

    @pytest.mark.parametrize(
        "text, rule",
        [
            ("gym every Monday at 0900", ("w0", 9, 0, TZ)),
            ("run every sun 0600", ("w6", 6, 0, TZ)),
            ("pay rent every 15th at 9am", ("m15", 9, 0, TZ)),
            ("bills on the 5th of every month at 10am", ("m5", 10, 0, TZ)),
            ("call home every Sunday at 7pm UTC", ("w6", 19, 0, "UTC")),
        ],
    )
    def test_the_rules(self, text, rule):
        assert plan_reminder(text, TZ, NOW).repeat == rule

    def test_daily_as_a_word_in_the_text_is_not_a_second_repeat(self):
        # Found in the live test: cutting "every day" out left "test daily at
        # 5:16am", where "daily" then counted as a repeat of its own.
        plan = plan_reminder("test daily every day at 5:16am", TZ, NOW)
        assert (plan.kind, plan.description, plan.repeat) == ("set", "test daily", ("d", 5, 16, TZ))
        plan = plan_reminder("read daily every monday at 11am", TZ, NOW)
        assert (plan.description, plan.repeat) == ("read daily", ("w0", 11, 0, TZ))

    def test_two_real_repeats_are_still_asked_about(self):
        for text in ["gym every monday and every thursday at 6pm", "daily at 8am every monday vitamins"]:
            plan = plan_reminder(text, TZ, NOW)
            assert (plan.kind, plan.reasons, plan.repeat) == ("ask", ("two times",), None)

    def test_a_reminder_that_does_not_repeat_carries_no_rule(self):
        assert plan_reminder("call every client at 5pm", TZ, NOW).repeat is None
        assert plan_reminder("daily standup at 9am", TZ, NOW).repeat is None

    def test_no_time_asks_and_its_line_sets_the_series(self):
        plan = plan_reminder("water plants every day", TZ, NOW)
        assert (plan.kind, plan.reasons, plan.fire_at_utc) == ("ask", ("time",), None)
        line = plan.reply.splitlines()[-1].strip()[2:]
        assert line == "water plants every day at 0900"
        again = plan_reminder(line, TZ, NOW)
        assert (again.kind, again.repeat, again.description) == ("set", ("d", 9, 0, TZ), "water plants")

    def test_open_am_pm_asks_with_both_series(self):
        plan = plan_reminder("gym every monday at 9", TZ, NOW)
        assert plan.reasons == ("am/pm",)
        assert plan.reply.splitlines()[1:] == ["  • gym every Monday at 0900", "  • gym every Monday at 2100"]

    @pytest.mark.parametrize("text", ["every 31st at 9am", "every 2 weeks at 9am", "every other day at 9am", "every weekday at 9am"])
    def test_a_repeat_it_does_not_do_is_refused_and_sets_nothing(self, text):
        plan = plan_reminder(text, TZ, NOW)
        assert (plan.kind, plan.reasons, plan.fire_at_utc, plan.repeat) == ("refuse", ("repeat",), None, None)

    def test_every_2_weeks_names_what_it_read(self):
        assert "'every 2 weeks'" in plan_reminder("gym every 2 weeks at 9am", TZ, NOW).reply

    def test_pending_marks_the_ones_that_repeat(self):
        from bot.bot import pending_reply

        when = datetime(2026, 12, 14, 20, 0, tzinfo=ZoneInfo(TZ))
        reply = pending_reply([(when, "take medicine", "d"), (when, "call mom", None), (when, "old style")], TZ)
        assert reply.splitlines()[2:5] == ["  1. take medicine (every day)", "  2. call mom", "  3. old style"]

    def test_cancelling_a_series_says_it_stops_and_its_line_sets_it_again(self):
        from bot.bot import cancelled_reply

        when = datetime(2026, 12, 14, 20, 0, tzinfo=ZoneInfo(TZ))
        reply = cancelled_reply(when, "take medicine", TZ, ("d", "20:00", TZ))
        assert reply.splitlines()[0] == "Cancelled: 'take medicine', every day at 20:00 (Asia/Manila). It will not come again."
        again = plan_reminder(reply.splitlines()[-1].strip()[2:], TZ, NOW)
        assert (again.repeat, again.description) == (("d", 20, 0, TZ), "take medicine")
        utc = cancelled_reply(when, "call home", TZ, ("w6", "19:00", "UTC"))
        assert plan_reminder(utc.splitlines()[-1].strip()[2:], TZ, NOW).repeat == ("w6", 19, 0, "UTC")


class TestSeveralReminders:
    @staticmethod
    def _plan(text):
        from bot.bot import plan_message

        plans, reply = plan_message(text, TZ, NOW)
        return [(p.description, _local(p)) for p in plans], reply

    def test_one_line_is_answered_exactly_as_before(self):
        from bot.bot import plan_message

        for text in ["call mom at 5pm", "call mom at 5", "buy milk", "call mom and dad at 5pm", "take medicine every day at 8pm"]:
            plans, reply = plan_message(text, TZ, NOW)
            alone = plan_reminder(text, TZ, NOW)
            assert reply == alone.reply
            assert plans == ([alone] if alone.kind == "set" else [])

    def test_each_line_with_its_own_time_is_its_own_reminder(self):
        set_, reply = self._plan("call mom at 5pm\ncall dad at 6pm")
        assert set_ == [("call mom", "2026-12-14 17:00"), ("call dad", "2026-12-14 18:00")]
        assert reply.splitlines() == [
            "2 reminders set:",
            "✅ 'call mom' on Mon 14 Dec 2026 at 17:00 (Asia/Manila)",
            "✅ 'call dad' on Mon 14 Dec 2026 at 18:00 (Asia/Manila)",
        ]

    def test_a_semicolon_works_like_a_new_line_and_a_line_without_a_time_shares_it(self):
        set_, reply = self._plan("after 5 days at 9:27pm, call dad; finish project at school")
        assert set_ == [("call dad", "2026-12-19 21:27"), ("finish project at school", "2026-12-19 21:27")]
        assert reply.splitlines()[2] == "✅ 'finish project at school' at the same time"

    def test_a_line_that_is_only_a_time_is_a_heading_not_a_reminder(self):
        set_, reply = self._plan("tomorrow 9am\nbuy milk\ncall the bank")
        assert set_ == [("buy milk", "2026-12-15 09:00"), ("call the bank", "2026-12-15 09:00")]
        assert reply.splitlines() == [
            "2 reminders set:",
            "✅ 'buy milk' on Tue 15 Dec 2026 at 09:00 (Asia/Manila)",
            "✅ 'call the bank' at the same time",
        ]
        set_, reply = self._plan("buy milk\ntomorrow 9am")
        assert set_ == [("buy milk", "2026-12-15 09:00")]
        assert reply == "✅ 'buy milk' on Tue 15 Dec 2026 at 09:00 (Asia/Manila)"

    def test_times_alone_on_every_line_are_reminders_as_before(self):
        set_, _ = self._plan("5pm\n6pm")
        assert set_ == [("5pm", "2026-12-14 17:00"), ("6pm", "2026-12-14 18:00")]

    def test_and_never_splits(self):
        set_, _ = self._plan("call mom and dad at 5pm")
        assert set_ == [("call mom and dad", "2026-12-14 17:00")]

    def test_one_unclear_line_and_nothing_is_set(self):
        set_, reply = self._plan("call mom at 5pm\ncall dad at 5")
        assert set_ == []
        assert reply.splitlines()[:3] == [
            "I set nothing, because not every line is clear:",
            "Line 2 ('call dad at 5'):",
            "❓ '5' could be 05:00 or 17:00. Send one of these:",
        ]
        assert reply.splitlines()[-1] == "Fix it and send the message again, or send the lines one by one."

    def test_a_line_with_no_time_between_lines_with_different_times_is_asked_about(self):
        set_, reply = self._plan("call mom at 5pm\ncall dad at 6pm\nbuy milk")
        assert set_ == []
        assert "Line 3 ('buy milk'):" in reply and "the other lines have different times" in reply

    def test_no_line_has_a_time(self):
        set_, reply = self._plan("buy milk; call the bank")
        assert set_ == [] and reply.count("I didn't find a time") == 2

    def test_a_time_written_wrongly_does_not_take_another_lines_time(self):
        set_, reply = self._plan("call mom at 1354pm; call dad at 5pm")
        assert set_ == [] and "hour 13 is not valid" in reply

    def test_a_series_is_shared_too(self):
        from bot.bot import plan_message

        plans, reply = plan_message("every day at 8pm\ntake medicine\ndrink water", TZ, NOW)
        assert [(p.description, p.repeat) for p in plans] == [
            ("take medicine", ("d", 20, 0, TZ)), ("drink water", ("d", 20, 0, TZ)),
        ]
        assert reply.splitlines()[-1] == "/pending shows them, /cancel stops one."

    def test_more_than_ten_lines_are_refused(self):
        set_, reply = self._plan(";".join(f"task {n} at 5pm" for n in range(11)))
        assert set_ == [] and reply.startswith("❌ That is 11 reminders in one message.")
        set_, _ = self._plan(";".join(f"task {n} at 5pm" for n in range(10)))
        assert len(set_) == 10

    def test_empty_lines_and_a_semicolon_at_the_end_do_not_count(self):
        set_, reply = self._plan("call mom at 5pm;\n\n  \n")
        assert set_ == [("call mom", "2026-12-14 17:00")]
        assert reply == "✅ 'call mom' on Mon 14 Dec 2026 at 17:00 (Asia/Manila)"

    def test_a_line_the_bot_offered_is_one_reminder_even_with_a_semicolon_in_it(self):
        set_, _ = self._plan("note: buy milk; eggs 2026-12-14 at 1700")
        assert set_ == [("note: buy milk; eggs", "2026-12-14 17:00")]

    def test_the_two_times_question_tells_about_lines(self):
        _, reply = self._plan("call mom at 5pm and dad at 6pm")
        assert "For more reminders, put each on its own line." in reply

    def test_the_note_for_a_time_that_is_already_taken(self):
        from bot.bot import also_at_that_time

        assert also_at_that_time([]) == ""
        assert also_at_that_time(["call dad"]) == "You already have 'call dad' at that time."
        assert also_at_that_time(["a", "b", "c", "d", "e"]) == "You already have 5 reminders at that time: 'a', 'b', 'c' and 2 more."


class TestFindAndMove:
    @staticmethod
    def _list():
        zone = ZoneInfo(TZ)
        return [
            (datetime(2026, 12, 15, 9, 0, tzinfo=zone), "call the dentist"),
            (datetime(2026, 12, 15, 9, 0, tzinfo=zone), "call mom"),
            (datetime(2026, 12, 18, 20, 0, tzinfo=zone), "take medicine", "d"),
            (datetime(2027, 10, 20, 13, 0, tzinfo=zone), "dentist check-up"),
        ]

    @pytest.mark.parametrize(
        "query, numbers",
        [
            ("dentist", [1, 4]), ("DENT", [1, 4]), ("call", [1, 2]), ("call mom", [2]), ("mom call", [2]),
            ("october", [4]), ("oct", [4]), ("2027", [4]), ("wed", [4]), ("13:00", [4]), ("20:", [3]), ("18", [3]),
            ("dec 15", [1, 2]), ("2026-12-15", [1, 2]), ("tuesday dentist", [1]),
            ("all", []), ("om", []), ("zzz", []), ("?!", []),
        ],
    )
    def test_words_match_the_start_of_a_word_of_the_text_or_the_date(self, query, numbers):
        from bot.bot import find_reminders

        assert [row[0] for row in find_reminders(self._list(), TZ, query)] == numbers

    def test_pending_with_a_word_shows_only_those_with_their_real_numbers(self):
        from bot.bot import pending_reply

        assert pending_reply(self._list(), TZ, "dentist").splitlines() == [
            "Your reminders with 'dentist' (2 of 4), times in Asia/Manila:",
            "Tue 15 Dec 2026, 09:00",
            "  1. call the dentist",
            "Wed 20 Oct 2027, 13:00",
            "  4. dentist check-up",
            "",
            "/cancel 1 removes number 1. /move 1 to 6pm changes its time.",
        ]
        assert pending_reply(self._list(), TZ, "zzz") == "No reminder has 'zzz'. Send /pending to see all 4."

    def test_cancel_by_word_needs_exactly_one_match(self):
        from bot.bot import cancel_choice

        assert cancel_choice(self._list(), TZ, "mom") == (1, "")
        assert cancel_choice(self._list(), TZ, "october") == (3, "")
        index, reply = cancel_choice(self._list(), TZ, "dentist")
        assert index is None
        assert reply.splitlines()[0] == "2 reminders have 'dentist'. Send /cancel with the number of one:"
        assert "  1. call the dentist" in reply and "  4. dentist check-up" in reply

    def test_cancel_all_removes_nothing(self):
        from bot.bot import cancel_choice

        index, reply = cancel_choice(self._list(), TZ, "all")
        assert index is None and reply.startswith("I cancel one reminder at a time")

    def _move(self, number, new_time, now=NOW):
        from bot.bot import plan_move

        row = self._list()[number - 1]
        repeat = ("d", "20:00", TZ) if len(row) == 3 else None
        return plan_move(number, row[0], row[1], repeat, new_time, TZ, now)

    @pytest.mark.parametrize(
        "new_time, when",
        [
            ("6pm", "2027-10-20 18:00"),                 # only a time: the date stays
            ("1830", "2027-10-20 18:30"),
            ("Friday", "2026-12-18 13:00"),              # only a date: the clock time stays
            ("tomorrow", "2026-12-15 13:00"),
            ("2027.11.05", "2027-11-05 13:00"),
            ("tomorrow 9am", "2026-12-15 09:00"),        # both
            ("Friday at 3pm", "2026-12-18 15:00"),
            ("in 2 hours", "2026-12-14 12:00"),
        ],
    )
    def test_move_keeps_what_was_not_given(self, new_time, when):
        plan = self._move(4, new_time)
        assert (plan.kind, _local(plan), plan.description, plan.repeat) == ("set", when, "dentist check-up", None)

    def test_the_answer_says_where_it_went_and_where_it_was(self):
        assert self._move(4, "6pm").reply.splitlines() == [
            "Moved: 'dentist check-up' to Wed 20 Oct 2027 at 18:00 (Asia/Manila).",
            "Before: Wed 20 Oct 2027 at 13:00.",
        ]

    def test_to_is_optional(self):
        from bot.bot import move_request

        assert move_request("4 to 6pm") == ("4", "6pm")
        assert move_request("4 6pm") == ("4", "6pm")
        assert move_request("4") == ("4", "")
        assert move_request("") == ("", "")
        assert move_request("to 6pm") == ("to", "6pm")

    def test_an_unclear_time_asks_with_move_lines_and_moves_nothing(self):
        plan = self._move(4, "6")
        assert (plan.kind, plan.fire_at_utc) == ("ask", None)
        assert plan.reply.splitlines() == [
            "❓ '6' could be 06:00 or 18:00. Send one of these:",
            "  • /move 4 2027-10-20 at 0600",
            "  • /move 4 2027-10-20 at 1800",
        ]
        from bot.bot import move_request

        number, new_time = move_request(plan.reply.splitlines()[2].strip()[2:].split(" ", 1)[1])
        again = self._move(int(number), new_time)
        assert (again.kind, _local(again)) == ("set", "2027-10-20 18:00")

    @pytest.mark.parametrize(
        "new_time, part",
        [
            ("", "Send /move"), ("yesterday", "❌"), ("1354pm", "hour 13"), ("soon", "❌"),
            ("6pm sharp please", "but not 'sharp please'"), ("13:00", "already at that time"),
            ("2020.01.01", "❌"),
        ],
    )
    def test_what_it_cannot_read_moves_nothing(self, new_time, part):
        plan = self._move(4, new_time)
        assert plan.kind == "refuse" and plan.fire_at_utc is None and part in plan.reply

    @pytest.mark.parametrize("new_time", ["9am", "to 0930", "today 9am"])
    def test_a_move_to_a_time_that_has_passed_today_moves_nothing(self, new_time):
        from bot.bot import move_request, plan_move

        # Monday 10:00 now; the reminder is for today 18:00. 09:00 today is gone.
        today_6pm = datetime(2026, 12, 14, 18, 0, tzinfo=ZoneInfo(TZ))
        plan = plan_move(1, today_6pm, "call mom", None, move_request(f"1 {new_time}")[1], TZ, NOW)
        assert (plan.kind, plan.fire_at_utc) == ("refuse", None)
        assert plan.reply == "❌ That time has already passed. Send a later date or time."

    def test_a_repeating_reminder_can_change_its_clock_time_only(self):
        plan = self._move(3, "9pm")
        assert (plan.kind, plan.repeat, _local(plan)) == ("set", ("d", 21, 0, TZ), "2026-12-14 21:00")
        assert plan.reply.splitlines() == [
            "Moved: 'take medicine' is now every day at 21:00 (Asia/Manila). Next on Mon 14 Dec 2026.",
            "Before: at 20:00.",
        ]
        for new_time in ["Friday", "tomorrow 9pm", "every monday at 9pm", "in 2 hours"]:
            plan = self._move(3, new_time)
            assert plan.kind == "refuse" and plan.repeat is None and "Number 3 repeats (every day)" in plan.reply
        assert "already at that time" in self._move(3, "8pm").reply

    def test_a_repeating_reminder_with_an_unclear_time_asks_with_move_lines(self):
        plan = self._move(3, "9")
        assert plan.reply.splitlines()[1:] == ["  • /move 3 at 0900", "  • /move 3 at 2100"]
        assert self._move(3, "at 2100").repeat == ("d", 21, 0, TZ)


class TestTodos:
    LIST = ["buy a notebook", "call the bank", "notebook for Dad"]

    def test_the_to_dos_of_a_message_one_for_each_line(self):
        from bot.bot import todo_texts

        assert todo_texts("/todo buy a notebook") == ["buy a notebook"]
        assert todo_texts("/todo buy a notebook\ncall the bank; buy pens\n\n") == ["buy a notebook", "call the bank", "buy pens"]
        assert todo_texts("/TODO@ChronoSopiBot   buy milk  ") == ["buy milk"]
        for nothing in ["/todo", "/todo   ", "/todo ;;", "/todo ...", ""]:
            assert todo_texts(nothing) == []

    def test_adding_one_names_its_number(self):
        from bot.bot import todo_added_reply

        new, reply = todo_added_reply(["buy a notebook"], 2)
        assert new == ["buy a notebook"]
        assert reply.splitlines() == [
            "📝 To-do 3: buy a notebook",
            "/todos shows your list, /done 3 ticks off number 3.",
        ]

    def test_adding_several_lists_them_with_their_numbers(self):
        from bot.bot import todo_added_reply

        new, reply = todo_added_reply(["a", "b"], 0)
        assert new == ["a", "b"]
        assert reply.splitlines()[:3] == ["📝 2 to-dos added:", "  1. a", "  2. b"]

    def test_nothing_to_add_too_many_at_once_or_a_full_list_adds_nothing(self):
        from bot.bot import MAX_TODOS, TODO_USAGE_TEXT, todo_added_reply

        assert todo_added_reply([], 0) == ([], TODO_USAGE_TEXT)
        new, reply = todo_added_reply(["x"] * 11, 0)
        assert new == [] and reply.startswith("That is 11 to-dos in one message.")
        new, reply = todo_added_reply(["x"], MAX_TODOS)
        assert new == [] and reply == "Your list has 100 to-dos and holds 100. Tick some off first: /todos."
        new, reply = todo_added_reply(["x", "y"], MAX_TODOS - 1)   # all or none
        assert new == []
        assert todo_added_reply(["x"], MAX_TODOS - 1)[0] == ["x"]

    def test_the_list(self):
        from bot.bot import NO_TODOS_TEXT, todos_reply

        assert todos_reply([]) == NO_TODOS_TEXT
        assert todos_reply(self.LIST).splitlines() == [
            "Your to-dos (3):",
            "  1. buy a notebook",
            "  2. call the bank",
            "  3. notebook for Dad",
            "",
            "/done 1 ticks off number 1.",
        ]

    def test_ten_on_a_page_and_a_page_fits_in_one_telegram_message(self):
        from bot.bot import todos_reply

        many = [f"task {n}" for n in range(1, 24)]
        assert todos_reply(many).splitlines()[-1] == "Page 1 of 3. Send /todos 2 for the next page."
        last = todos_reply(many, "3")
        assert "  21. task 21" in last and "task 20" not in last and last.splitlines()[-1] == "Page 3 of 3."
        assert todos_reply(many, "9").startswith("There is no page 9.")
        assert len(todos_reply(["x" * 500] * 10)) < 4096

    def test_finding_by_a_word(self):
        from bot.bot import todos_reply

        assert todos_reply(self.LIST, "notebook").splitlines() == [
            "Your to-dos with 'notebook' (2 of 3):",
            "  1. buy a notebook",
            "  3. notebook for Dad",
            "",
            "/done 1 ticks off number 1.",
        ]
        assert todos_reply(self.LIST, "all") == "No to-do has 'all'. Send /todos to see all 3."

    def test_done_by_number_or_by_a_word_that_fits_one(self):
        from bot.bot import DONE_USAGE_TEXT, NO_TODOS_TEXT, done_choice

        assert done_choice(self.LIST, "2") == (1, "")
        assert done_choice(self.LIST, "bank") == (1, "")
        assert done_choice(self.LIST, "dad notebook") == (2, "")
        assert done_choice(self.LIST, "") == (None, DONE_USAGE_TEXT)
        assert done_choice([], "1") == (None, NO_TODOS_TEXT)
        for argument in ["0", "4", "99999999999999999999"]:
            index, reply = done_choice(self.LIST, argument)
            assert index is None and reply.startswith(f"There is no to-do {argument}. You have 3 to-dos:")
        index, reply = done_choice(self.LIST, "notebook")
        assert index is None
        assert reply.splitlines() == [
            "2 to-dos have 'notebook'. Send /done with the number of one:",
            "  1. buy a notebook",
            "  3. notebook for Dad",
        ]
        index, reply = done_choice(self.LIST, "all")
        assert index is None and reply.startswith("I tick off one at a time")
        index, reply = done_choice(self.LIST, "zzz")
        assert index is None and reply.startswith("No to-do has 'zzz'.")

    def test_done_says_what_it_ticked_off_and_the_line_puts_it_back(self):
        from bot.bot import done_reply, todo_texts

        reply = done_reply("buy a notebook", 2)
        assert reply.splitlines() == ["✅ Done: buy a notebook", "2 to-dos left.", "To put it back, send this:", "  /todo buy a notebook"]
        assert todo_texts(reply.splitlines()[-1].strip()) == ["buy a notebook"]
        assert "1 to-do left." in done_reply("x", 1)
        assert "Your list is empty now." in done_reply("x", 0)

    def test_the_local_bot_says_to_dos_are_online_only(self):
        from bot.bot import ONLINE_ONLY_TEXT, command_reply

        for text in ["/todo buy milk", "/todos", "/done 1"]:
            assert command_reply(text) == ONLINE_ONLY_TEXT

    def test_a_message_with_no_time_is_marked_so_the_bot_can_offer_a_to_do(self):
        assert "no time" in plan_reminder("buy a notebook", TZ, NOW).reasons
        assert "no time" in plan_reminder("groceries", TZ, NOW).reasons
        assert "no time" not in plan_reminder("1354pm", TZ, NOW).reasons          # a time written wrongly
        assert "no time" not in plan_reminder("call mom at 5", TZ, NOW).reasons    # a question
        assert plan_reminder("buy a notebook", TZ, NOW).fire_at_utc is None        # and it is NOT set as anything


class TestEveryMessageGetsAnAnswer:
    """The local bot (long-polling) answers as the online one does."""

    def _handler_for(self, update_dict, monkeypatch):
        from telegram import Update

        from bot.bot import build_application

        monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123456:fake-token-not-real")
        application = build_application()
        update = Update.de_json(update_dict, application.bot)
        for handler in application.handlers[0]:
            if handler.check_update(update):
                return handler.callback.__name__
        return None

    @staticmethod
    def _msg(chat_type="private", **content):
        return {"message_id": 1, "date": 0, "chat": {"id": 9, "type": chat_type}, **content}

    def test_which_answer_each_kind_of_message_gets(self, monkeypatch):
        photo = {"photo": [{"file_id": "f", "file_unique_id": "u", "width": 1, "height": 1}]}
        command = {"text": "/help", "entities": [{"type": "bot_command", "offset": 0, "length": 5}]}
        cases = [
            ({"message": self._msg(text="call mom at 5pm")}, "handle_message"),
            ({"message": self._msg(**command)}, "command"),
            ({"message": self._msg(**photo)}, "text_only"),
            ({"message": self._msg("group", **photo)}, None),
            ({"edited_message": self._msg(text="call mom at 6pm", edit_date=1)}, "edited"),
            ({"edited_message": self._msg(**command, edit_date=1)}, "edited"),
            ({"edited_message": self._msg("group", text="6pm", edit_date=1)}, None),
        ]
        for n, (update, want) in enumerate(cases):
            assert self._handler_for({"update_id": n, **update}, monkeypatch) == want, update

    def test_every_command_is_named_in_menu_help_and_the_readme(self):
        from pathlib import Path

        from bot.bot import ABOUT_TEXT, HELP_TEXT, MENU_TEXT, UNKNOWN_COMMAND_TEXT, command_reply

        commands = ["/pending", "/cancel", "/move", "/todo", "/todos", "/done", "/timezone", "/about"]
        readme = Path(__file__).parent.parent.joinpath("README.md").read_text(encoding="utf-8")
        for command in commands + ["/help"]:
            assert command in MENU_TEXT, command
            assert f"`{command}" in readme, command
            assert command_reply(command) != UNKNOWN_COMMAND_TEXT, command   # and the bot really knows it
        for command in commands:
            assert command in HELP_TEXT, command
        assert "`/menu`" in readme and "/menu" in ABOUT_TEXT and "/help" in ABOUT_TEXT

    def test_command_answers(self):
        from bot.bot import ABOUT_TEXT, HELP_TEXT, MENU_TEXT, START_TEXT, UNKNOWN_COMMAND_TEXT, command_reply

        assert command_reply("/start") == START_TEXT
        assert command_reply("/menu") == MENU_TEXT
        assert command_reply("/MENU") == MENU_TEXT
        assert command_reply("/help") == HELP_TEXT
        assert command_reply("/help@ChronoSopiBot now") == HELP_TEXT
        assert command_reply("/about") == ABOUT_TEXT
        assert command_reply("/foo") == UNKNOWN_COMMAND_TEXT
        assert command_reply("/startfoo") == UNKNOWN_COMMAND_TEXT
        assert command_reply("/") == UNKNOWN_COMMAND_TEXT
        assert UNKNOWN_COMMAND_TEXT == "I do not know that command. Send /menu to see everything I can do."
        assert HELP_TEXT.splitlines()[0] == "/menu shows everything I can do."


class TestMenu:
    """The list behind "/", /menu, the welcome and the texts Telegram shows."""

    def test_the_list_is_the_ten_commands_in_the_order_of_the_menu(self):
        from bot.bot import COMMANDS

        assert [command for command, _ in COMMANDS] == [
            "menu", "pending", "move", "cancel", "todo", "todos", "done", "timezone", "help", "about",
        ]

    def test_the_list_and_the_two_descriptions_keep_telegrams_limits(self):
        import re

        from bot.bot import BOT_DESCRIPTION, BOT_SHORT_DESCRIPTION, COMMANDS

        def size(text):   # Telegram counts the way UTF-16 does: most emojis count as 2
            return len(text.encode("utf-16-le")) // 2

        assert 1 <= len(COMMANDS) <= 100
        assert len({command for command, _ in COMMANDS}) == len(COMMANDS)
        for command, text in COMMANDS:
            assert re.fullmatch(r"[a-z0-9_]{1,32}", command), command
            assert 1 <= size(text) <= 256, command
        assert 1 <= size(BOT_DESCRIPTION) <= 512
        assert 1 <= size(BOT_SHORT_DESCRIPTION) <= 120

    def test_every_command_in_the_list_is_answered_by_the_bot(self):
        from bot.bot import COMMANDS, UNKNOWN_COMMAND_TEXT, command_reply

        for command, _ in COMMANDS:
            assert command_reply(f"/{command}") != UNKNOWN_COMMAND_TEXT, command

    def test_every_command_the_bot_answers_is_in_the_list_and_in_the_menu(self):
        from bot.bot import COMMANDS, LIST_COMMANDS, MENU_TEXT, TODO_COMMANDS, UNKNOWN_COMMAND_TEXT, command_reply

        listed = {f"/{command}" for command, _ in COMMANDS}
        answered = set(LIST_COMMANDS) | set(TODO_COMMANDS) | {"/menu", "/help", "/about", "/start"}
        assert answered - {"/start"} == listed
        for command in listed - {"/menu"}:
            assert command in MENU_TEXT, command
        # and nothing else is known: a made-up command gets the "unknown" answer
        for command in ["/foo", "/remind", "/list", "/delete", "/settings"]:
            assert command_reply(command) == UNKNOWN_COMMAND_TEXT, command

    def test_every_example_line_in_the_menu_and_the_welcome_sets_a_reminder(self):
        from bot.bot import MENU_TEXT, START_TEXT

        examples = [line[2:] for text in (MENU_TEXT, START_TEXT) for line in text.splitlines() if line.startswith("• ")]
        assert len(examples) == 6
        for line in examples:
            plan = plan_reminder(line, TZ, NOW)
            assert plan.kind == "set", (line, plan.reply)

    def test_every_command_line_in_the_menu_and_the_welcome_is_a_real_command_with_its_example(self):
        from bot.bot import (
            CANCEL_USAGE_TEXT, DONE_USAGE_TEXT, MENU_TEXT, MOVE_USAGE_TEXT, START_TEXT, TODO_USAGE_TEXT,
            UNKNOWN_COMMAND_TEXT, command_reply, split_command,
        )

        lines = [line for text in (MENU_TEXT, START_TEXT) for line in text.splitlines() if line.startswith("/")]
        assert len(lines) >= 11
        for line in lines:
            command, _ = split_command(line)
            assert command_reply(command) != UNKNOWN_COMMAND_TEXT, line
        # the examples with something after the command are the ones the usage texts name
        assert "/todo buy a notebook" in MENU_TEXT and "/todo buy a notebook" in TODO_USAGE_TEXT
        assert "/move 2 to 6pm" in MENU_TEXT and "/move 2 to 6pm" in MOVE_USAGE_TEXT
        assert "/cancel 2" in MENU_TEXT and "/cancel 2" in CANCEL_USAGE_TEXT
        assert "/done 2" in MENU_TEXT and "/done 2" in DONE_USAGE_TEXT

    def test_in_the_welcome_a_command_is_on_a_line_of_its_own(self):
        from bot.bot import START_TEXT

        # On a phone "check your time zone: /timezone" broke after the "/".
        lines = START_TEXT.splitlines()
        assert lines[lines.index("First, check your time zone:") + 1] == "/timezone"
        assert lines[lines.index("See everything I can do:") + 1] == "/menu"
        for line in lines:
            assert "/" not in line or line.startswith("/"), line

    def test_the_sign_of_cancel_can_be_seen_on_a_dark_screen(self):
        from bot.bot import COMMANDS

        assert dict(COMMANDS)["cancel"] == "❌ Remove a reminder"

    def test_the_texts_fit_in_one_telegram_message_and_are_plain_text(self):
        from bot.bot import HELP_TEXT, MENU_TEXT, START_TEXT

        for text in (MENU_TEXT, START_TEXT, HELP_TEXT):
            assert len(text.encode("utf-16-le")) // 2 < 4096
            assert not text.endswith("\n") and "\n\n\n" not in text
        assert MENU_TEXT.splitlines()[0] == "🌸 chronobot menu"
        assert START_TEXT.splitlines()[0] == "🌸 Hi, I'm chronobot!"
        assert MENU_TEXT.splitlines()[-1] == START_TEXT.splitlines()[-1] == "If a time is unclear, I ask. I never guess ☕"


class TestACommandThatCameAlone:
    """Picked from the "/" list, or typed on Telegram Web with Enter, a
    command arrives with nothing after it. It asks, and the next message
    answers."""

    def test_the_last_line_of_a_question_says_which_command_it_is(self):
        from bot.bot import ASK_CANCEL, ASK_DONE, ASK_MOVE, ASK_TODO, asked_command

        assert asked_command(ASK_TODO) == "/todo"
        assert asked_command("Your reminders (2):\n  1. a\n\n" + ASK_CANCEL) == "/cancel"
        assert asked_command("list\n\n" + ASK_MOVE + "\n") == "/move"
        assert asked_command("list\n\n" + ASK_DONE) == "/done"
        for other in [None, "", "   ", "⏰ Reminder: call mom", "✅ 'call mom' on Mon", ASK_TODO + "\nsomething after it", "What should I add?"]:
            assert asked_command(other) is None, other

    def test_cancel_and_move_alone_show_the_list_with_the_question_under_it(self):
        from bot.bot import ASK_CANCEL, ASK_MOVE, NO_REMINDERS_TEXT, ask_about_reminders, asked_command

        when = datetime(2026, 12, 15, 9, 0, tzinfo=ZoneInfo(TZ))
        waiting = [(when, "call mom"), (when, "take medicine", "d")]
        text, asks = ask_about_reminders("/cancel", waiting, TZ)
        assert asks is True
        assert text.splitlines() == [
            "Your reminders (2), times in Asia/Manila:",
            "Tue 15 Dec 2026, 09:00",
            "  1. call mom",
            "  2. take medicine (every day)",
            "",
            ASK_CANCEL,
        ]
        text, asks = ask_about_reminders("/move", waiting, TZ)
        assert asks and text.splitlines()[-1] == ASK_MOVE and asked_command(text) == "/move"
        assert ask_about_reminders("/cancel", [], TZ) == (NO_REMINDERS_TEXT, False)   # nothing to ask about

    def test_done_alone_shows_the_to_dos_with_the_question_under_it(self):
        from bot.bot import ASK_DONE, NO_TODOS_TEXT, ask_about_todos

        text, asks = ask_about_todos(["buy a notebook", "call the bank"])
        assert asks and text.splitlines() == ["Your to-dos (2):", "  1. buy a notebook", "  2. call the bank", "", ASK_DONE]
        assert ask_about_todos([]) == (NO_TODOS_TEXT, False)

    def test_a_long_list_shows_ten_says_how_many_more_and_fits_in_one_message(self):
        from bot.bot import ask_about_reminders, ask_about_todos, asked_command

        when = datetime(2026, 12, 15, 9, 0, tzinfo=ZoneInfo(TZ))
        text, _ = ask_about_reminders("/cancel", [(when, "x" * 500)] * 23, TZ)
        assert "...and 13 more. /pending 2 shows them." in text and len(text) < 4096 and asked_command(text) == "/cancel"
        text, _ = ask_about_todos(["x" * 500] * 23)
        assert "...and 13 more. /todos 2 shows them." in text and len(text) < 4096 and asked_command(text) == "/done"

    def test_the_grey_hint_in_the_answer_box_is_an_answer_that_works(self):
        from bot.bot import ASK_HINTS, done_choice, move_request, todo_texts

        assert set(ASK_HINTS) == {"/todo", "/cancel", "/done", "/move"}
        assert todo_texts(f"/todo {ASK_HINTS['/todo']}") == ["buy a notebook"]
        assert done_choice(["a", "b"], ASK_HINTS["/done"]) == (1, "")
        assert move_request(ASK_HINTS["/move"]) == ("2", "6pm")
        for hint in ASK_HINTS.values():
            assert 1 <= len(hint) <= 64    # Telegram's limit for that hint
