"""Runs every line of tests/examples.txt through plan_reminder(), the same
function the Telegram webhook uses, without Telegram or Redis.

"Now" is fixed here: Monday 14 Dec 2026, 10:00, in the time zone of the
line (Asia/Manila unless an "@zone" line in the file changes it). An
"@now" line in the file changes the date and time of "now" for the lines
below it, for the few rules that need another day (like the 31st).
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from bot.bot import plan_reminder

EXAMPLES = Path(__file__).with_name("examples.txt")
DEFAULT_ZONE = "Asia/Manila"
DEFAULT_NOW = "2026-12-14 10:00"


def _load():
    zone, now = DEFAULT_ZONE, DEFAULT_NOW
    cases = []
    for number, line in enumerate(EXAMPLES.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip() or line.startswith("#"):
            continue
        if line.startswith("@zone "):
            zone = line[len("@zone "):].strip()
            continue
        if line.startswith("@now "):
            now = line[len("@now "):].strip()
            continue
        sentence, bar, expected = line.rpartition("|")
        assert bar, f"line {number} has no '|': {line!r}"
        cases.append(pytest.param(sentence.strip(), expected.strip(), zone, now, id=f"line {number}"))
    return cases


def _ready_lines(reply):
    return [line.strip()[2:] for line in reply.splitlines() if line.strip().startswith("• ")]


@pytest.mark.parametrize("sentence, expected, zone, now", _load())
def test_example(sentence, expected, zone, now):
    now_utc = datetime.strptime(now, "%Y-%m-%d %H:%M").replace(tzinfo=ZoneInfo(zone))
    plan = plan_reminder(sentence, zone, now_utc)
    kind, _, tag = expected.partition(":")
    if kind in ("ASK", "REFUSE"):
        assert plan.kind == kind.lower(), plan.reply
        assert tag.strip() in plan.reasons, plan.reply
    else:
        assert plan.kind == "set", plan.reply
        assert plan.fire_at_utc.astimezone(ZoneInfo(zone)).strftime("%Y-%m-%d %H:%M") == expected

    # Option A: every line the bot offers must work with no question.
    # (The old time-only question lists "AM: 01:54" choices, not lines to send.)
    for line in _ready_lines(plan.reply):
        if line.startswith(("AM: ", "PM: ")):
            continue
        again = plan_reminder(line, zone, now_utc)
        assert again.kind == "set", (line, again.reply)
