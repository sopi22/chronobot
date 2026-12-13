"""Thin Telegram bot: message handling and reply formatting only.

No time-parsing logic lives here. The date is read by
chrono_engine.dates.find_date() and the clock time by
chrono_engine.parser.parse_time(); this file only finds where each one sits
in the message and decides what to say back based on the returned Status.
If you're looking for how "1354pm" gets rejected or "154" gets a clarify
question, that's in chrono_engine, not here.
"""
from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from telegram import Update
from telegram.ext import Application, CommandHandler, ContextTypes, MessageHandler, filters

from chrono_engine.canonical import ParsedTime, Status, TzPolicy
from chrono_engine.dates import UNIT_WORDS, find_date, format_date, looks_like_month, unread_date_part
from chrono_engine.dst import OccurrenceStatus, next_occurrence_utc, resolve_weekly_occurrence
from chrono_engine.parser import parse_time

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
logger = logging.getLogger(__name__)

ABOUT_TEXT = (
    "chronobot -- a Telegram bot that never guesses your time.\n\n"
    "Built by Jhoana Sophia Munar.\n"
    "License: MIT.\n"
    "Inspired by Etar (github.com/Etar-Group/Etar-Calendar) for UX ideas only -- "
    "no Etar code is used (Etar is GPL-3.0; this project is a fresh MIT codebase)."
)

START_TEXT = (
    "Tell me a time, e.g. '1pm', '13:54', 'half past two pm', 'quarter to five', 'noon'.\n\n"
    "Add a description before or after the time -- 'call mom at 154' or "
    "'154 call mom' both work.\n\n"
    "Add a date if you like: 'dentist June 2, 2028 at 9am', 'in 3 days 17:00 call mom', "
    "'next Monday 0800 gym'.\n\n"
    "If your time is ambiguous (like '5' or '154' with no am/pm), I'll ask -- "
    "I never guess. /about for details."
)


def _load_dotenv(path: str = ".env") -> None:
    """Tiny manual .env loader -- avoids adding python-dotenv as a dependency
    for something this small."""
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            os.environ.setdefault(key.strip(), value.strip())


def _split_description_and_time(text: str, *, default_tz: str = "UTC") -> tuple[str | None, str]:
    """Find the time expression in a message and treat the rest as description.

    Two supported orders, tried in this priority:
      1. Explicit: "description at/on TIME" -- split on whichever of the
         literal separators ' at ' / ' on ' appears last, if either does.
         Always wins; purely syntactic, no time parsing needed to find this
         split. ' on ' is accepted alongside ' at ' since both read
         naturally before a clock time ("remind me ... on 10pm"), and
         picking the rightmost match (not just whichever separator is
         checked first) keeps this order-independent.
      2. Forgiving: "TIME description..." with no separator anywhere --
         find the longest leading run of words that chrono_engine
         recognizes as a time expression (status != REJECT), and treat
         everything after it as the description. This only decides *where
         the time ends*; it never guesses what the time itself means --
         that's still fully chrono_engine's job, including CLARIFY when
         ambiguous.
      If neither applies, the whole message is treated as the time
      expression (unchanged from before -- surfaces chrono_engine's REJECT
      message as-is).
    """
    lowered = text.lower()
    idx = max(lowered.rfind(" at "), lowered.rfind(" on "))
    if idx != -1:
        description = text[:idx].strip()
        time_part = text[idx + len(" at "):].strip()
        return (description or None), time_part

    words = text.split()
    for n in range(len(words) - 1, 0, -1):
        candidate = " ".join(words[:n])
        if parse_time(candidate, default_tz=default_tz).status != Status.REJECT:
            description = " ".join(words[n:]).strip()
            return (description or None), candidate

    return None, text


_TRAILING_TOMORROW_RE = re.compile(r"\s+tomorrow$", re.IGNORECASE)


def _extract_tomorrow(time_part: str) -> tuple[str, bool]:
    """Strip a trailing "tomorrow" off a time expression, reporting whether
    it was present. Purely syntactic, same spirit as
    _split_description_and_time: chrono_engine still parses the remaining
    clock-time text entirely on its own and never sees the word "tomorrow"
    -- this only tells the reminder-scheduling caller which date was
    explicitly meant, instead of leaving "tomorrow" in the string where it
    would just make the whole expression unparseable."""
    match = _TRAILING_TOMORROW_RE.search(time_part)
    if match:
        return time_part[: match.start()].strip(), True
    return time_part, False


_TRAILING_TODAY_RE = re.compile(r"\s+today$", re.IGNORECASE)


def _extract_today(time_part: str) -> tuple[str, bool]:
    """Strip a trailing "today" off a time expression, reporting whether it
    was present. Same idea as _extract_tomorrow: chrono_engine never sees
    the word. The caller uses the flag to refuse (rather than silently roll
    over to tomorrow) a "today" time that has already passed."""
    match = _TRAILING_TODAY_RE.search(time_part)
    if match:
        return time_part[: match.start()].strip(), True
    return time_part, False


_HOURS_SUFFIX_RE = re.compile(r"^(\d{4})\s*(?:h|hr|hrs)\b", re.IGNORECASE)


def _strip_hours_suffix(time_part: str) -> str:
    """Accept maritime/military "1548H" / "1548 hrs" by dropping the suffix,
    leaving plain 4-digit 24-hour time ("1548") that chrono_engine already
    parses. Anything after the suffix (e.g. a timezone) is kept."""
    return _HOURS_SUFFIX_RE.sub(r"\1", time_part.strip(), count=1)


def _format_reply(result, description: str | None) -> str:
    label = f"'{description}'" if description else "That"
    if result.status == Status.NORMALIZED:
        tz_note = f" ({result.tz_name})" if result.tz_name else ""
        return f"✅ {label} at {result.hour:02d}:{result.minute:02d}{tz_note}"
    if result.status == Status.WARN:
        return (
            f"⚠️ {label} at {result.hour:02d}:{result.minute:02d} -- "
            f"no timezone given, defaulted to {result.tz_name}. "
            "Add 'LT' or a timezone if that's wrong."
        )
    if result.status == Status.CLARIFY:
        lines = [f"❓ {result.message}"]
        for c in result.candidates:
            lines.append(f"  • {c.label}: {c.hour:02d}:{c.minute:02d}")
        return "\n".join(lines)
    return f"❌ {result.message}"  # REJECT


# ---- one message in, one plan out ----

MAX_MESSAGE_LENGTH = 500

# Vague times: the bot asks for an exact time and offers one.
# "after 1pm" offers 13:00. The word periods offer these times:
_PERIOD_TIMES = {"morning": (9, 0), "afternoon": (13, 0), "evening": (18, 0), "tonight": (20, 0)}
_VAGUE_RE = re.compile(
    r"\b(?:after|before)\s+(?P<time>noon|midnight|\d{1,4}(?:[:.]\d{2})?(?:\s*[ap]\.?m\b\.?)?)"
    r"|\b(?P<which>in\s+the|this)\s+(?P<period>morning|afternoon|evening)\b"
    r"|\b(?P<tonight>tonight)\b",
    re.IGNORECASE,
)
_ON_BEFORE_DATE_RE = re.compile(r"\bon\s*$", re.IGNORECASE)
_TIME_INTRO_WORDS = ("at", "on", "@")
_LONGEST_TIME_WORDS = 5  # "half past two pm UTC" is the longest time we read
_PUNCTUATION = " ,.;:-()!?"


@dataclass(frozen=True)
class Plan:
    """What to answer one message with.

    kind: "set" (store a reminder at fire_at_utc), "ask" or "refuse".
    description: the reminder text to store.
    reasons: short tags for asks and refusals, used by tests/examples.txt.
    """

    reply: str
    kind: str
    fire_at_utc: datetime | None = None
    description: str | None = None
    reasons: tuple[str, ...] = ()


def _refusal(message: str, reason: str) -> Plan:
    return Plan(f"❌ {message}", "refuse", reasons=(reason,))


def plan_reminder(text: str, default_tz: str, now_utc: datetime) -> Plan:
    """Read one message and decide the answer. Pure: no Telegram, no Redis.

    Order of work:
      1. refuse empty or very long messages
      2. find the date anywhere in the message (chrono_engine.dates) and
         cut it out; also cut out a vague time like "after 1pm"
      3. find the clock time in what is left; the rest is the description
      4. one clear date and time: schedule it. Anything unclear: ask, with
         ready lines to send back. Anything impossible: refuse.
    Messages with no date and no vague time take the old time-only path,
    so they get exactly the same replies as before dates existed. A
    trailing "today"/"tomorrow" with a readable time also takes that path.
    """
    stripped = text.strip()
    if not stripped:
        return _refusal("Send me a reminder with a time, like 'call mom at 5pm'.", "empty")
    if len(stripped) > MAX_MESSAGE_LENGTH:
        return _refusal(
            f"That message is too long. Please keep it under {MAX_MESSAGE_LENGTH} characters.", "too long"
        )

    tz = ZoneInfo(default_tz)
    now_local = now_utc.astimezone(tz)
    match = find_date(stripped, now_local.date())
    if match is not None and match.parsed.status == Status.REJECT:
        return _refusal(match.parsed.message, match.parsed.reason)
    leftover = _unread_date_part(stripped, match)
    if leftover is not None:
        return Plan(
            f"❓ I didn't understand '{leftover}'. Write the date like 2028.06.02, 14 December 2026 "
            "or 'in 3 days'.",
            "ask",
            reasons=("unclear date",),
        )
    rest = stripped
    if match is not None:
        rest = _cut(stripped, match.start, match.end)
    vague = _VAGUE_RE.search(rest)

    if vague is None:
        if match is None:
            return _plan_time_only(stripped, default_tz, now_utc)
        date_word = stripped[match.start:match.end].lower()
        if date_word in ("today", "tomorrow") and not stripped[match.end:].strip(_PUNCTUATION):
            old = _plan_time_only(stripped, default_tz, now_utc)
            if old.reasons != ("bad time",):
                return old
    else:
        rest = _cut(rest, vague.start(), vague.end())

    description, time_result = _find_time(rest, default_tz)
    return _plan_with_date(stripped, description, match, vague, time_result, default_tz, now_local)


def _unread_date_part(text: str, match) -> str | None:
    """Safety net, so a reminder is never set for the wrong day: a date
    part still in the message (see chrono_engine.dates.unread_date_part),
    or a lone "days"/"weeks" or a month-like word right next to the date,
    means part of the date was not read."""
    if match is None:
        before, after = text, ""
    else:
        before, after = text[:match.start], text[match.end:]
    unread = unread_date_part(f"{before} {after}")
    if unread is not None:
        return unread
    if match is not None:
        after_words = after.split()
        if after_words and after_words[0].lower() == "of":
            after_words = after_words[1:]  # "the 14th of Dez"
        for word in before.split()[-1:] + after_words[:1]:
            word = word.strip(_PUNCTUATION)
            if word.lower() in UNIT_WORDS or looks_like_month(word):
                return word
    return None


def _plan_time_only(text: str, default_tz: str, now_utc: datetime) -> Plan:
    """The time-only path, unchanged from before dates were added."""
    description, time_part = _split_description_and_time(text, default_tz=default_tz)
    time_part, force_tomorrow = _extract_tomorrow(time_part)
    time_part, said_today = _extract_today(time_part)
    time_part = _strip_hours_suffix(time_part)
    result = parse_time(time_part, default_tz=default_tz)
    reply = _format_reply(result, description)
    if result.status == Status.CLARIFY:
        return Plan(reply, "ask", reasons=("am/pm",))
    if result.status == Status.REJECT:
        return Plan(reply, "refuse", reasons=("bad time",))

    occurrence = next_occurrence_utc(
        result.hour, result.minute, result.tz_name, now_utc=now_utc, force_tomorrow=force_tomorrow
    )
    if occurrence.status != OccurrenceStatus.OK:
        return Plan(
            reply + f"\n\n⚠️ Couldn't schedule this as a reminder: {occurrence.message}", "refuse", reasons=("dst",)
        )
    tz = ZoneInfo(result.tz_name)
    if said_today and occurrence.instant_utc.astimezone(tz).date() != now_utc.astimezone(tz).date():
        return Plan(
            reply + "\n\n⚠️ That time has already passed today, so no reminder was set. "
            "Send a later time, or say 'tomorrow'.",
            "refuse",
            reasons=("past",),
        )
    return Plan(reply, "set", fire_at_utc=occurrence.instant_utc, description=description or text)


def _cut(text: str, start: int, end: int) -> str:
    """Remove text[start:end], plus an "on" just before it and commas around it."""
    before = _ON_BEFORE_DATE_RE.sub("", text[:start]).rstrip(" ,")
    after = text[end:].lstrip(" ,")
    return f"{before} {after}".strip()


def _description(words: list[str]) -> str | None:
    kept = [w for w in words if w.strip(_PUNCTUATION)]
    while kept and kept[-1].lower() in _TIME_INTRO_WORDS:
        kept.pop()
    return " ".join(kept).strip(_PUNCTUATION) or None


def _find_time(rest: str, default_tz: str) -> tuple[str | None, ParsedTime | None]:
    """Find the clock time in what is left after the date was cut out.

    Tried in this order: right after the last "at"/"on", then at the start,
    then at the end, then any word in the middle that starts with a digit.
    The longest run of words that chrono_engine can read wins. Returns (description, None) when there is no time at all, and a
    REJECT result when a number after "at" is not a real time."""
    words = rest.split()

    def parse(run: list[str]) -> ParsedTime:
        return parse_time(_strip_hours_suffix(" ".join(run).strip(_PUNCTUATION)), default_tz=default_tz)

    for i in range(len(words) - 2, -1, -1):
        if words[i].lower() not in _TIME_INTRO_WORDS:
            continue
        for n in range(min(_LONGEST_TIME_WORDS, len(words) - i - 1), 0, -1):
            result = parse(words[i + 1:i + 1 + n])
            if result.status != Status.REJECT:
                return _description(words[:i] + words[i + 1 + n:]), result
        if words[i + 1][0].isdigit():
            return _description(words[:i] + words[i + 2:]), parse(words[i + 1:i + 2])

    for n in range(min(_LONGEST_TIME_WORDS, len(words)), 0, -1):
        result = parse(words[:n])
        if result.status != Status.REJECT:
            return _description(words[n:]), result
        result = parse(words[-n:])
        if result.status != Status.REJECT:
            return _description(words[:-n]), result

    for i, word in enumerate(words):
        if not word.strip(_PUNCTUATION)[:1].isdigit():
            continue
        for n in range(min(_LONGEST_TIME_WORDS, len(words) - i), 0, -1):
            result = parse(words[i:i + n])
            if result.status != Status.REJECT:
                return _description(words[:i] + words[i + n:]), result
    return _description(words), None


def _plan_with_date(
    text: str,
    description: str | None,
    match,
    vague: re.Match | None,
    time_result: ParsedTime | None,
    default_tz: str,
    now_local: datetime,
) -> Plan:
    """Join the date and time readings. One clear answer: set it. More
    than one, or something missing: ask, and list ready lines."""
    today = now_local.date()
    questions: list[str] = []
    reasons: list[str] = []

    if time_result is not None and time_result.status == Status.REJECT:
        return _refusal(time_result.message, "bad time")
    if time_result is not None and time_result.status == Status.CLARIFY:
        times = [(c.hour, c.minute) for c in time_result.candidates]
        questions.append(f"'{time_result.raw_input}' could be {times[0][0]:02d}:{times[0][1]:02d} or "
                         f"{times[1][0]:02d}:{times[1][1]:02d}.")
        reasons.append("am/pm")
    elif time_result is not None:
        times = [(time_result.hour, time_result.minute)]
    elif vague is not None:
        times = _vague_times(vague, default_tz)
        if not times:
            return _refusal(f"I didn't get the time in '{vague.group(0)}'. Send an exact time, like 13:00.", "bad time")
        questions.append(f"'{vague.group(0)}' is not an exact time.")
        reasons.append("exact time")
    else:
        times = [(9, 0)]
        reasons.append("time")

    if match is not None:
        parsed = match.parsed
        if parsed.status == Status.CLARIFY:
            questions.insert(0, parsed.message)
            reasons.insert(0, parsed.reason)
            dates = [c.date for c in parsed.candidates]
        else:
            dates = [parsed.date]
    elif vague is not None and (vague.group("tonight") or (vague.group("which") or "").lower() == "this"):
        dates = [today]  # "tonight", "this morning"
    else:
        dates = []  # time only: the next time that clock time comes round

    if reasons and reasons[-1] == "time":
        when = f" on {format_date(dates[0])}" if len(dates) == 1 else ""
        questions.append(f"What time{when}?")

    tz_name = time_result.tz_name if time_result is not None else default_tz
    marker = ""
    if time_result is not None and time_result.tz_policy == TzPolicy.EXPLICIT_UTC:
        marker = " UTC"
    elif time_result is not None and time_result.tz_policy == TzPolicy.EXPLICIT_LOCAL:
        marker = " LT"

    pairs = []
    for hour, minute in times:
        for day in dates or [_next_date_for(hour, minute, now_local)]:
            pairs.append((day, hour, minute))

    if not questions and len(pairs) == 1:
        day, hour, minute = pairs[0]
        occurrence = resolve_weekly_occurrence(day, hour, minute, tz_name)
        if occurrence.status == OccurrenceStatus.OK:
            if occurrence.instant_utc <= now_local:
                return _refusal("That time has already passed. Send a later date or time.", "past")
            return Plan(
                _confirm(description, day, hour, minute, tz_name, time_result.status),
                "set",
                fire_at_utc=occurrence.instant_utc,
                description=description or text,
            )

    lines: list[str] = []
    for day, hour, minute in pairs:
        lines.extend(_ready_lines(description, day, hour, minute, tz_name, marker, now_local, questions, reasons))
    if not lines and "time" not in reasons and "exact time" not in reasons:
        return _refusal("That time has already passed. Send a later date or time.", "past")
    time_was_open = "time" in reasons or "exact time" in reasons
    return Plan(_question(questions, lines, time_was_open), "ask", reasons=tuple(dict.fromkeys(reasons)))


def _vague_times(vague: re.Match, default_tz: str) -> list[tuple[int, int]]:
    """The time(s) to offer for a vague time. "after 1pm" offers 13:00;
    "after 5" offers both 05:00 and 17:00; a word period offers its time."""
    if vague.group("time"):
        result = parse_time(_strip_hours_suffix(vague.group("time")), default_tz=default_tz)
        if result.status in (Status.NORMALIZED, Status.WARN):
            return [(result.hour, result.minute)]
        if result.status == Status.CLARIFY:
            return [(c.hour, c.minute) for c in result.candidates]
        return []
    return [_PERIOD_TIMES[(vague.group("period") or "tonight").lower()]]


def _next_date_for(hour: int, minute: int, now_local: datetime) -> date:
    today = now_local.date()
    return today if (hour, minute) > (now_local.hour, now_local.minute) else today + timedelta(days=1)


def _ready_lines(description, day, hour, minute, tz_name, marker, now_local, questions, reasons) -> list[str]:
    """Lines the user can copy and send back. Each one reads with no
    question: a numeric date and a 4-digit 24-hour time ("0900", because
    "09:00" could still be 9 in the evening). A time that daylight
    saving skips or repeats is turned into a time that exists once."""
    tz = ZoneInfo(tz_name)
    wall = datetime(day.year, day.month, day.day, hour, minute)
    occurrence = resolve_weekly_occurrence(day, hour, minute, tz_name)
    head = f"{description} " if description else ""
    if occurrence.status == OccurrenceStatus.OK:
        if occurrence.instant_utc <= now_local:
            return []
        return [f"{head}{day.isoformat()} at {hour:02d}{minute:02d}{marker}"]
    if occurrence.status == OccurrenceStatus.NONEXISTENT:
        moved = wall.replace(tzinfo=tz).astimezone(timezone.utc).astimezone(tz)
        questions.append(
            f"{hour:02d}:{minute:02d} does not exist on {format_date(day)} in {tz_name}, "
            "because the clocks jump forward that night."
        )
        reasons.append("dst gap")
        return [f"{head}{moved.date().isoformat()} at {moved.hour:02d}{moved.minute:02d}{marker}"]
    questions.append(
        f"{hour:02d}:{minute:02d} happens twice on {format_date(day)} in {tz_name}, "
        "because the clocks go back that night. The choices are in UTC."
    )
    reasons.append("dst overlap")
    lines = []
    for fold in (0, 1):
        instant = wall.replace(tzinfo=tz, fold=fold).astimezone(timezone.utc)
        lines.append(f"{head}{instant.date().isoformat()} at {instant.hour:02d}{instant.minute:02d} UTC")
    return lines


def _question(questions: list[str], lines: list[str], time_was_open: bool) -> str:
    text = "❓ " + " ".join(dict.fromkeys(questions))
    if not lines:
        return text + " That one has already passed, so send it again with a later time."
    intro = "Send this" if len(lines) == 1 else "Send one of these"
    intro += ", or change the time:" if time_was_open else ":"
    return "\n".join([f"{text} {intro}"] + [f"  • {line}" for line in lines])


def _confirm(description, day, hour, minute, tz_name, status) -> str:
    label = f"'{description}'" if description else "That"
    when = f"{label} on {format_date(day)} at {hour:02d}:{minute:02d}"
    if status == Status.WARN:
        return f"⚠️ {when}. No timezone given, so I used {tz_name}. Add 'LT' or a timezone if that's wrong."
    return f"✅ {when} ({tz_name})"


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.message.reply_text(START_TEXT)


async def about(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.message.reply_text(ABOUT_TEXT)


async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    plan = plan_reminder(update.message.text or "", context.bot_data["default_tz"], datetime.now(timezone.utc))
    await update.message.reply_text(plan.reply)


def build_application() -> Application:
    _load_dotenv()
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    if not token:
        raise SystemExit(
            "TELEGRAM_BOT_TOKEN is not set. Copy .env.example to .env and fill it in "
            "(get a token from @BotFather on Telegram)."
        )
    default_tz = os.environ.get("DEFAULT_TIMEZONE", "UTC")

    application = Application.builder().token(token).build()
    application.bot_data["default_tz"] = default_tz
    application.add_handler(CommandHandler("start", start))
    application.add_handler(CommandHandler("about", about))
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))
    return application


def main() -> None:
    app = build_application()
    logger.info("chronobot starting (long-polling)...")
    app.run_polling()


if __name__ == "__main__":
    main()
