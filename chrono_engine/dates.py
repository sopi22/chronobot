"""Deterministic date reader: finds one date in a message, never a guess.

Same spirit as parser.py, but for the day instead of the clock time. It
takes `today` as a parameter (the caller passes today's date in the user's
time zone), so the same text always gives the same answer in tests.

What it reads:
  - exact dates: "2028.06.02", "2028-06-02", "June 2, 2028", "2 June 2028",
    "Jun 2", "June 2nd", "2nd of June", "2/6/2028", "02/06", "14DEC26",
    "14-Dec-2026", "Dec. 14th, '26", "2026-Dec-14", "the fourteenth of
    December", "December the twenty-first"
  - "the 14th" or "the fourteenth" alone: a day of this month
  - "fourteen December", "December fourteen": day words one to thirty-one,
    only right next to a month name (never next to "may")
  - relative dates: "today", "tomorrow", "day after tomorrow", "in 3 days",
    "after 172 days", "4 days from now", "3 weeks from today", "2 days later",
    "2 weeks and 3 days from now", "in 1 year, 2 months and 5 days",
    "in a week", "next week", "next month", "next year"
  - day names: "Monday", "this Friday", "next Monday", "Mon", "Fri"

Rules I decided (the tests in tests/examples.txt check every one):
  - "Monday" (or "on Monday"): the next Monday after today. Said on a
    Monday it asks: today, or the Monday a week later?
  - "this Monday": the coming Monday, and today counts.
  - "next Monday": people mean two different things, so it asks: the
    coming Monday, or the one a week after? Said on a Monday it can only
    mean 7 days later, so it does not ask.
  - "next week": asks between the Monday that starts next week and the
    same weekday one week from today. "next month" asks between the 1st of
    next month and the same day one month from today. "next year" asks
    between 1 January and the same day one year from today. If the two
    answers are the same day, there is nothing to ask.
  - "in 1 month" from 31 January: February has no 31st, so it asks and
    offers the last day of February. Same for "in 1 year" from 29 February.
  - "June 2" with no year: this year. If June 2 has already passed this
    year, it asks and offers next year.
  - A 4-digit number from 2000 to 2099 right after a day and a month name
    is the year ("2 June 2030"). Write "June 2 at 2030" for a clock time.
  - "2/6/2028" or "02/06": when both numbers are 12 or under, it asks
    which one is the day. "13/6" has only one reading.
  - Two digits after a month name are the year when they touch it or come
    after -, / or . ("14DEC26", "14-Dec-26"), or after an apostrophe
    ("'26"). After a plain space they are only a year from 24 up, because
    "Dec 14 12" could be 12 o'clock.
  - "the 14th" when the 14th has passed this month (or this month has no
    31st): it asks and offers the next month that has that day.
  - A month name with one letter missing, doubled or swapped ("decmber",
    "deccember", "decmeber") is never read silently: it asks "did you mean
    14 December?" with a ready line. Only slips of 4+ letters that point at
    one month count.
  - Words that only look like a month ("Dez", "Dezember", "Juni") are
    never read as a date. The bot asks instead (see unread_date_part).
  - The short day names "sat" and "sun" are also everyday words, so they
    only count after "on", "this" or "next".
  - Dates more than 100 years ahead are refused.

Standard library only, like the rest of chrono_engine.
"""
from __future__ import annotations

import calendar
import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import NamedTuple

from .canonical import Status

MAX_YEARS_AHEAD = 100
UNREADABLE = "I didn't get the date. Try 2028.06.02."

_MONTH_NAMES = (
    "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December",
)
_DAY_NAMES = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
_NUMBER_WORDS = {
    "a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
    "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12,
}

_SMALL_ORDINALS = (
    "first", "second", "third", "fourth", "fifth", "sixth", "seventh", "eighth", "ninth", "tenth",
    "eleventh", "twelfth", "thirteenth", "fourteenth", "fifteenth", "sixteenth", "seventeenth",
    "eighteenth", "nineteenth", "twentieth",
)
_ORDINAL_WORDS = {word: i for i, word in enumerate(_SMALL_ORDINALS, start=1)}
_ORDINAL_WORDS.update({f"twenty-{word}": 20 + i for i, word in enumerate(_SMALL_ORDINALS[:9], start=1)})
_ORDINAL_WORDS.update({"thirtieth": 30, "thirty-first": 31})


_SMALL_CARDINALS = (
    "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve",
    "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen", "twenty",
)
# Day words like "fourteen" are only read right next to a month name.
_CARDINAL_WORDS = {word: i for i, word in enumerate(_SMALL_CARDINALS, start=1)}
_CARDINAL_WORDS.update({f"twenty-{word}": 20 + i for i, word in enumerate(_SMALL_CARDINALS[:9], start=1)})
_CARDINAL_WORDS.update({"thirty": 30, "thirty-one": 31})
# "twenty first", "twenty-first" and "twentyfirst" all look up as "twentyfirst".
_DAY_WORD_NUMBERS = {
    word.replace("-", ""): n for table in (_ORDINAL_WORDS, _CARDINAL_WORDS) for word, n in table.items()
}


def _day_word_number(text: str) -> int:
    return _DAY_WORD_NUMBERS[re.sub(r"[- ]+", "", text.lower())]


# Month words that are really English words, so they are never treated as
# a misspelled or look-alike month.
_ENGLISH_WORDS = frozenset({
    "arch", "mach", "marc", "aril", "marco", "marcy", "junk", "jung", "juno",
    "jab", "jag", "jam", "jar", "jaw", "jay", "fed", "fee", "few", "fez", "fen", "mad", "man", "map", "mat",
    "max", "maw", "mac", "ape", "apt", "jug", "jut", "auk", "sea", "see", "set", "sew", "sex",
    "nod", "nor", "not", "now", "nob", "den", "dew", "deb", "app", "sec", "aux", "def", "non", "mag", "mam",
    "marsh", "match", "larch", "parch",
})
_REAL_MONTH_WORDS = frozenset(
    {name.lower() for name in _MONTH_NAMES} | {name[:3].lower() for name in _MONTH_NAMES} | {"sept"}
)


def _misspellings() -> dict[str, int]:
    """Common slips in a full month name: one letter missing, doubled, or
    two letters swapped ("decmber", "deccember", "decmeber"). Only kept
    when 4 letters or longer and pointing at exactly one month."""
    seen: dict[str, set[int]] = {}
    for number, name in enumerate(_MONTH_NAMES, start=1):
        w = name.lower()
        variants = {w[:i] + w[i + 1:] for i in range(len(w))}
        variants |= {w[:i] + w[i] + w[i:] for i in range(len(w))}
        variants |= {w[:i] + w[i + 1] + w[i] + w[i + 2:] for i in range(len(w) - 1)}
        for variant in variants:
            seen.setdefault(variant, set()).add(number)
    return {
        v: months.pop() for v, months in seen.items()
        if len(v) >= 4 and len(months) == 1 and v not in _REAL_MONTH_WORDS and v not in _ENGLISH_WORDS
    }


_TYPOS = _misspellings()
_LETTERS = "abcdefghijklmnopqrstuvwxyz"
# Words that look like a month: real ones, the slips above, a month word
# with its last letter changed ("Dez", "Juni", "Mai"), and a full month
# name of 5+ letters with any one letter changed ("Dezember", "Oktober").
# Next to a day number in text the bot could not read, they mean "ask, do
# not guess". They are never read as a date.
_MONTH_LIKE = (
    _REAL_MONTH_WORDS
    | set(_TYPOS)
    | {w[:-1] + c for w in _REAL_MONTH_WORDS for c in _LETTERS}
    | {
        w[:i] + c + w[i + 1:]
        for w in (name.lower() for name in _MONTH_NAMES if len(name) >= 5)
        for i in range(len(w))
        for c in _LETTERS
    }
) - _ENGLISH_WORDS


class DateChoice(NamedTuple):
    """One concrete date offered back to the user when the bot asks."""

    label: str
    date: date


@dataclass(frozen=True)
class ParsedDate:
    """Result for one date expression. Check `status` first.

    NORMALIZED: `date` is the one answer.
    CLARIFY:    ask the user; `candidates` holds the dates to offer.
    REJECT:     `message` says what is wrong and what to send instead.
    `reason` is a short tag (for example "day/month order"), used by the
    example sentences in tests/examples.txt.
    """

    status: Status
    date: date | None = None
    candidates: tuple[DateChoice, ...] = field(default_factory=tuple)
    message: str = ""
    reason: str = ""


@dataclass(frozen=True)
class DateMatch:
    """Where the date expression sits in the text, and what it means."""

    start: int
    end: int
    parsed: ParsedDate


def format_date(d: date) -> str:
    """'Fri 2 Jun 2028'. Written by hand so it never depends on the computer's language setting."""
    return f"{_DAY_NAMES[d.weekday()][:3]} {d.day} {_MONTH_NAMES[d.month - 1][:3]} {d.year}"


def _long(d: date) -> str:
    return f"{d.day} {_MONTH_NAMES[d.month - 1]} {d.year}"


def _ok(d: date) -> ParsedDate:
    return ParsedDate(Status.NORMALIZED, date=d)


def _ask(message: str, reason: str, *choices: DateChoice) -> ParsedDate:
    return ParsedDate(Status.CLARIFY, candidates=choices, message=message, reason=reason)


def _refuse(message: str, reason: str) -> ParsedDate:
    return ParsedDate(Status.REJECT, message=message, reason=reason)


_TOO_FAR = _refuse(f"That date is too far away. I can set reminders up to {MAX_YEARS_AHEAD} years ahead.", "too far")
_PAST = "That date has already passed. Send a date from today on."


def _last_day(year: int, month: int) -> int:
    return calendar.monthrange(year, month)[1]


def _add_months(start: date, months: int) -> tuple[int, int]:
    total = start.year * 12 + (start.month - 1) + months
    return total // 12, total % 12 + 1


def _no_such_date(day: int, month: int, year: int | None) -> ParsedDate:
    name = _MONTH_NAMES[month - 1]
    if year is None:
        return _refuse(f"{day} {name} does not exist. Check the day.", "no such date")
    message = f"{day} {name} {year} does not exist."
    if month == 2 and day == 29:
        message += f" {year} is not a leap year."
    return _refuse(message + " Check the day.", "no such date")


# ---- the patterns (compiled once, here) ----

_MON = (
    r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?"
    r"|sep(?:t(?:ember)?|tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)(?![a-z])\.?"
)
_WD_LONG = (
    r"mon(?:day)?|tue(?:s(?:day)?)?|wed(?:nesday)?|thu(?:r(?:s(?:day)?)?)?|fri(?:day)?"
    r"|saturday|sunday"
)
_WD_ANY = _WD_LONG + r"|sat|sun"
_NUMBER = r"(?:\d{1,6}|" + "|".join(_NUMBER_WORDS) + r")"
_AMOUNT = rf"{_NUMBER}\s+(?:day|week|month|year)s?\b"
# One or more amounts: "3 days", "2 weeks and 3 days", "1 year, 2 months and 5 days".
_DURATION = rf"(?P<dur>{_AMOUNT}(?:\s*(?:,\s*(?:and\s+)?|\s+and\s+){_AMOUNT})*)"
# A number that is part of a date must not touch other digits, dots,
# slashes or colons: this keeps clock times like "13.54" or "1548H" out.
_START = r"(?<![\w./:-])"
_END_NUM = r"(?![\w/:-]|\.\d)"
_END = r"(?!\w|[:.]\d)"
_WD_PREFIX = rf"(?:(?P<wd>{_WD_ANY})\b\.?,?\s+)?"
_ORDINAL = "(?:" + "|".join(
    w.replace("-", "[- ]?") for w in sorted(_ORDINAL_WORDS, key=len, reverse=True)
) + ")"
# "14", "14th", "14 th", "fourteenth", "twenty-first"
_DAY = rf"(?:(?P<d>\d{{1,2}})(?:\s?(?:st|nd|rd|th))?|(?P<dw>{_ORDINAL}))"
_SEP = r"\s*[-/.]?\s*"  # space, -, / or . (or nothing: "14DEC26")
# The year after a month name: "2026", "'26", "-26", "26" stuck to the month
# ("14DEC26"), or " 26" with a space. With a space, a 2-digit number is only
# a year from 24 up, because "Dec 14 12" could be 12 o'clock.
_YEAR_TAIL = (
    r",?\s*'\s*(?P<ya>\d{2})|,?\s*[-/.]?\s*(?P<yb>20\d{2})|\s*[-/.]\s*(?P<yc>\d{2})|,?\s+(?P<ye>2[4-9]|[3-9]\d)"
)
_YEAR_AFTER_DAY = rf"(?:{_YEAR_TAIL})?"
_YEAR_AFTER_MONTH = rf"(?:{_YEAR_TAIL}|(?P<yd>\d{{2}}))?"

_ISO_RE = re.compile(
    rf"{_START}{_WD_PREFIX}(?P<y>\d{{4}})(?P<s>[./-])(?P<m>\d{{1,2}})(?P=s)(?P<d>\d{{1,2}}){_END_NUM}",
    re.IGNORECASE,
)
_NUMERIC_YEAR_RE = re.compile(
    rf"{_START}{_WD_PREFIX}(?P<a>\d{{1,2}})(?P<s>[./-])(?P<b>\d{{1,2}})(?P=s)(?P<y>\d{{4}}){_END_NUM}",
    re.IGNORECASE,
)
_NUMERIC_RE = re.compile(rf"{_START}(?P<a>\d{{1,2}})/(?P<b>\d{{1,2}}){_END_NUM}")


def _month_patterns(month: str) -> tuple[re.Pattern, re.Pattern, re.Pattern]:
    """Day-month, month-day and year-month-day patterns for one set of month words."""
    day_month = re.compile(
        rf"{_START}{_WD_PREFIX}(?:the\s+)?{_DAY}(?:\s+of\s+|{_SEP})(?P<mon>{month}){_YEAR_AFTER_MONTH}{_END}",
        re.IGNORECASE,
    )
    month_day = re.compile(
        rf"(?<![a-z]){_WD_PREFIX}(?P<mon>{month}){_SEP}(?:the\s+)?{_DAY}{_YEAR_AFTER_DAY}{_END}", re.IGNORECASE
    )
    year_month_day = re.compile(
        rf"{_START}(?P<yb>20\d{{2}}){_SEP}(?P<mon>{month}){_SEP}{_DAY}{_END}", re.IGNORECASE
    )
    return day_month, month_day, year_month_day


_DAY_MONTH_RE, _MONTH_DAY_RE, _YEAR_MONTH_DAY_RE = _month_patterns(_MON)
_TYPO_MON = "(?:" + "|".join(sorted(_TYPOS, key=len, reverse=True)) + r")(?![a-z])\.?"
_TYPO_DAY_MONTH_RE, _TYPO_MONTH_DAY_RE, _TYPO_YEAR_MONTH_DAY_RE = _month_patterns(_TYPO_MON)
_CARDINAL = "(?:" + "|".join(
    w.replace("-", "[- ]?") for w in sorted(_CARDINAL_WORDS, key=len, reverse=True)
) + ")"
# "fourteen December", "December fourteen". Not with "may": "no one may enter".
_MON_NOT_MAY = _MON.replace("|may|", "|")
_CARDINAL_DAY_MONTH_RE = re.compile(
    rf"{_START}{_WD_PREFIX}(?P<dc>{_CARDINAL})(?:\s+of)?\s+(?P<mon>{_MON_NOT_MAY}){_YEAR_AFTER_MONTH}{_END}",
    re.IGNORECASE,
)
_CARDINAL_MONTH_DAY_RE = re.compile(
    rf"(?<![a-z]){_WD_PREFIX}(?P<mon>{_MON_NOT_MAY})\s+(?:the\s+)?(?P<dc>{_CARDINAL}){_YEAR_AFTER_DAY}{_END}",
    re.IGNORECASE,
)
_MONTH_NAME_PATTERNS = (
    _DAY_MONTH_RE, _MONTH_DAY_RE, _YEAR_MONTH_DAY_RE, _CARDINAL_DAY_MONTH_RE, _CARDINAL_MONTH_DAY_RE
)
# "the 14th", "the fourteenth": a day of this month.
_THE_DAY_RE = re.compile(
    rf"\bthe\s+(?:(?P<d>\d{{1,2}})\s?(?:st|nd|rd|th)|(?P<dw>{_ORDINAL})){_END}", re.IGNORECASE
)
_IN_RE = re.compile(rf"\b(?:in|after)\s+{_DURATION}", re.IGNORECASE)
_FROM_RE = re.compile(rf"\b{_DURATION}\s+(?:from\s+(?:now|today)|later)\b", re.IGNORECASE)
_AMOUNT_PART_RE = re.compile(rf"(?P<n>{_NUMBER})\s+(?P<unit>day|week|month|year)", re.IGNORECASE)

# The safety net (see unread_date_part below). A plural unit word right next
# to the date is suspect too. The singular words are left alone, because
# "new year" or "leap day" are normal text.
_AMOUNT_RE = re.compile(rf"\b{_AMOUNT}", re.IGNORECASE)
UNIT_WORDS = frozenset({"days", "weeks", "months", "years"})
_DAYISH = rf"(?:\d{{1,2}}(?:\s?(?:st|nd|rd|th))?|{_ORDINAL})"
# A date word that is never normal text: "fourteenth", "the 14th", "the first",
# "December". (May, March, June, April and August are also names or verbs,
# and "first", "second", "third" are everyday words, so those need more.)
_LONE_DATE_WORD_RE = re.compile(
    rf"\bthe\s+(?:\d{{1,2}}\s?(?:st|nd|rd|th)|{_ORDINAL})(?![a-z0-9])"
    r"|(?<![\w.:/-])\d{1,2}\s?(?:st|nd|rd|th)\s+of\b"
    rf"|\b(?!(?:first|second|third)\b){_ORDINAL}(?![a-z])"
    r"|\b(?:january|february|july|september|october|november|december)\b"
    r"|(?<!\w)'\d{2}(?!\d)",
    re.IGNORECASE,
)
_DAY_THEN_WORD_RE = re.compile(
    rf"(?<![\w.:/-]){_DAYISH}{_SEP}(?:of\s+)?(?P<word>[a-z]{{3,10}})(?![a-z])", re.IGNORECASE
)
# Day, any word, year (or word, day, year): "14 Xyz 2026" is a date the
# bot could not read, whatever the word is.
_DAY_WORD_YEAR_RE = re.compile(
    rf"(?<![\w.:/-]){_DAYISH}{_SEP}[a-z]{{3,10}}\.?{_SEP},?\s*(?:20\d{{2}}|'\d{{2}})(?!\d)"
    rf"|(?<![a-z])[a-z]{{3,10}}\.?{_SEP}{_DAYISH},?{_SEP}(?:20\d{{2}}|'\d{{2}})(?!\d)",
    re.IGNORECASE,
)
_WORD_THEN_DAY_RE = re.compile(
    rf"(?<![a-z])(?P<word>[a-z]{{3,10}})\.?{_SEP}(?:the\s+)?(?:\d{{1,2}}(?![\d:.]\d|\d)|{_ORDINAL})(?![a-z])",
    re.IGNORECASE,
)


def looks_like_month(word: str) -> bool:
    """True for a month name, a slip in one, or a look-alike ("Dez")."""
    return word.lower().rstrip(".") in _MONTH_LIKE


def unread_date_part(text: str) -> str | None:
    """Safety net for the bot. `text` is the message with the date (if one
    was read) cut out. Returns the part that still looks like a date, so
    the bot asks instead of setting a reminder on the wrong day:
    "172 days", "fourteenth", "the 14th", "December", "'26", or a day number
    next to a month-like word ("14 Dez", "decmbr 14")."""
    for pattern in (_AMOUNT_RE, _LONE_DATE_WORD_RE, _DAY_WORD_YEAR_RE):
        found = pattern.search(text)
        if found is not None:
            return found.group(0).strip()
    for pattern in (_DAY_THEN_WORD_RE, _WORD_THEN_DAY_RE):
        for found in pattern.finditer(text):
            if found.group("word").lower() in _MONTH_LIKE:
                return found.group(0).strip()
    return None
_DAY_AFTER_RE = re.compile(r"\b(?:the\s+)?day\s+after\s+tomorrow\b", re.IGNORECASE)
_TODAY_RE = re.compile(r"\b(?P<word>today|tomorrow|yesterday)\b", re.IGNORECASE)
_NEXT_UNIT_RE = re.compile(r"\bnext\s+(?P<unit>week|month|year)\b", re.IGNORECASE)
_WEEKDAY_RE = re.compile(rf"\b(?:(?P<mod>this|next|on)\s+)?(?P<wd>{_WD_LONG})\b\.?", re.IGNORECASE)
_SHORT_WEEKEND_RE = re.compile(r"\b(?P<mod>this|next|on)\s+(?P<wd>sat|sun)\b\.?", re.IGNORECASE)

# Looks like a date, but none of the patterns above could read it.
_DATE_LIKE_RE = re.compile(
    rf"{_START}\d{{1,4}}[./-]\d{{1,2}}[./-]\d{{1,4}}"
    rf"|\b{_MON}\s*\d(?!\d?\s*[ap]\.?m\b)"
    rf"|{_START}\d{{1,2}}(?:st|nd|rd|th)?\s+(?:of\s+)?{_MON}",
    re.IGNORECASE,
)


_MONTH_BY_PREFIX = {name[:3].lower(): i + 1 for i, name in enumerate(_MONTH_NAMES)}
_WEEKDAY_BY_PREFIX = {name[:3].lower(): i for i, name in enumerate(_DAY_NAMES)}


def _month_number(text: str) -> int:
    return _MONTH_BY_PREFIX[text[:3].lower()]


def _weekday_number(text: str) -> int:
    return _WEEKDAY_BY_PREFIX[text[:3].lower()]


def _number(text: str) -> int:
    word = text.lower()
    return _NUMBER_WORDS[word] if word in _NUMBER_WORDS else int(word)


# ---- turning a match into a date ----

def _exact(m: re.Match, today: date, day: int, month: int, year: int | None) -> ParsedDate:
    """One day/month(/year) reading. Checks it exists, is not past, and
    matches a day name if one was given."""
    if not 1 <= month <= 12 or day < 1 or (year is not None and year < 1):
        return _refuse(UNREADABLE, "unreadable date")
    if year is not None:
        if day > _last_day(year, month):
            return _no_such_date(day, month, year)
        result = date(year, month, day)
        if result < today:
            message = _PAST
            if m.re in _MONTH_NAME_PATTERNS and year % 100 < 60:
                message += f" If {year} was a time, write it as {year // 100:02d}:{year % 100:02d}."
            return _refuse(message, "past")
    else:
        if day > _last_day(2000, month):  # 2000 was a leap year, so 29 February passes here
            return _no_such_date(day, month, None)
        if day <= _last_day(today.year, month) and date(today.year, month, day) >= today:
            result = date(today.year, month, day)
        else:
            later = next(y for y in range(today.year + 1, today.year + 9) if day <= _last_day(y, month))
            result = date(later, month, day)
            text = m.group(0).strip()
            return _check_weekday(m, result, _ask(
                f"'{text}' has already passed this year. Did you mean {format_date(result)}?",
                "next year",
                DateChoice("next year", result),
            ))
    return _check_weekday(m, result, _ok(result))


def _check_weekday(m: re.Match, result: date, parsed: ParsedDate) -> ParsedDate:
    named = m.groupdict().get("wd")
    if named and _weekday_number(named) != result.weekday():
        return _refuse(
            f"{_long(result)} is a {_DAY_NAMES[result.weekday()]}, not a {_DAY_NAMES[_weekday_number(named)]}. "
            "Check the date.",
            "wrong day name",
        )
    return parsed


def _iso(m: re.Match, today: date) -> ParsedDate:
    return _exact(m, today, int(m.group("d")), int(m.group("m")), int(m.group("y")))


def _day_of(m: re.Match) -> int:
    groups = m.groupdict()
    if groups.get("d"):
        return int(groups["d"])
    return _day_word_number(groups.get("dw") or groups["dc"])


def _year_of(m: re.Match) -> int | None:
    groups = m.groupdict()
    for name in ("ya", "yb", "yc", "yd", "ye"):
        if groups.get(name):
            year = int(groups[name])
            return year if year >= 100 else 2000 + year
    return None


def _month_name(m: re.Match, today: date) -> ParsedDate:
    return _exact(m, today, _day_of(m), _month_number(m.group("mon")), _year_of(m))


def _misspelled(m: re.Match, today: date) -> ParsedDate:
    """'14 decmber': ask, offering the date it most likely means."""
    word = m.group("mon").rstrip(".").lower()
    month = _TYPOS[word]
    parsed = _exact(m, today, _day_of(m), month, _year_of(m))
    if parsed.status == Status.REJECT:
        return parsed
    meant = parsed.date or parsed.candidates[0].date
    return _ask(
        f"'{m.group('mon')}' looks like a spelling slip. Did you mean {format_date(meant)}?",
        "misspelled month",
        DateChoice(_MONTH_NAMES[month - 1], meant),
    )


def _the_day(m: re.Match, today: date) -> ParsedDate:
    """'the 14th': this month. If that day has passed, or this month does
    not have it, ask and offer the next month that has it."""
    day = _day_of(m)
    if not 1 <= day <= 31:
        return _refuse(UNREADABLE, "unreadable date")
    if day <= _last_day(today.year, today.month) and day >= today.day:
        return _ok(date(today.year, today.month, day))
    year, month = today.year, today.month
    while True:
        year, month = _add_months(date(year, month, 1), 1)
        if day <= _last_day(year, month):
            break
    result = date(year, month, day)
    return _ask(
        f"'{m.group(0).strip()}' of this month has passed or does not exist. Did you mean {format_date(result)}?",
        "next month",
        DateChoice("next month", result),
    )


def _numeric(m: re.Match, today: date) -> ParsedDate:
    """'2/6/2028' or '02/06': day first or month first? Ask when both work."""
    a, b = int(m.group("a")), int(m.group("b"))
    year = int(m.group("y")) if "y" in m.groupdict() else None
    readings = [(a, b)] if a == b else [(a, b), (b, a)]  # (day, month)
    results = [_exact(m, today, day, month, year) for day, month in readings if 1 <= month <= 12]
    if not results:
        return _refuse(UNREADABLE, "unreadable date")
    usable = [r for r in results if r.status != Status.REJECT]
    if not usable:
        return results[0]
    if len(usable) == 1:
        return usable[0]
    first, second = (r.date or r.candidates[0].date for r in usable)
    return _ask(
        f"'{m.group(0).strip()}' could be {_long(first)} or {_long(second)}.",
        "day/month order",
        DateChoice("day first", first),
        DateChoice("month first", second),
    )


def _relative(m: re.Match, today: date) -> ParsedDate:
    """"in 3 days", "after 2 months", "2 weeks and 3 days from now",
    "1 year, 2 months and 5 days later". Months and years are added first,
    then weeks and days."""
    months = days = 0
    for part in _AMOUNT_PART_RE.finditer(m.group("dur")):
        n = _number(part.group("n"))
        unit = part.group("unit").lower()
        if unit in ("day", "week"):
            days += n * (7 if unit == "week" else 1)
        else:
            months += n * (12 if unit == "year" else 1)
    limit = date(today.year + MAX_YEARS_AHEAD, 12, 31)
    if months > MAX_YEARS_AHEAD * 12 or days > (limit - today).days:
        return _TOO_FAR
    year, month = _add_months(today, months)
    last = _last_day(year, month)
    if today.day <= last:
        start = date(year, month, today.day)
        if (limit - start).days < days:
            return _TOO_FAR
        return _ok(start + timedelta(days=days))
    closest = date(year, month, last) + timedelta(days=days)
    return _ask(
        f"'{m.group(0).strip()}' lands on {today.day} {_MONTH_NAMES[month - 1]} {year}, which does not exist. "
        f"The closest is {_long_or_last(month, days)}, {format_date(closest)}.",
        "month end",
        DateChoice("last day of the month", closest),
    )


def _long_or_last(month: int, days: int) -> str:
    last = f"the last day of {_MONTH_NAMES[month - 1]}"
    return last if not days else f"{last} plus {days} day{'s' if days != 1 else ''}"


def _day_after_tomorrow(m: re.Match, today: date) -> ParsedDate:
    return _ok(today + timedelta(days=2))


def _today_word(m: re.Match, today: date) -> ParsedDate:
    word = m.group("word").lower()
    if word == "yesterday":
        return _refuse(_PAST, "past")
    return _ok(today if word == "today" else today + timedelta(days=1))


def _next_unit(m: re.Match, today: date) -> ParsedDate:
    unit = m.group("unit").lower()
    if unit == "week":
        start = today + timedelta(days=7 - today.weekday())
        same = today + timedelta(days=7)
    elif unit == "month":
        year, month = _add_months(today, 1)
        start = date(year, month, 1)
        same = date(year, month, min(today.day, _last_day(year, month)))
    else:
        start = date(today.year + 1, 1, 1)
        same = date(today.year + 1, today.month, min(today.day, _last_day(today.year + 1, today.month)))
    if start == same:
        return _ok(start)
    return _ask(
        f"'next {unit}' could be the start of next {unit}, {format_date(start)}, "
        f"or one {unit} from today, {format_date(same)}.",
        "start or same day",
        DateChoice(f"start of next {unit}", start),
        DateChoice(f"one {unit} from today", same),
    )


def _weekday(m: re.Match, today: date) -> ParsedDate:
    target = _weekday_number(m.group("wd"))
    mod = (m.group("mod") or "").lower()
    ahead = (target - today.weekday()) % 7
    coming = today + timedelta(days=ahead)
    name = _DAY_NAMES[target]
    if mod == "this":
        return _ok(coming)
    if mod == "next":
        if ahead == 0:
            return _ok(today + timedelta(days=7))
        later = coming + timedelta(days=7)
        return _ask(
            f"'next {name}' could be the coming {name}, {format_date(coming)}, "
            f"or the one after, {format_date(later)}.",
            "which day",
            DateChoice(f"coming {name}", coming),
            DateChoice(f"{name} after that", later),
        )
    if ahead == 0:
        later = today + timedelta(days=7)
        return _ask(
            f"'{name}' could be today or {format_date(later)}.",
            "which day",
            DateChoice("today", today),
            DateChoice(f"next {name}", later),
        )
    return _ok(coming)


_CATALOGUE = (
    (_ISO_RE, _iso),
    (_NUMERIC_YEAR_RE, _numeric),
    (_NUMERIC_RE, _numeric),
    (_MONTH_DAY_RE, _month_name),
    (_DAY_MONTH_RE, _month_name),
    (_YEAR_MONTH_DAY_RE, _month_name),
    (_TYPO_MONTH_DAY_RE, _misspelled),
    (_TYPO_DAY_MONTH_RE, _misspelled),
    (_TYPO_YEAR_MONTH_DAY_RE, _misspelled),
    (_THE_DAY_RE, _the_day),
    (_CARDINAL_DAY_MONTH_RE, _month_name),
    (_CARDINAL_MONTH_DAY_RE, _month_name),
    (_IN_RE, _relative),
    (_FROM_RE, _relative),
    (_DAY_AFTER_RE, _day_after_tomorrow),
    (_TODAY_RE, _today_word),
    (_NEXT_UNIT_RE, _next_unit),
    (_WEEKDAY_RE, _weekday),
    (_SHORT_WEEKEND_RE, _weekday),
)


def find_date(text: str, today: date) -> DateMatch | None:
    """Find the one date expression in `text`. The longest match wins (so
    "day after tomorrow" beats "tomorrow"). Returns None when the text has
    no date at all, and a REJECT match when it has two dates or something
    that looks like a date but cannot be read."""
    found = [(m, handler) for pattern, handler in _CATALOGUE for m in pattern.finditer(text)]
    if not found:
        like = _DATE_LIKE_RE.search(text)
        if like is None:
            return None
        return DateMatch(like.start(), like.end(), _refuse(UNREADABLE, "unreadable date"))

    best, handler = max(found, key=lambda pair: (pair[0].end() - pair[0].start(), -pair[0].start()))
    if any(m.end() <= best.start() or m.start() >= best.end() for m, _ in found):
        return DateMatch(
            best.start(),
            best.end(),
            _refuse("I found more than one date. Send one date per reminder.", "two dates"),
        )

    parsed = handler(best, today)
    limit = date(today.year + MAX_YEARS_AHEAD, 12, 31)
    dates = [parsed.date] if parsed.date else [c.date for c in parsed.candidates]
    if dates and max(dates) > limit:
        parsed = _TOO_FAR
    return DateMatch(best.start(), best.end(), parsed)
