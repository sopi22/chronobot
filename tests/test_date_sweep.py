"""Every way of writing a date, built in code and run through
plan_reminder(), the function the webhook uses.

tests/examples.txt keeps a readable selection; this file tries all the
combinations: day forms x month forms x year forms x orders x separators
x where the date and time sit in the message.

"Now" is Sunday 13 December 2026, 10:00, Asia/Manila.
"""
from __future__ import annotations

from datetime import datetime
from itertools import product
from zoneinfo import ZoneInfo

import pytest

from bot.bot import plan_reminder
from chrono_engine.dates import _TYPOS

TZ = "Asia/Manila"
NOW = datetime(2026, 12, 13, 10, 0, tzinfo=ZoneInfo(TZ))

# (day number, digit forms, word forms, month name, year, date still ahead this year?)
TARGETS = [
    (14, ["14", "14th", "14 th"], ["fourteenth"], "December", 2026, True),
    (21, ["21", "21st", "21 st"], ["twenty-first", "twenty first", "twentyfirst"], "March", 2027, False),
]
MONTH_NUMBERS = {"December": 12, "March": 3}
# Message shapes: the date at the start, in the middle and at the end,
# the time before or after it. Each gives (message, description).
SHAPES = [
    ("{date} at 0900 exam", "exam"),
    ("exam {date} 9am room B", "exam room B"),
    ("exam at 0900 on {date}", "exam"),
    ("0900 exam {date}", "exam"),
    ("on {date}, exam at 9:00 am", "exam"),
]


def _month_forms(name):
    short = name[:3]
    forms = []
    for word in (name, short, short + "."):
        forms += [word, word.lower(), word.upper()]
    return list(dict.fromkeys(forms))


def _dates(target):
    """All written forms of one target date, each with whether it has a year."""
    day, digit_days, word_days, month, year, _ = target
    yy = f"{year % 100:02d}"
    out = []
    for mon in _month_forms(month):
        dotted = mon.endswith(".")
        for d in digit_days + word_days:
            words = d in word_days
            day_forms = [d, f"the {d}"] if (words or not d.isdigit()) else [d]
            for dd in day_forms:
                # day month (year)
                seps = [" "] if (words or dotted or " " in dd) else [" ", "-", "/", ".", ""]
                for sep in seps:
                    out.append((f"{dd}{sep}{mon}", False))
                    years = [f"{sep}{year}", f"{sep}{yy}"] if sep.strip() or sep == "" else []
                    if sep == " ":
                        years = [f" {year}", f", {year}", f" '{yy}", f" {yy}"]
                    out += [(f"{dd}{sep}{mon}{y}", True) for y in years]
                out.append((f"{dd} of {mon}", False))
                out.append((f"{dd} of {mon} {year}", True))
                # month day (year)
                seps = [" "] if (words or dotted or " " in dd or dd.startswith("the")) else [" ", "-", "/", "."]
                for sep in seps:
                    out.append((f"{mon}{sep}{dd}", False))
                    years = [f"{sep}{year}", f"{sep}{yy}"]
                    if sep == " ":
                        years = [f" {year}", f", {year}", f", '{yy}", f" {yy}"]
                    out += [(f"{mon}{sep}{dd}{y}", True) for y in years]
            if not words and not dotted and " " not in d:
                for sep in (" ", "-", "/", "."):
                    out.append((f"{year}{sep}{mon}{sep}{d}", True))
    return list(dict.fromkeys(out))


def _cases():
    for target in TARGETS:
        day, _, _, month, year, ahead = target
        for (written, has_year), (shape, description) in product(_dates(target), SHAPES):
            text = shape.format(date=written)
            if has_year or ahead:
                expected = f"{year}-{MONTH_NUMBERS[month]:02d}-{day:02d} 09:00"
            else:
                expected = "ASK: next year"
            yield text, expected, description


ALL_CASES = list(_cases())


def _check(text, expected, description):
    plan = plan_reminder(text, TZ, NOW)
    if expected.startswith("ASK"):
        ok = plan.kind == "ask" and expected[5:] in plan.reasons
    else:
        ok = (
            plan.kind == "set"
            and plan.fire_at_utc.astimezone(ZoneInfo(TZ)).strftime("%Y-%m-%d %H:%M") == expected
            and plan.description == description
        )
    return None if ok else f"{text!r}: wanted {expected} / {description!r}, got {plan.kind} {plan.reasons} {plan.description!r}"


def test_sweep_is_big():
    assert len(ALL_CASES) > 5000


@pytest.mark.parametrize("part", range(10))
def test_every_written_date(part):
    failures = [f for case in ALL_CASES[part::10] if (f := _check(*case))]
    assert not failures, f"{len(failures)} failed, first ones:\n" + "\n".join(failures[:15])


@pytest.mark.parametrize("typo, month", sorted(_TYPOS.items()))
def test_every_misspelled_month_asks(typo, month):
    plan = plan_reminder(f"exam 14 {typo} 2027 at 0900", TZ, NOW)
    assert plan.kind == "ask" and plan.reasons == ("misspelled month",), plan.reply
    assert f"2027-{month:02d}-14 at 0900" in plan.reply


@pytest.mark.parametrize("word", ["Dez", "dez", "Juni", "Juli", "Mai"])
@pytest.mark.parametrize("shape", ["exam 14 {w} at 0900", "exam {w} 14 at 0900", "exam 14 {w} 2027 at 0900"])
def test_look_alike_months_ask(word, shape):
    plan = plan_reminder(shape.format(w=word), TZ, NOW)
    assert plan.kind == "ask" and plan.reasons == ("unclear date",), plan.reply
