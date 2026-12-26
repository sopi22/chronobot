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
import traceback
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from difflib import get_close_matches
from fractions import Fraction
from zoneinfo import ZoneInfo, available_timezones

from telegram import Update
from telegram.ext import Application, ContextTypes, MessageHandler, filters

from chrono_engine.canonical import ParsedTime, Status, TzPolicy
from chrono_engine.dates import UNIT_WORDS, find_date, format_date, looks_like_month, unread_date_part
from chrono_engine.dst import OccurrenceStatus, next_repeat_utc, repeat_label, resolve_weekly_occurrence
from chrono_engine.parser import parse_time

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
logger = logging.getLogger(__name__)

# ---- no secret in any log line
# httpx writes one INFO line for every request, with the full address. For
# Telegram that address holds the bot token ("https://api.telegram.org/
# bot<token>/sendMessage"), so the token stood in the log once for every
# answer the bot sent. These two only speak from WARNING up now.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)

_SECRET_NAMES = (
    "TELEGRAM_BOT_TOKEN", "WEBHOOK_SECRET_TOKEN", "CRON_SECRET", "UPSTASH_REDIS_REST_TOKEN", "KV_REST_API_TOKEN",
)
_BOT_TOKEN_SHAPE_RE = re.compile(r"\d{6,}:[A-Za-z0-9_-]{30,}")


def hide_secrets(text: str) -> str:
    """The text with every secret this bot knows taken out: the values of
    its secret settings, and anything that looks like a Telegram bot token."""
    for name in _SECRET_NAMES:
        value = os.environ.get(name)
        if value and len(value) >= 8:
            text = text.replace(value, "(hidden)")
    return _BOT_TOKEN_SHAPE_RE.sub("(hidden)", text)


def _keep_secrets_out_of_logs() -> None:
    """A second guard behind the two lines above: every log line of every
    library, and the error text and traceback that go with it, pass through
    hide_secrets() before anything is written."""
    plain = logging.getLogRecordFactory()
    if getattr(plain, "hides_secrets", False):
        return  # already set (the module was loaded twice)

    def safe(*args, **kwargs):
        record = plain(*args, **kwargs)
        try:
            record.msg, record.args = hide_secrets(record.getMessage()), None
            if record.exc_info and record.exc_info[0] is not None:
                record.exc_text = hide_secrets("".join(traceback.format_exception(*record.exc_info)).rstrip("\n"))
        except Exception as error:  # a log line must never stop the bot, or show what it could not check
            record.msg, record.args, record.exc_info = f"(a log line was left out: {type(error).__name__})", None, None
        return record

    safe.hides_secrets = True
    logging.setLogRecordFactory(safe)


_keep_secrets_out_of_logs()

ABOUT_TEXT = (
    "chronobot -- a Telegram bot that never guesses your time.\n\n"
    "/menu shows everything I can do. /help shows all the ways to write a time.\n\n"
    "Built by Jhoana Sophia Munar.\n"
    "License: MIT.\n"
    "Inspired by Etar (github.com/Etar-Group/Etar-Calendar) for UX ideas only -- "
    "no Etar code is used (Etar is GPL-3.0; this project is a fresh MIT codebase)."
)

HELP_TEXT = (
    "/menu shows everything I can do.\n\n"
    "Tell me a time, e.g. '1pm', '13:54', 'half past two pm', 'quarter to five', 'noon'.\n\n"
    "Add a description before or after the time -- 'call mom at 154' or "
    "'154 call mom' both work.\n\n"
    "Add a date if you like: 'dentist June 2, 2028 at 9am', 'in 3 days 17:00 call mom', "
    "'next Monday 0800 gym'.\n\n"
    "Or say how long from now: 'call mom in 20 minutes', 'in 2 hours check the oven'.\n\n"
    "If your time is ambiguous (like '5' or '154' with no am/pm), I'll ask -- "
    "I never guess.\n\n"
    "Repeat with 'every day', 'every Monday' or 'every 15th': 'take medicine every day at 8pm'.\n\n"
    "Several reminders in one message: put each on its own line.\n\n"
    "/pending shows your reminders (/pending dentist finds one), /cancel 2 removes number 2, "
    "/move 2 to 6pm changes its time.\n"
    "To-dos with no time: /todo buy a notebook, /todos shows them, /done 2 ticks one off.\n"
    "/timezone sets your time zone. /about for details."
)

UNKNOWN_COMMAND_TEXT = "I do not know that command. Send /menu to see everything I can do."
TEXT_ONLY_TEXT = "I can only read text. Type the time and what to remind you of, like 'call mom at 5pm'."
# ---- the menu
# The list Telegram shows when "/" is typed, in this order. scripts/set_menu.py
# gives it to Telegram; the tests check that the bot answers every one of
# them. A command picked from that list is sent at once with nothing after
# it, so each one must answer well when it comes alone.
COMMANDS = (
    ("menu", "🌸 Everything I can do"),
    ("pending", "⏰ See your reminders"),
    ("move", "🎀 Change a reminder's time"),
    ("cancel", "❌ Remove a reminder"),
    ("todo", "📝 Add a to-do with no time"),
    ("todos", "📋 See your to-do list"),
    ("done", "✅ Tick off a to-do"),
    ("timezone", "🌍 See or set your time zone"),
    ("help", "💬 How to write a time"),
    ("about", "☕ Who made me"),
)
# Commands that read or change what is stored, so only the online bot
# (api/index.py) can answer them. The first group needs the chat's time zone.
LIST_COMMANDS = ("/pending", "/cancel", "/move", "/timezone")
TODO_COMMANDS = ("/todo", "/todos", "/done")

MENU_TEXT = (
    "🌸 chronobot menu\n"
    "\n"
    "Everything I can do, in one place.\n"
    "\n"
    "⏰ Set a reminder\n"
    "No command needed, just text me:\n"
    "• call mom at 5pm\n"
    "• dentist June 2, 2028 at 9am\n"
    "• check the oven in 20 minutes\n"
    "• vitamins every day at 8pm\n"
    "For several at once, put each on its own line.\n"
    "\n"
    "🎀 See and change your reminders\n"
    "/pending shows them all\n"
    "/pending mom finds one by a word\n"
    "/move 2 to 6pm changes the time\n"
    "/cancel 2 removes one\n"
    "\n"
    "📝 To-dos with no time\n"
    "/todo buy a notebook adds one\n"
    "/todos shows your list\n"
    "/done 2 ticks one off\n"
    "\n"
    "🌍 Settings and help\n"
    "/timezone shows or sets your time zone\n"
    "/help shows all the ways to write a time\n"
    "/about tells you who made me\n"
    "\n"
    "If a time is unclear, I ask. I never guess ☕"
)

START_TEXT = (
    "🌸 Hi, I'm chronobot!\n"
    "\n"
    "Text me what to remember and when, and I'll remind you on time.\n"
    "\n"
    "Try one:\n"
    "• call mom at 5pm\n"
    "• vitamins every day at 8pm\n"
    "\n"
    "No time? Keep it as a to-do:\n"
    "/todo buy a notebook\n"
    "\n"
    "First, check your time zone:\n"
    "/timezone\n"
    "\n"
    "See everything I can do:\n"
    "/menu\n"
    "\n"
    "If a time is unclear, I ask. I never guess ☕"
)

# Shown by Telegram in an empty chat, before Start is pressed, and on the bot's profile.
BOT_DESCRIPTION = (
    "🌸 Hi, I'm chronobot, a small reminder bot.\n"
    "\n"
    "Text me \"call mom at 5pm\" and I'll remind you on time.\n"
    "\n"
    "⏰ Reminders, once or repeating\n"
    "📝 To-dos with no time\n"
    "💬 If a time is unclear, I ask. I never guess.\n"
    "\n"
    "Press Start to begin ☕"
)
BOT_SHORT_DESCRIPTION = (
    "🌸 A small reminder bot that asks instead of guessing. Text me \"call mom at 5pm\"."
)

EDITED_TEXT = "I do not read edited messages. Please send it again as a new message."


# /pending and /cancel
PENDING_PAGE = 10        # reminders on one page of /pending
_LIST_TEXT_LENGTH = 100  # a longer reminder text is cut in the list, so a page fits in one Telegram message
NO_REMINDERS_TEXT = "You have no reminders waiting. Send one like 'call mom at 5pm'."
CANCEL_USAGE_TEXT = "Send /cancel and the number from /pending (/cancel 2), or a word of the reminder (/cancel dentist)."
JUST_WENT_OFF_TEXT = "That reminder has just gone off, so there was nothing left to cancel."
LIST_NOT_READ_TEXT = "I could not read your reminders just now. Please try again in a minute."
ONLINE_ONLY_TEXT = (
    "/pending, /cancel, /move, /timezone, /todo, /todos and /done work in the online bot only. "
    "A local copy keeps no reminders or to-dos and uses the time zone in DEFAULT_TIMEZONE."
)
SETTINGS_NOT_READ_TEXT = "I could not read your time zone just now. Please send it again in a minute."

# /timezone: big cities that are not a zone name themselves. Every city
# that IS one ("Oslo" in Europe/Oslo) is found without this table.
_CITY_ZONES = {
    "cebu": "Asia/Manila", "davao": "Asia/Manila", "philippines": "Asia/Manila",
    "mumbai": "Asia/Kolkata", "delhi": "Asia/Kolkata", "new delhi": "Asia/Kolkata", "bangalore": "Asia/Kolkata",
    "beijing": "Asia/Shanghai", "osaka": "Asia/Tokyo", "busan": "Asia/Seoul", "hanoi": "Asia/Ho_Chi_Minh",
    "abu dhabi": "Asia/Dubai", "jeddah": "Asia/Riyadh",
    "rotterdam": "Europe/Amsterdam", "hamburg": "Europe/Berlin", "antwerp": "Europe/Brussels",
    "houston": "America/Chicago", "san francisco": "America/Los_Angeles", "seattle": "America/Los_Angeles",
    "washington": "America/New_York", "miami": "America/New_York", "boston": "America/New_York",
    "utc": "UTC", "gmt": "UTC",
    # What people mean by these is the place, with its summer time.
    "est": "America/New_York", "edt": "America/New_York", "pst": "America/Los_Angeles", "pdt": "America/Los_Angeles",
}
_OFFSET_RE = re.compile(r"(?:utc|gmt)?\s*([+-])\s*(\d{1,2})(?::?(\d{2}))?", re.IGNORECASE)
TIMEZONE_HOW_TEXT = (
    "Send a city (/timezone Oslo), a zone name (/timezone Europe/Oslo) "
    "or the hours from UTC (/timezone +8)."
)


# The buttons under a reminder that went off. What a button carries is its
# kind and the time the reminder was for ("tomorrow:1798333200"); the text
# comes from the message the button is under. So nothing is stored for a
# reminder after it went off.
REMINDER_PREFIX = "⏰ Reminder: "
BUTTONS = (("done", "Done"), ("snooze", "Snooze 10 min"), ("tomorrow", "Tomorrow"))
SNOOZE = timedelta(minutes=10)
BUTTON_TOO_OLD_TEXT = "This reminder is too old for its buttons. Send it again as a new message."
BUTTON_NOT_SAVED_TEXT = "I could not save it just now. Tap again in a minute."


def button_data(kind: str, fire_at_utc: datetime) -> str:
    return f"{kind}:{int(fire_at_utc.timestamp())}"


def read_button(data: str) -> tuple[str | None, datetime | None]:
    """(kind, time the reminder was for), or (None, None) for anything that
    is not one of this bot's buttons."""
    kind, _, stamp = data.partition(":")
    if kind not in dict(BUTTONS) or not stamp.isdigit() or len(stamp) > 11:
        return None, None
    return kind, datetime.fromtimestamp(int(stamp), timezone.utc)


def button_outcome(
    kind: str, text: str, fire_at_utc: datetime, tz_name: str, now_utc: datetime
) -> tuple[datetime | None, str]:
    """What a tap does: the new time to remind at (None for Done) and the
    text that takes the place of the reminder and its buttons.
    Snooze is 10 minutes from now, counted from the current minute.
    Tomorrow is tomorrow's date (from now, in the chat's zone) at the clock
    time the reminder was for."""
    if kind == "done":
        return None, f"✅ Done: {text}"
    tz = ZoneInfo(tz_name)
    if kind == "snooze":
        again = now_utc.astimezone(timezone.utc).replace(second=0, microsecond=0) + SNOOZE
        start = "😴 Snoozed"
    else:
        clock = fire_at_utc.astimezone(tz)
        day = now_utc.astimezone(tz).date() + timedelta(days=1)
        # A clock time that a daylight saving change skips or repeats that
        # day is turned into one moment by the zone data; the answer below
        # shows the time it really is.
        again = datetime(day.year, day.month, day.day, clock.hour, clock.minute, tzinfo=tz).astimezone(timezone.utc)
        start = "📅 Moved to tomorrow"
    local = again.astimezone(tz)
    when = f"{format_date(local.date())} at {local:%H:%M} ({zone_label(tz_name)})"
    return again, f"{start}: {text}\nI'll remind you again on {when}."


def zone_label(tz_name: str) -> str:
    """The name to show. The standard name of a fixed offset has its sign
    the wrong way round ("Etc/GMT-8" is 8 hours AHEAD of UTC), so it is
    shown as "UTC+8"."""
    if tz_name.startswith("Etc/GMT") and tz_name[7:8] in ("+", "-") and tz_name[8:].isdigit():
        return f"UTC{'+' if tz_name[7] == '-' else '-'}{tz_name[8:]}"
    return tz_name


def _zone_names() -> tuple[dict[str, str], dict[str, str]]:
    """(zone name in small letters -> zone name, city in small letters ->
    zone name) from the time zone data. Built when /timezone is used, not
    on every message."""
    names = available_timezones()
    # Only "Area/City" names. The old short ones ("EST", "MST") are fixed
    # clocks with no summer time, which is not what people mean by them.
    by_name = {name.lower(): name for name in names if "/" in name}
    by_city: dict[str, str] = {}
    for name in sorted(names, key=lambda n: (len(n), n)):
        if "/" in name and not name.startswith(("Etc/", "SystemV/", "posix/", "right/")):
            # Two zones for one city are two names for the same clock
            # ("America/Argentina/Buenos_Aires" and "America/Buenos_Aires");
            # the longer, newer name wins.
            by_city[name.rsplit("/", 1)[1].replace("_", " ").lower()] = name
    by_city.update(_CITY_ZONES)
    return by_name, by_city


def find_zone(argument: str) -> tuple[str | None, str]:
    """The zone '/timezone <argument>' means, or None and why not."""
    wanted = " ".join(argument.replace("_", " ").split()).lower()
    offset = _OFFSET_RE.fullmatch(wanted)
    if offset is not None:
        sign, hours, minutes = offset.group(1), int(offset.group(2)), offset.group(3) or "00"
        if minutes != "00":
            return None, (
                "I can only keep whole hours from UTC. For a place like India (+5:30) "
                "send its city: /timezone Kolkata."
            )
        if hours > (14 if sign == "+" else 12):
            return None, "Hours from UTC go from -12 to +14. " + TIMEZONE_HOW_TEXT
        return ("UTC" if hours == 0 else f"Etc/GMT{'-' if sign == '+' else '+'}{hours}"), ""
    by_name, by_city = _zone_names()
    zone = by_name.get(argument.strip().lower().replace(" ", "_")) or by_city.get(wanted)
    if zone is not None:
        return zone, ""
    near = get_close_matches(wanted, by_city, n=3, cutoff=0.75)
    if near:
        lines = "\n".join(f"  • /timezone {by_city[city]}" for city in near)
        return None, f"I do not know the time zone '{argument.strip()}'. Did you mean one of these?\n{lines}"
    return None, f"I do not know the time zone '{argument.strip()}'. {TIMEZONE_HOW_TEXT}"


def timezone_reply(argument: str, current: str, own: bool, now_utc: datetime) -> tuple[str | None, str]:
    """The answer to /timezone. current: the zone in use for this chat;
    own: True if the chat set it itself. Returns the zone to save (None to
    save nothing) and the text."""
    def clock(tz_name: str) -> str:
        local = now_utc.astimezone(ZoneInfo(tz_name))
        return f"It is {local:%H:%M} there now ({format_date(local.date())})."

    if not argument.strip():
        start = f"Your time zone is {zone_label(current)}." if own else (
            f"You have not set a time zone, so I use {zone_label(current)}."
        )
        return None, f"{start} {clock(current)}\nTo change it: {TIMEZONE_HOW_TEXT[0].lower()}{TIMEZONE_HOW_TEXT[1:]}"
    if len(argument) > 60:
        return None, f"That is too long for a time zone. {TIMEZONE_HOW_TEXT}"
    zone, why_not = find_zone(argument)
    if zone is None:
        return None, why_not
    lines = [
        f"Your time zone is now {zone_label(zone)}. {clock(zone)}",
        "Reminders you already set keep their moment. /pending shows them in the new time.",
    ]
    if zone.startswith("Etc/"):
        lines.append("A fixed number of hours has no daylight saving time. If your clocks change, send a city.")
    return zone, "\n".join(lines)


def split_command(text: str) -> tuple[str, str]:
    """'/Cancel@ChronoSopiBot 2' -> ('/cancel', '2'). '@ChronoSopiBot' is how
    Telegram writes a command in a group."""
    words = text.split()
    command = words[0].split("@")[0].lower() if words else ""
    return command, " ".join(words[1:])


def command_reply(text: str) -> str:
    """The answer to a message that starts with '/'. Every command gets one,
    so nobody is left thinking the bot is dead. /pending and /cancel need
    the stored reminders, so the online bot answers them itself
    (api/index.py) before it comes here."""
    command, _ = split_command(text)
    if command == "/start":
        return START_TEXT
    if command == "/menu":
        return MENU_TEXT
    if command == "/help":
        return HELP_TEXT
    if command == "/about":
        return ABOUT_TEXT
    if command in LIST_COMMANDS + TODO_COMMANDS:
        return ONLINE_ONLY_TEXT
    return UNKNOWN_COMMAND_TEXT


# ---- a command that came alone
# A command picked from the "/" list is sent at once with nothing after it,
# and on Telegram Web pressing Enter with that list open drops the words
# typed after the command. So a command that needs more asks for it, and
# the next message answers. The bot sends the question with Telegram's
# "force reply": the answer then arrives as a reply to the question, and
# the LAST LINE of the question says which command it belongs to. Nothing
# is stored for it.
ASK_TODO = "📝 What should I add? Just type it."
ASK_CANCEL = "Which one should I remove? Send its number or a word."
ASK_DONE = "Which one is done? Send its number or a word."
ASK_MOVE = "Which one, and to when? Like: 2 to 6pm"
_QUESTIONS = {ASK_TODO: "/todo", ASK_CANCEL: "/cancel", ASK_DONE: "/done", ASK_MOVE: "/move"}
# What is shown, greyed, in the box where the answer is typed.
ASK_HINTS = {"/todo": "buy a notebook", "/cancel": "2", "/done": "2", "/move": "2 to 6pm"}


def asked_command(question: str | None) -> str | None:
    """The command a message of the bot was asking for, or None if that
    message was not one of the four questions."""
    lines = (question or "").strip().splitlines()
    return _QUESTIONS.get(lines[-1].strip()) if lines else None


def ask_about_reminders(command: str, waiting: list[tuple], tz_name: str) -> tuple[str, bool]:
    """For /cancel or /move alone: (the list with the question under it,
    True), or (the "no reminders" text, False) when there is nothing to
    ask about. waiting as for pending_reply."""
    if not waiting:
        return NO_REMINDERS_TEXT, False
    lines = [f"Your reminders ({len(waiting)}), times in {zone_label(tz_name)}:"]
    lines += _list_lines(_numbered(waiting)[:PENDING_PAGE], tz_name)
    if len(waiting) > PENDING_PAGE:
        lines.append(f"...and {len(waiting) - PENDING_PAGE} more. /pending 2 shows them.")
    return "\n".join(lines + ["", ASK_CANCEL if command == "/cancel" else ASK_MOVE]), True


def ask_about_todos(texts: list[str]) -> tuple[str, bool]:
    """For /done alone: (the list with the question under it, True), or
    (the "empty list" text, False)."""
    if not texts:
        return NO_TODOS_TEXT, False
    lines = [f"Your to-dos ({len(texts)}):"] + _todo_lines(texts, range(min(PENDING_PAGE, len(texts))))
    if len(texts) > PENDING_PAGE:
        lines.append(f"...and {len(texts) - PENDING_PAGE} more. /todos 2 shows them.")
    return "\n".join(lines + ["", ASK_DONE]), True


# ---- to-dos: things to do with no time. Kept apart from reminders: nothing
# goes off, they wait in a list until they are ticked off.
MAX_TODOS = 100          # for one chat
TODO_USAGE_TEXT = "Send /todo and what to do: /todo buy a notebook. /todos shows your list, /done 2 ticks off number 2."
DONE_USAGE_TEXT = "Send /done and the number from /todos (/done 2), or a word of it (/done notebook)."
NO_TODOS_TEXT = "Your to-do list is empty. Add one like this: /todo buy a notebook."
ALREADY_DONE_TEXT = "That one was already ticked off."
TODOS_NOT_READ_TEXT = "I could not read your to-do list just now. Please try again in a minute."


def todo_texts(message_text: str) -> list[str]:
    """The to-dos in a '/todo ...' message: what follows the command, one
    for each line (";" works like a new line, as for reminders)."""
    after = message_text.strip().split(None, 1)
    if len(after) < 2:
        return []
    return [part.strip() for part in _LINE_SPLIT_RE.split(after[1]) if part.strip(_PUNCTUATION)]


def todo_added_reply(new: list[str], count_before: int) -> tuple[list[str], str]:
    """(the to-dos to store, the answer) for /todo. All of them or none:
    if the list would pass MAX_TODOS, nothing is added."""
    if not new:
        return [], TODO_USAGE_TEXT
    if len(new) > MAX_LINES:
        return [], f"That is {len(new)} to-dos in one message. Please send at most {MAX_LINES} at a time."
    if count_before + len(new) > MAX_TODOS:
        return [], f"Your list has {count_before} to-dos and holds {MAX_TODOS}. Tick some off first: /todos."
    first = count_before + 1
    if len(new) == 1:
        head = f"📝 To-do {first}: {new[0]}"
    else:
        head = "\n".join([f"📝 {len(new)} to-dos added:"] + [f"  {n}. {text}" for n, text in enumerate(new, start=first)])
    return new, f"{head}\n/todos shows your list, /done {first} ticks off number {first}."


def _find_texts(texts: list[str], query: str) -> list[int]:
    """Indexes of the texts that have every word of the query at the START
    of one of their words ("note" finds "buy a notebook", "all" does not
    find "call")."""
    wanted = [w for w in re.split(r"[^\w:]+", query.lower()) if w]
    found = []
    for i, text in enumerate(texts):
        words = [w for w in re.split(r"[^\w:]+", text.lower()) if w]
        if wanted and all(any(word.startswith(w) for word in words) for w in wanted):
            found.append(i)
    return found


def _todo_lines(texts: list[str], indexes) -> list[str]:
    return [f"  {i + 1}. {texts[i] if len(texts[i]) <= _LIST_TEXT_LENGTH else texts[i][:_LIST_TEXT_LENGTH].rstrip() + '...'}" for i in indexes]


def todos_reply(texts: list[str], argument: str = "") -> str:
    """The answer to /todos: the list, oldest first, ten on a page.
    "/todos 2" is the second page; "/todos note" shows the ones with that word."""
    if not texts:
        return NO_TODOS_TEXT
    argument = argument.strip()
    if argument and not argument.isdigit():
        found = _find_texts(texts, argument)
        if not found:
            return f"No to-do has '{argument[:60]}'. Send /todos to see all {len(texts)}."
        lines = [f"Your to-dos with '{argument[:60]}' ({len(found)} of {len(texts)}):"] + _todo_lines(texts, found[:PENDING_PAGE])
        if len(found) > PENDING_PAGE:
            lines.append(f"...and {len(found) - PENDING_PAGE} more. Add a word to see fewer.")
        return "\n".join(lines + ["", f"/done {found[0] + 1} ticks off number {found[0] + 1}."])
    pages = (len(texts) + PENDING_PAGE - 1) // PENDING_PAGE
    page = int(argument) if argument else 1
    if not 1 <= page <= pages:
        return f"There is no page {argument}. Your list has {pages} page{'s' if pages > 1 else ''}: send /todos."
    first = (page - 1) * PENDING_PAGE
    lines = [f"Your to-dos ({len(texts)}):"] + _todo_lines(texts, range(first, min(first + PENDING_PAGE, len(texts))))
    lines += ["", f"/done {first + 1} ticks off number {first + 1}."]
    if pages > 1:
        more = f" Send /todos {page + 1} for the next page." if page < pages else ""
        lines.append(f"Page {page} of {pages}.{more}")
    return "\n".join(lines)


def done_choice(texts: list[str], argument: str) -> tuple[int | None, str]:
    """Which to-do '/done <argument>' means, counted from 0, or None and
    the answer to send. A number from /todos, or words that fit exactly
    one to-do; if they fit several, those are listed and nothing is ticked off."""
    argument = argument.strip()
    if not texts:
        return None, NO_TODOS_TEXT
    if not argument:
        return None, DONE_USAGE_TEXT
    if argument.isdigit():
        if not 1 <= int(argument) <= len(texts):
            some = "1 to-do" if len(texts) == 1 else f"{len(texts)} to-dos"
            return None, f"There is no to-do {argument}. You have {some}: send /todos to see the numbers."
        return int(argument) - 1, ""
    if argument.lower() in ("all", "everything"):
        return None, "I tick off one at a time, so nothing goes by mistake: /done 2."
    found = _find_texts(texts, argument)
    if not found:
        return None, f"No to-do has '{argument[:60]}'. {DONE_USAGE_TEXT}"
    if len(found) == 1:
        return found[0], ""
    lines = [f"{len(found)} to-dos have '{argument[:60]}'. Send /done with the number of one:"] + _todo_lines(texts, found[:PENDING_PAGE])
    if len(found) > PENDING_PAGE:
        lines.append(f"...and {len(found) - PENDING_PAGE} more.")
    return None, "\n".join(lines)


def done_reply(text: str, left: int) -> str:
    """Says what was ticked off, so a wrong number is seen at once, and
    gives the line that puts it back."""
    still = "Your list is empty now." if left == 0 else ("1 to-do left." if left == 1 else f"{left} to-dos left.")
    return f"✅ Done: {text}\n{still}\nTo put it back, send this:\n  /todo {text}"


def todo_hint(text: str) -> str:
    """Added to the answer for a message with no time in it: such a text
    may be meant as a to-do. Only a hint; the bot does not decide that."""
    return f"\nNo time needed? Keep it as a to-do: /todo {text.strip()[:200]}"


def _list_lines(numbered: list[tuple], tz_name: str) -> list[str]:
    """The lines of a list of reminders. numbered: (number, time, text,
    repeat rule or None). Reminders at the same minute share one time line."""
    tz = ZoneInfo(tz_name)
    lines: list[str] = []
    shown_time = None
    for number, fire_at, text, rule in numbered:
        local = fire_at.astimezone(tz)
        when = f"{format_date(local.date())}, {local:%H:%M}"
        if when != shown_time:
            lines.append(when)
            shown_time = when
        if len(text) > _LIST_TEXT_LENGTH:
            text = text[:_LIST_TEXT_LENGTH].rstrip() + "..."
        if rule:
            text += f" ({repeat_label(rule)})"
        lines.append(f"  {number}. {text}")
    return lines


def _numbered(waiting: list[tuple]) -> list[tuple]:
    """(number, time, text, repeat rule or None) for each (time, text) or
    (time, text, rule). The number is the place in the whole list, which is
    what /cancel and /move take."""
    return [(n, fire_at, text, (rule[0] if rule else None)) for n, (fire_at, text, *rule) in enumerate(waiting, start=1)]


def find_reminders(waiting: list[tuple], tz_name: str, query: str) -> list[tuple]:
    """The reminders that have every word of the query, as _numbered()
    rows. A word matches the START of a word of the text, or of the date
    and time as shown: "oct" and "october", "tue", "2027", "20", "13:00".
    Only the start, so "all" does not match "call"."""
    tz = ZoneInfo(tz_name)
    wanted = [w for w in re.split(r"[^\w:]+", query.lower()) if w]
    found = []
    for row in _numbered(waiting):
        local = row[1].astimezone(tz)
        shown = f"{row[2]} {local:%A %B %Y %H:%M} {local.day} {local.date().isoformat()}".lower()
        words = [w for w in re.split(r"[^\w:]+", shown) if w]
        if wanted and all(any(word.startswith(w) for word in words) for w in wanted):
            found.append(row)
    return found


def pending_reply(waiting: list[tuple], tz_name: str, argument: str = "") -> str:
    """The answer to /pending. waiting: (time, text) of each reminder,
    earliest first, or (time, text, repeat rule) for one that repeats: its
    line then ends with "(every day)" and the time is its next one.
    "/pending 2" is the second page; "/pending october" or "/pending call
    mom" shows only the reminders with those words. The numbers are always
    the place in the whole list, so /cancel and /move take them as shown."""
    if not waiting:
        return NO_REMINDERS_TEXT
    argument = argument.strip()
    if argument and not argument.isdigit():
        found = find_reminders(waiting, tz_name, argument)
        if not found:
            return f"No reminder has '{argument[:60]}'. Send /pending to see all {len(waiting)}."
        lines = [f"Your reminders with '{argument[:60]}' ({len(found)} of {len(waiting)}), times in {zone_label(tz_name)}:"]
        lines += _list_lines(found[:PENDING_PAGE], tz_name)
        if len(found) > PENDING_PAGE:
            lines.append(f"...and {len(found) - PENDING_PAGE} more. Add a word to see fewer.")
        number = found[0][0]
        return "\n".join(lines + ["", f"/cancel {number} removes number {number}. /move {number} to 6pm changes its time."])
    pages = (len(waiting) + PENDING_PAGE - 1) // PENDING_PAGE
    page = int(argument) if argument else 1
    if not 1 <= page <= pages:
        return f"There is no page {argument}. Your list has {pages} page{'s' if pages > 1 else ''}: send /pending."
    first = (page - 1) * PENDING_PAGE
    lines = [f"Your reminders ({len(waiting)}), times in {zone_label(tz_name)}:"]
    lines += _list_lines(_numbered(waiting)[first:first + PENDING_PAGE], tz_name)
    lines.append("")
    lines.append(f"/cancel {first + 1} removes number {first + 1}. /move {first + 1} to 6pm changes its time.")
    if pages > 1:
        more = f" Send /pending {page + 1} for the next page." if page < pages else ""
        lines.append(f"Page {page} of {pages}.{more} /pending and a word finds one: /pending dentist.")
    return "\n".join(lines)


def cancel_choice(waiting: list[tuple], tz_name: str, argument: str) -> tuple[int | None, str]:
    """Which reminder '/cancel <argument>' means, counted from 0, or None
    and the answer to send when it means none. The argument is the number
    from /pending, or words: then it must fit exactly one reminder. If it
    fits several, they are listed and nothing is cancelled."""
    count = len(waiting)
    argument = argument.strip()
    if count == 0:
        return None, NO_REMINDERS_TEXT
    if not argument:
        return None, CANCEL_USAGE_TEXT
    if argument.isdigit():
        if not 1 <= int(argument) <= count:
            some = "1 reminder" if count == 1 else f"{count} reminders"
            return None, f"There is no reminder {argument}. You have {some}: send /pending to see the numbers."
        return int(argument) - 1, ""
    if argument.lower() in ("all", "everything"):
        return None, "I cancel one reminder at a time, so nothing goes by mistake: /cancel 2."
    found = find_reminders(waiting, tz_name, argument)
    if not found:
        return None, f"No reminder has '{argument[:60]}'. {CANCEL_USAGE_TEXT}"
    if len(found) == 1:
        return found[0][0] - 1, ""
    lines = [f"{len(found)} reminders have '{argument[:60]}'. Send /cancel with the number of one:"]
    lines += _list_lines(found[:PENDING_PAGE], tz_name)
    if len(found) > PENDING_PAGE:
        lines.append(f"...and {len(found) - PENDING_PAGE} more.")
    return None, "\n".join(lines)


MOVE_USAGE_TEXT = (
    "Send /move, the number from /pending and the new time: /move 2 to 6pm, /move 2 Friday, "
    "/move 2 tomorrow 9am, /move 2 in 2 hours."
)
_READY_PART_RE = re.compile(r"(?:\d{4}-\d{2}-\d{2} )?at \d{4}(?: UTC| LT)?$")


def move_request(argument: str) -> tuple[str, str]:
    """'2 to 6pm' -> ('2', '6pm'): the number and the new time."""
    words = argument.split()
    rest = " ".join(words[1:])
    if rest.lower().startswith("to "):
        rest = rest[3:]
    return (words[0] if words else ""), rest.strip()


def plan_move(
    number: int, fire_at_utc: datetime, text: str, repeat: tuple[str, str, str] | None,
    new_time: str, tz_name: str, now_utc: datetime,
) -> Plan:
    """What '/move <number> <new_time>' does to one reminder. kind "set":
    fire_at_utc (and repeat) is where it goes, and the reply says so.

    Only a time ("6pm") keeps the date; only a date ("Friday") keeps the
    clock time; both change both. For a repeating reminder (repeat is its
    rule, "HH:MM" and zone) only the clock time can be changed.
    The new time is read by plan_reminder, so everything it asks about or
    refuses is asked about or refused here too, and nothing is moved. The
    lines of a question are rewritten as /move lines."""
    if not new_time:
        return _refusal(MOVE_USAGE_TEXT, "bad time")
    tz = ZoneInfo(tz_name)
    old = fire_at_utc.astimezone(tz)
    has_date = bool(
        find_date(new_time, now_utc.astimezone(tz).date()) is not None
        or _FROM_NOW_RE.search(new_time) or _EVERY_RE.search(new_time)
        or _OTHER_EVERY_RE.search(new_time) or _VAGUE_RE.search(new_time)
    )
    if repeat is not None:
        label = repeat_label(repeat[0])
        if has_date:
            return _refusal(
                f"Number {number} repeats ({label}). I can change its time: /move {number} to 9pm. "
                "To change its day, cancel it and send it again.",
                "repeat",
            )
        asked = f"{label} {new_time}"
    elif has_date:
        asked = new_time
    else:
        asked = f"{old.date().isoformat()} {new_time}"   # the same date, a new time
    plan = plan_reminder(asked, tz_name, now_utc)
    if plan.kind == "ask" and plan.reasons == ("time",):
        if has_date and repeat is None:
            plan = plan_reminder(f"{new_time} at {old:%H%M}", tz_name, now_utc)   # a new date, the same time
        else:
            # No date and no time that can be read: say what is wrong with it.
            alone = plan_reminder(new_time, tz_name, now_utc)
            if alone.kind == "refuse":
                return alone
            return _refusal(f"I did not find a time in '{new_time[:60]}'. {MOVE_USAGE_TEXT}", "bad time")
    if plan.kind == "ask":
        lines = []
        for line in plan.reply.splitlines():
            ready = _READY_PART_RE.search(line) if line.startswith("  • ") else None
            lines.append(f"  • /move {number} {ready.group(0)}" if ready else line)
        return Plan("\n".join(lines), "ask", reasons=plan.reasons)
    if plan.kind != "set":
        return plan
    if plan.description not in (asked, f"{new_time} at {old:%H%M}"):
        return _refusal(
            f"I read the new time, but not '{plan.description[:60]}'. Send only the time: /move {number} to 6pm.",
            "bad time",
        )
    if repeat is not None and plan.repeat is None:
        return _refusal(MOVE_USAGE_TEXT, "bad time")
    new_repeat = plan.repeat if repeat is not None else None
    if new_repeat is not None:
        same = f"{new_repeat[1]:02d}:{new_repeat[2]:02d}" == repeat[1] and new_repeat[3] == repeat[2]
    else:
        same = plan.fire_at_utc == fire_at_utc
    if same:
        return _refusal(f"Number {number} is already at that time.", "bad time")
    new = plan.fire_at_utc.astimezone(tz)
    if new_repeat is not None:
        rule, hour, minute, zone = new_repeat
        said = (
            f"Moved: '{text}' is now {repeat_label(rule)} at {hour:02d}:{minute:02d} ({zone_label(zone)}). "
            f"Next on {format_date(plan.fire_at_utc.astimezone(ZoneInfo(zone)).date())}.\n"
            f"Before: at {repeat[1]}."
        )
    else:
        said = (
            f"Moved: '{text}' to {format_date(new.date())} at {new:%H:%M} ({zone_label(tz_name)}).\n"
            f"Before: {format_date(old.date())} at {old:%H:%M}."
        )
    return Plan(said, "set", fire_at_utc=plan.fire_at_utc, description=text, repeat=new_repeat)


def cancelled_reply(
    fire_at_utc: datetime, text: str, tz_name: str, repeat: tuple[str, str, str] | None = None
) -> str:
    """Says what was cancelled, so a wrong number is seen at once, and gives
    a ready line to set it again. repeat: (rule, "HH:MM", zone) of a
    repeating reminder; cancelling it stops the whole series."""
    if repeat is not None:
        rule, clock, zone = repeat
        marker = "" if zone == tz_name else (" UTC" if zone == "UTC" else "")
        return (
            f"Cancelled: '{text}', {repeat_label(rule)} at {clock} ({zone_label(zone)}). It will not come again.\n"
            "To set it again, send this:\n"
            f"  • {text} {repeat_label(rule)} at {clock.replace(':', '')}{marker}"
        )
    local = fire_at_utc.astimezone(ZoneInfo(tz_name))
    return (
        f"Cancelled: '{text}' on {format_date(local.date())} at {local:%H:%M} ({zone_label(tz_name)}).\n"
        "To set it again, send this:\n"
        f"  • {text} {local.date().isoformat()} at {local:%H%M}"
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


_HOURS_SUFFIX_RE = re.compile(r"^(\d{4})\s*(?:h|hr|hrs)\b", re.IGNORECASE)


def _strip_hours_suffix(time_part: str) -> str:
    """Accept maritime/military "1548H" / "1548 hrs" by dropping the suffix,
    leaving plain 4-digit 24-hour time ("1548") that chrono_engine already
    parses. Anything after the suffix (e.g. a timezone) is kept."""
    return _HOURS_SUFFIX_RE.sub(r"\1", time_part.strip(), count=1)


# ---- one message in, one plan out ----

MAX_MESSAGE_LENGTH = 500

# Vague times: the bot asks for an exact time and offers one.
# "after 1pm" offers 13:00. The word periods offer these times:
_PERIOD_TIMES = {"morning": (9, 0), "afternoon": (13, 0), "evening": (18, 0), "tonight": (20, 0)}
# "tomorrow morning", "Friday night": a period word right after a date word.
# "night" offers 20:00 like "tonight".
_PERIOD_AFTER_DATE_RE = re.compile(
    r"[\s,]*(?:(?P<period>morning|afternoon|evening)|(?P<tonight>night|tonight))\b", re.IGNORECASE
)
_VAGUE_RE = re.compile(
    r"\b(?:after|before)\s+(?P<time>noon|midnight|\d{1,4}(?:[:.]\d{2})?(?:\s*[ap]\.?m\b\.?)?)"
    r"|\b(?P<which>in\s+the|this)\s+(?P<period>morning|afternoon|evening)\b"
    r"|\b(?P<tonight>tonight)\b",
    re.IGNORECASE,
)
# "in 20 minutes", "after 2 hours", "in 1 hour and 30 minutes", "in half an
# hour", "45 mins from now": a length of time from now, not a clock time.
# The amount is digits ("20", "1.5") or a word from "a" and "one" to "ninety-nine".
_ONES = ("one", "two", "three", "four", "five", "six", "seven", "eight", "nine")
_TEENS = ("ten", "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen")
_WORD_AMOUNTS = {"a": 1, "an": 1}
_WORD_AMOUNTS.update({word: n for n, word in enumerate(_ONES, start=1)})
_WORD_AMOUNTS.update({word: n for n, word in enumerate(_TEENS, start=10)})
for _n, _ten in enumerate(("twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"), start=2):
    _WORD_AMOUNTS[_ten] = _n * 10
    _WORD_AMOUNTS.update({f"{_ten} {word}": _n * 10 + i for i, word in enumerate(_ONES, start=1)})
_AMOUNT_WORDS = "|".join(w.replace(" ", "[- ]") for w in sorted(_WORD_AMOUNTS, key=len, reverse=True))
_AMOUNT = rf"(?:\d+(?:\.\d+)?\s*|(?:{_AMOUNT_WORDS})\s+)"
_SPAN = (
    rf"(?:{_AMOUNT}(?:hours?|hrs?)(?:\s+(?:and\s+)?{_AMOUNT}(?:minutes?|mins?))?"
    rf"|{_AMOUNT}(?:minutes?|mins?)|half\s+an\s+hour)"
)
# (?<![.,]) so the "5 hours" inside "1,5 hours from now" is not read alone.
_FROM_NOW_RE = re.compile(rf"\b(?<![.,])(?:(?:in|after)\s+{_SPAN}|{_SPAN}\s+from\s+now)\b", re.IGNORECASE)
_SPAN_PART_RE = re.compile(rf"(\d+(?:\.\d+)?|\b(?:{_AMOUNT_WORDS}))\s*(h|m)", re.IGNORECASE)
MAX_FROM_NOW_MINUTES = 7 * 24 * 60
# Repeating reminders: "every day", "every Monday", "every 15th". "daily"
# counts only next to the time or at the end ("vitamins daily at 8am"), so
# "daily standup at 9am" stays one reminder.
_WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_WEEKDAY_WORD = r"(?:mon|tues?|wed(?:nes)?|thu(?:rs?)?|fri|sat(?:ur)?|sun)(?:day)?s?"
_EVERY_RE = re.compile(
    r"\b(?:every\s*day|each\s+day|daily(?=\s*(?:at\b|@|\d|$)))"
    rf"|\bevery\s+(?P<weekday>{_WEEKDAY_WORD})\b"
    r"|\bevery\s+(?P<day1>\d{1,2})(?:st|nd|rd|th)\b(?:\s+of\s+(?:the|each|every)\s+month\b)?"
    r"|\bevery\s+month\s+on\s+the\s+(?P<day2>\d{1,2})(?:st|nd|rd|th)?\b"
    r"|\b(?:on\s+)?the\s+(?P<day3>\d{1,2})(?:st|nd|rd|th)\s+of\s+(?:every|each)\s+month\b",
    re.IGNORECASE,
)
# "every" with a repeat the bot does not do. Said plainly, never read as a
# single reminder ("every 2 weeks at 9am" must not become one for today).
_OTHER_EVERY_RE = re.compile(
    r"\b(?:every|each)\s+(?:(?:other|second|third|\d+|two|three|four|few)(?:\s+[a-z]+)?"
    r"|weekdays?|weekends?|weeks?|months?|years?|hours?|minutes?|mornings?|afternoons?|evenings?|nights?)\b",
    re.IGNORECASE,
)
REPEAT_HOW_TEXT = (
    "I can repeat every day, every week on one day ('every Monday') or every month on one day "
    "('every 15th', up to the 28th)."
)
_ON_BEFORE_DATE_RE = re.compile(r"\bon\s*$", re.IGNORECASE)
_ON_STAYS_BEFORE_RE = re.compile(r"(?:today|tomorrow|tonight|in|after)\b", re.IGNORECASE)
_TIME_INTRO_WORDS = ("at", "on", "@")
_LONGEST_TIME_WORDS = 5  # "half past two pm UTC" is the longest time we read
_PUNCTUATION = " ,.;:-()!?"
_NOT_A_TIME = ParsedTime(Status.REJECT, message="not a time here")
# A line the bot offered itself ends like "2026-12-14 at 1700". It is read
# with no question, even when its text has another time in it.
_READY_LINE_END_RE = re.compile(r"\d{4}-\d{2}-\d{2} at \d{4}(?: UTC| LT)?$")
# "13.54" or "1500" alone is more likely an amount than a second time.
_AMOUNT_RE = re.compile(r"\d+(?:\.\d+)?")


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
    # Only for a repeating reminder: (rule, hour, minute, time zone), see
    # chrono_engine.dst.repeat_label for the rules. fire_at_utc is the first time.
    repeat: tuple[str, int, int, str] | None = None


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
    A message with no date uses the next time the clock time comes round:
    today, or tomorrow if it has passed. "today" with a passed time is
    refused. Every message, with or without a date, gets the same wording.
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
    repeats = list(_EVERY_RE.finditer(stripped))
    if repeats:
        return _plan_repeat(stripped, repeats, default_tz, now_local)
    other_every = _OTHER_EVERY_RE.search(stripped)
    if other_every is not None:
        return _refusal(f"I do not repeat '{other_every.group(0)}'. {REPEAT_HOW_TEXT}", "repeat")
    from_now = _FROM_NOW_RE.search(stripped)
    if from_now is not None:
        return _plan_from_now(stripped, from_now, default_tz, now_local)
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
    rest, vague = stripped, None
    if match is not None:
        period = _PERIOD_AFTER_DATE_RE.match(stripped, match.end)
        if period is not None:
            vague = period
            rest = _cut(stripped, match.start, period.end())
        else:
            rest = _cut(stripped, match.start, match.end)
    if vague is None:
        vague = _VAGUE_RE.search(rest)
        if vague is not None:
            rest = _cut(rest, vague.start(), vague.end())

    description, time_result = _find_time(rest, default_tz, bare_digits_anywhere=match is not None)
    if match is None and vague is None and time_result is None:
        # "no time" marks a text with no time in it at all (plan_message lets
        # such a line share the time of another line). A single word with a
        # digit is a time written wrongly, which is not the same.
        if " " in stripped:
            return Plan(
                "❌ I didn't find a time in that. Write it like 'call mom at 5pm' or 'call mom 17:00'.",
                "refuse",
                reasons=("bad time", "no time"),
            )
        # One word: chrono_engine says exactly what is wrong ("1354pm": hour 13 with pm).
        message = parse_time(_strip_hours_suffix(stripped), default_tz=default_tz).message
        reasons = ("bad time",) if any(c.isdigit() for c in stripped) else ("bad time", "no time")
        return Plan(f"❌ {message}", "refuse", reasons=reasons)
    others: list[ParsedTime] = []
    if time_result is not None and description and not _READY_LINE_END_RE.search(stripped):
        others = _other_times(description, default_tz, tuple(_clocks(time_result)))
    if others:
        # The lines to send back keep the whole text, so nothing is lost.
        description = " ".join(rest.split()).strip(_PUNCTUATION)
    return _plan_with_date(stripped, description, match, vague, time_result, default_tz, now_local, others)


def _plan_repeat(text: str, repeats: list[re.Match], default_tz: str, now_local: datetime) -> Plan:
    """A repeating reminder ("take medicine every day at 8pm"). It needs
    one clear clock time. With a date, a second repeat, a second time or
    "in 20 minutes" in the same message the bot asks for one of them.

    repeats: every repeat phrase found in the message as it was sent. A
    phrase with "every" or "each" in it is the repeat; a "daily" beside it
    is then a plain word of the text if the repeat is every day ("every day
    at 8pm read the daily"), and a second repeat if it is not ("daily at
    8am every Monday")."""
    spelled_out = [m for m in repeats if not m.group(0).lower().startswith("daily")]
    every = spelled_out[0] if spelled_out else repeats[0]
    phrase = " ".join(every.group(0).split())
    rest = " ".join((text[:every.start()].rstrip(" ,") + " " + text[every.end():].lstrip(" ,")).split())
    rest = rest.strip(_PUNCTUATION)
    if every.group("weekday"):
        rule = f"w{_WEEKDAYS.index(every.group('weekday')[:3].lower())}"
    elif every.group("day1") or every.group("day2") or every.group("day3"):
        day = int(every.group("day1") or every.group("day2") or every.group("day3"))
        if not 1 <= day <= 28:
            return _refusal(
                f"Not every month has a day {day}, so I do not repeat on it. Use a day from 1 to 28, like 'every 28th'.",
                "repeat",
            )
        rule = f"m{day}"
    else:
        rule = "d"
    # A second repeat is counted in the message as it was sent, not in what
    # is left after the first one is cut out: cutting "every day" out of
    # "test daily every day at 5am" puts "daily" next to the time, and it
    # would then count as a repeat that was never there.
    second_repeat = len(spelled_out) > 1 or (bool(spelled_out) and len(repeats) > len(spelled_out) and rule != "d")
    if (
        second_repeat
        or _OTHER_EVERY_RE.search(rest)
        or _FROM_NOW_RE.search(rest)
        or _VAGUE_RE.search(rest)
        or find_date(rest, now_local.date()) is not None
        or unread_date_part(rest) is not None
    ):
        return Plan(
            f"❓ I read '{phrase}', and there is another date or repeat in that. Send it again with only one of them.",
            "ask",
            reasons=("two times",),
        )
    description, time_result = _find_time(rest, default_tz, bare_digits_anywhere=True)
    label = repeat_label(rule)
    head = f"{description} " if description else ""
    if time_result is None:
        return Plan(
            f"❓ What time {label}? Send this, or change the time:\n  • {head}{label} at 0900",
            "ask",
            reasons=("time",),
        )
    if time_result.status == Status.REJECT:
        return _refusal(time_result.message, "bad time")
    if description and _other_times(description, default_tz, tuple(_clocks(time_result))):
        return Plan(
            "❓ I found more than one time in that. A repeating reminder has one time. Send it again with one.",
            "ask",
            reasons=("two times",),
        )
    clocks = _clocks(time_result)
    if len(clocks) > 1:
        shown = " or ".join(f"{hour:02d}:{minute:02d}" for hour, minute, _, _ in clocks)
        lines = "\n".join(f"  • {head}{label} at {hour:02d}{minute:02d}{marker}" for hour, minute, _, marker in clocks)
        return Plan(f"❓ '{time_result.raw_input}' could be {shown}. Send one of these:\n{lines}", "ask", reasons=("am/pm",))
    hour, minute, zone, _ = clocks[0]
    first = next_repeat_utc(rule, hour, minute, zone, now_local.astimezone(timezone.utc))
    first_day = first.astimezone(ZoneInfo(zone)).date()
    name = f"'{description}'" if description else "Reminder"
    return Plan(
        f"🔁 {name} {label} at {hour:02d}:{minute:02d} ({zone_label(zone)}). First on {format_date(first_day)}.\n"
        "/pending shows it, /cancel stops it.",
        "set",
        fire_at_utc=first,
        description=description or text,
        repeat=(rule, hour, minute, zone),
    )


def _plan_from_now(text: str, span: re.Match, default_tz: str, now_local: datetime) -> Plan:
    """A reminder some minutes or hours from now ("call mom in 20 minutes").
    Counted from the current minute, seconds dropped: at 10:00:40, "in 2
    minutes" is 10:02. The bot does not mix this with a date or a clock
    time in the same message; it asks for one of them."""
    phrase = span.group(0)
    # Every word stays in the text, also an "on" or "at" next to the time
    # ("turn the oven on in 10 minutes").
    rest = " ".join((text[:span.start()].rstrip(" ,") + " " + text[span.end():].lstrip(" ,")).split())
    rest = rest.strip(_PUNCTUATION)
    if (
        _FROM_NOW_RE.search(rest)
        or _VAGUE_RE.search(rest)
        or find_date(rest, now_local.date()) is not None
        or unread_date_part(rest) is not None
        or _other_times(rest, default_tz)
    ):
        return Plan(
            f"❓ I read '{phrase}', and there is another date or time in that. Send it again with only one of them.",
            "ask",
            reasons=("two times",),
        )
    half_an_hour = "half" in phrase.lower()
    total = Fraction(30 if half_an_hour else 0)
    for amount, unit in () if half_an_hour else _SPAN_PART_RE.findall(phrase):
        if "." in amount and unit.lower() == "m":
            return _refusal("I count whole minutes. Send it like 'in 3 minutes'.", "bad time")
        number = _WORD_AMOUNTS.get(re.sub(r"[- ]+", " ", amount.lower())) or Fraction(amount)
        total += number * (60 if unit.lower() == "h" else 1)
    minutes = round(total)  # "1.5 hours" is 90 minutes; Fraction keeps very long numbers safe
    if minutes < 1:
        return _refusal("That is no time from now. Send at least 1 minute, like 'in 1 minute'.", "bad time")
    if minutes > MAX_FROM_NOW_MINUTES:
        return _refusal(
            "That is more than 7 days from now. Send a date and a time, like 'call mom 2028.06.02 at 5pm'.",
            "too far",
        )
    # Added in UTC: local clock arithmetic is wrong across a daylight saving change.
    fire_at = now_local.astimezone(timezone.utc).replace(second=0, microsecond=0) + timedelta(minutes=minutes)
    shown = fire_at.astimezone(now_local.tzinfo)
    return Plan(
        _confirm(rest or None, shown.date(), shown.hour, shown.minute, default_tz, Status.NORMALIZED),
        "set",
        fire_at_utc=fire_at,
        description=rest or text,
    )


def _clocks(result: ParsedTime) -> list[tuple[int, int, str, str]]:
    """Every (hour, minute, time zone, marker) a reading can mean: one, or
    two when am/pm is open ("5" is 05:00 or 17:00)."""
    marker = {TzPolicy.EXPLICIT_UTC: " UTC", TzPolicy.EXPLICIT_LOCAL: " LT"}.get(result.tz_policy, "")
    if result.status == Status.CLARIFY:
        return [(c.hour, c.minute, result.tz_name, marker) for c in result.candidates]
    return [(result.hour, result.minute, result.tz_name, marker)]


def _other_times(
    text: str, default_tz: str, found: tuple[tuple[int, int, str, str], ...] = ()
) -> list[ParsedTime]:
    """Clock times in a text, leaving out the ones already found, like the
    "5pm" in "call mom at 5pm and dad at 6pm". A plain number ("911",
    "13.54") counts only right after "at", "by" or "around", because alone
    it is more likely an amount. The same time written twice is one time."""
    words = text.split()
    seen = set(found)
    others = []
    i = 0
    while i < len(words):
        for n in range(min(_LONGEST_TIME_WORDS + 1, len(words) - i), 0, -1):
            run = " ".join(words[i:i + n]).strip(_PUNCTUATION)
            if not run or _AMOUNT_RE.fullmatch(run):
                continue
            result = parse_time(_strip_hours_suffix(run), default_tz=default_tz)
            if result.status != Status.REJECT:
                if not seen.issuperset(_clocks(result)):
                    others.append(result)
                    seen.update(_clocks(result))
                i += n - 1
                break
        i += 1
    return others


MAX_LINES = 10  # reminders in one message
_LINE_SPLIT_RE = re.compile(r"[;\n]+")


def plan_message(text: str, default_tz: str, now_utc: datetime) -> tuple[list[Plan], str]:
    """Read a whole message: (the reminders to store, the answer).

    One line is one reminder. A message with several lines, or parts with
    ";" between them, sets several. The word "and" never splits: "call mom
    and dad at 5pm" cannot be told from two tasks without guessing, and as
    one reminder it loses nothing.

    A line with no time in it shares the time of the lines that have one,
    if they all have the same. Either every line is clear and all are set,
    or nothing is set and the answer says which line to fix: half a
    message set would be sent again and come twice.

    A line the bot offered itself (it ends like "2026-12-14 at 1700") is
    always one reminder, as in plan_reminder."""
    parts = [part.strip() for part in _LINE_SPLIT_RE.split(text) if part.strip(_PUNCTUATION)]
    if len(parts) < 2 or _READY_LINE_END_RE.search(text.strip()):
        plan = plan_reminder(text, default_tz, now_utc)
        return ([plan] if plan.kind == "set" else []), plan.reply
    if len(parts) > MAX_LINES:
        return [], f"❌ That is {len(parts)} reminders in one message. Please send at most {MAX_LINES} at a time."
    plans = [plan_reminder(part, default_tz, now_utc) for part in parts]
    timed = [plan for plan in plans if plan.kind == "set"]
    moments = {(plan.fire_at_utc, plan.repeat) for plan in timed}
    # A line that is only a time ("tomorrow 9am" above a list of tasks) gives
    # its time to the lines below and is not a reminder itself.
    heading = [i for i, (part, plan) in enumerate(zip(parts, plans)) if plan.kind == "set" and plan.description == part]
    timeless = [i for i, plan in enumerate(plans) if "no time" in plan.reasons]
    drop = set(heading) if timeless and len(moments) == 1 else set()
    for i in timeless:
        part = parts[i].strip(_PUNCTUATION)
        if len(moments) == 1:
            if drop:
                # the first task takes the heading's answer, with its own text in it
                said = plans[min(drop)].reply.splitlines()[0].replace("Reminder", f"'{part}'", 1)
                plans[min(drop)] = None
                drop = set()
            else:
                said = f"✅ '{part}' at the same time"
            plans[i] = Plan(said, "set", fire_at_utc=timed[0].fire_at_utc, description=part, repeat=timed[0].repeat)
        elif moments:
            plans[i] = Plan(
                "❓ This line has no time, and the other lines have different times. Add a time to it.",
                "ask", reasons=("time",),
            )
    plans, parts = [p for p in plans if p is not None], [part for part, p in zip(parts, plans) if p is not None]
    unclear = [(i, plan) for i, plan in enumerate(plans) if plan.kind != "set"]
    if unclear:
        lines = ["I set nothing, because not every line is clear:"]
        for i, plan in unclear:
            lines.append(f"Line {i + 1} ('{parts[i][:60]}'):")
            lines.append(plan.reply)
        lines.append("")
        lines.append("Fix it and send the message again, or send the lines one by one.")
        return [], "\n".join(lines)
    if len(plans) == 1:  # a time line and one task: answered like a plain one-line message
        answer = [plans[0].reply.splitlines()[0]]
    else:
        answer = [f"{len(plans)} reminders set:"] + [plan.reply.splitlines()[0] for plan in plans]
    if any(plan.repeat for plan in plans):
        answer.append("/pending shows them, /cancel stops one." if len(plans) > 1 else "/pending shows it, /cancel stops it.")
    return plans, "\n".join(answer)


def also_at_that_time(texts: list[str]) -> str:
    """A note for the answer when the chat already has reminders at the
    time of a new one. It also shows a reminder that was sent twice by
    mistake."""
    if not texts:
        return ""
    if len(texts) == 1:
        return f"You already have '{texts[0][:_LIST_TEXT_LENGTH]}' at that time."
    names = ", ".join(f"'{text[:40]}'" for text in texts[:3])
    more = f" and {len(texts) - 3} more" if len(texts) > 3 else ""
    return f"You already have {len(texts)} reminders at that time: {names}{more}."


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


def _cut(text: str, start: int, end: int) -> str:
    """Remove text[start:end] and the commas around it. An "on" just before
    it goes too ("dentist on Friday"), but not before "tomorrow", "today",
    "tonight", "in ..." or "after ...": nobody writes "on tomorrow", so
    there the "on" belongs to the text ("turn the oven on tomorrow")."""
    before = text[:start]
    if not _ON_STAYS_BEFORE_RE.match(text, start):
        before = _ON_BEFORE_DATE_RE.sub("", before)
    before = before.rstrip(" ,")
    after = text[end:].lstrip(" ,")
    return f"{before} {after}".strip()


def _description(words: list[str]) -> str | None:
    """The reminder text. An "at" left at the end is dropped ("call mom at").
    An "on" at the end stays: it is part of "turn the oven on"."""
    kept = [w for w in words if w.strip(_PUNCTUATION)]
    while kept and kept[-1].lower() in ("at", "@"):
        kept.pop()
    return " ".join(kept).strip(_PUNCTUATION) or None


def _find_time(
    rest: str, default_tz: str, *, bare_digits_anywhere: bool
) -> tuple[str | None, ParsedTime | None]:
    """Find the clock time in what is left after the date was cut out.

    Tried in this order: right after the last "at"/"on", then at the start,
    then at the end, then any word in the middle that starts with a digit.
    The longest run of words that chrono_engine can read wins. Returns
    (description, None) when there is no time at all, and a REJECT result
    when a number after "at" is not a real time.

    bare_digits_anywhere=False (no date in the message): a plain number like
    "1500" or "3" counts as a time only at the start or after "at", because
    at the end or in the middle it is more likely an amount ("pay 1500").
    "13:00", "5pm" and "1548H" count anywhere."""
    words = rest.split()

    def parse(run: list[str], position_free: bool = True) -> ParsedTime:
        text = " ".join(run).strip(_PUNCTUATION)
        if not position_free and not bare_digits_anywhere and text.isdigit():
            return _NOT_A_TIME
        return parse_time(_strip_hours_suffix(text), default_tz=default_tz)

    for i in range(len(words) - 2, -1, -1):
        if words[i].lower() not in _TIME_INTRO_WORDS:
            continue
        keep = 1 if words[i].lower() == "on" else 0  # "turn the oven on 5pm": "on" is text
        for n in range(min(_LONGEST_TIME_WORDS, len(words) - i - 1), 0, -1):
            result = parse(words[i + 1:i + 1 + n])
            if result.status != Status.REJECT:
                return _description(words[:i + keep] + words[i + 1 + n:]), result
        if words[i + 1][0].isdigit():
            return _description(words[:i + keep] + words[i + 2:]), parse(words[i + 1:i + 2])

    for n in range(min(_LONGEST_TIME_WORDS, len(words)), 0, -1):
        result = parse(words[:n])
        if result.status != Status.REJECT:
            return _description(words[n:]), result
        result = parse(words[-n:], position_free=False)
        if result.status != Status.REJECT:
            return _description(words[:-n]), result

    for i, word in enumerate(words):
        if not word.strip(_PUNCTUATION)[:1].isdigit():
            continue
        for n in range(min(_LONGEST_TIME_WORDS, len(words) - i), 0, -1):
            result = parse(words[i:i + n], position_free=False)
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
    others: list[ParsedTime],
) -> Plan:
    """Join the date and time readings. One clear answer: set it. More
    than one, or something missing: ask, and list ready lines.
    others: more clock times found in the same message (see _other_times)."""
    today = now_local.date()
    questions: list[str] = []
    reasons: list[str] = []

    if time_result is not None and time_result.status == Status.REJECT:
        return _refusal(time_result.message, "bad time")
    clocks: list[tuple[int, int, str, str]] = []
    if others:
        clocks = sorted({clock for result in (time_result, *others) for clock in _clocks(result)})
        times = [(hour, minute) for hour, minute, _, _ in clocks]
        shown = ", ".join(f"{hour:02d}:{minute:02d}{marker}" for hour, minute, _, marker in clocks)
        questions.append(
            f"I found more than one time in that ({shown}). One reminder has one time. "
            "For more reminders, put each on its own line."
        )
        reasons.append("two times")
    elif time_result is not None and time_result.status == Status.CLARIFY:
        times = [(c.hour, c.minute) for c in time_result.candidates]
        questions.append(f"'{time_result.raw_input}' could be {times[0][0]:02d}:{times[0][1]:02d} or "
                         f"{times[1][0]:02d}:{times[1][1]:02d}.")
        reasons.append("am/pm")
    elif time_result is not None:
        times = [(time_result.hour, time_result.minute)]
    elif vague is not None:
        times = _vague_times(vague, default_tz)
        if not times:
            return _refusal(
                f"I didn't get the time in '{vague.group(0).strip(_PUNCTUATION)}'. Send an exact time, like 13:00.",
                "bad time",
            )
        questions.append(f"'{vague.group(0).strip(_PUNCTUATION)}' is not an exact time.")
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
    elif vague is not None and (vague.group("tonight") or (vague.groupdict().get("which") or "").lower() == "this"):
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
    for hour, minute, zone, mark in clocks or [(hour, minute, tz_name, marker) for hour, minute in times]:
        for day in dates or [_next_date_for(hour, minute, now_local)]:
            pairs.append((day, hour, minute, zone, mark))

    if not questions and len(pairs) == 1:
        day, hour, minute = pairs[0][:3]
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
    for day, hour, minute, zone, mark in pairs:
        lines.extend(_ready_lines(description, day, hour, minute, zone, mark, now_local, questions, reasons))
    if not lines and "time" not in reasons and "exact time" not in reasons:
        return _refusal("That time has already passed. Send a later date or time.", "past")
    time_was_open = "time" in reasons or "exact time" in reasons
    reply = _question(questions, lines, time_was_open, bool(others))
    return Plan(reply, "ask", reasons=tuple(dict.fromkeys(reasons)))


def _vague_times(vague: re.Match, default_tz: str) -> list[tuple[int, int]]:
    """The time(s) to offer for a vague time. "after 1pm" offers 13:00;
    "after 5" offers both 05:00 and 17:00; a word period offers its time."""
    if vague.groupdict().get("time"):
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


def _question(questions: list[str], lines: list[str], time_was_open: bool, two_times: bool = False) -> str:
    text = "❓ " + " ".join(dict.fromkeys(questions))
    if not lines:
        return text + " That one has already passed, so send it again with a later time."
    intro = "Send this" if len(lines) == 1 else "Send one of these"
    if two_times:
        intro = "Or keep it as one reminder: send " + intro[5:]
    intro += ", or change the time:" if time_was_open else ":"
    return "\n".join([f"{text} {intro}"] + [f"  • {line}" for line in lines])


def _confirm(description, day, hour, minute, tz_name, status) -> str:
    label = f"'{description}'" if description else "Reminder"
    when = f"{label} on {format_date(day)} at {hour:02d}:{minute:02d}"
    if status == Status.WARN:
        return f"⚠️ {when}. No timezone given, so I used {zone_label(tz_name)}. Add 'LT' or a timezone if that's wrong."
    return f"✅ {when} ({zone_label(tz_name)})"


async def command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.effective_message.reply_text(command_reply(update.effective_message.text or ""))


async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    plan = plan_reminder(update.effective_message.text or "", context.bot_data["default_tz"], datetime.now(timezone.utc))
    await update.effective_message.reply_text(plan.reply)


async def text_only(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.effective_message.reply_text(TEXT_ONLY_TEXT)


async def edited(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.effective_message.reply_text(EDITED_TEXT)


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
    # The first handler that fits takes the message. A photo, voice message
    # or sticker and an edited message are answered only in a private chat,
    # so the bot does not talk into a group about every picture.
    new = filters.UpdateType.MESSAGE
    private = filters.ChatType.PRIVATE
    application.add_handler(MessageHandler(filters.UpdateType.EDITED_MESSAGE & private, edited))
    application.add_handler(MessageHandler(new & filters.COMMAND, command))
    application.add_handler(MessageHandler(new & filters.TEXT, handle_message))
    application.add_handler(MessageHandler(new & private, text_only))
    return application


def main() -> None:
    app = build_application()
    logger.info("chronobot starting (long-polling)...")
    app.run_polling()


if __name__ == "__main__":
    main()
