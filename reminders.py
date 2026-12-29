"""Reminder persistence on Upstash Redis's REST API.

A Vercel serverless function has no memory between invocations, so an
actual "remind me later" alarm needs somewhere durable to put the target
time until a separate trigger checks "is anything due yet?" (see
api/index.py's /api/check-reminders route). Talks to Upstash's REST API
directly over httpx instead of adding a Redis client dependency -- the
REST API IS the storage layer here; there's no separate TCP Redis to
connect to from a serverless function.

Deliberately outside chrono_engine: this is Telegram-shaped storage
(chat_id), not the offline-testable temporal-parsing core.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import httpx

from chrono_engine.dst import next_repeat_utc

logger = logging.getLogger(__name__)

# Two lists, both sorted by time, both holding the same JSON text for a
# reminder:
#   chronobot:reminders   everybody's reminders; the minute check reads this
#   chronobot:u:<chat>    one chat's reminders; /pending and /cancel read this
# The first list decides if a reminder goes off. The second is only for
# showing, so a fault there never loses a reminder.
_KEY = "chronobot:reminders"
_USER_KEY = "chronobot:u:{}"
# Set once the reminders saved before the per-chat lists existed have been
# copied into them (see _copy_old_reminders).
_MOVED_KEY = "chronobot:moved"
# A reminder still in a chat's list this long after its time has gone off
# already (its removal from the list failed). api/index.py stops trying to
# send after one hour, so two hours is safe.
_GONE_AFTER = timedelta(hours=2)

# cron-job.org gives up on a call after 30 seconds and emails a failure.
# Every Redis call gets a short timeout, and one check handles at most
# _MAX_PER_CHECK reminders (the rest wait for the next check, one minute
# later). api/index.py sends 25 a second (Telegram allows about 30), so 200
# reminders take about 8 seconds, well inside that limit. See CAPACITY.md.
_HTTP_TIMEOUT = httpx.Timeout(5.0)
_HTTP_LIMITS = httpx.Limits(max_connections=20)
_MAX_PER_CHECK = 200
# After these failures Redis certainly did not run the command: the request
# never left, or Redis answered with an error. After any other failure (a
# read timeout, a broken connection) it may have run it, and only the
# answer was lost.
_NOT_DONE = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout, RuntimeError)


_ZONE_KEY = "chronobot:tz:{}"   # the time zone a chat chose with /timezone
_TODO_KEY = "chronobot:t:{}"    # a chat's to-dos (no time), sorted by when they were added


class RedisNotConfigured(RuntimeError):
    pass


def _rest_config() -> tuple[str, str]:
    url = os.environ.get("UPSTASH_REDIS_REST_URL") or os.environ.get("KV_REST_API_URL")
    token = os.environ.get("UPSTASH_REDIS_REST_TOKEN") or os.environ.get("KV_REST_API_TOKEN")
    if not url or not token:
        raise RedisNotConfigured(
            "No Redis REST credentials found. Expected UPSTASH_REDIS_REST_URL/"
            "UPSTASH_REDIS_REST_TOKEN or KV_REST_API_URL/KV_REST_API_TOKEN in the "
            "environment -- add the Upstash for Redis integration in Vercel's "
            "Marketplace (or Vercel KV), which injects these automatically."
        )
    return url, token


@dataclass(frozen=True)
class Reminder:
    """message_id: the Telegram message that asked for it. It makes two
    reminders with the same text and time two different entries, while the
    same message handled twice (Telegram sends it again after an error) is
    still one entry.
    raw: the exact text it is stored as, kept so it can be removed again.
    repeat, clock, zone: only for a repeating reminder. The rule ("d",
    "w0", "m15", see chrono_engine.dst.repeat_label), the clock time
    "HH:MM" and the time zone it repeats in. Only the next time is ever
    stored; pop_due_reminders stores the one after it."""

    chat_id: int
    description: str
    fire_at_utc: datetime
    message_id: int | None = None
    raw: str | None = None
    repeat: str | None = None
    clock: str | None = None
    zone: str | None = None


def _member(reminder: Reminder) -> str:
    if reminder.raw is not None:
        return reminder.raw
    data = {
        "chat_id": reminder.chat_id,
        "description": reminder.description,
        "fire_at_utc": reminder.fire_at_utc.isoformat(),
    }
    if reminder.message_id is not None:
        data["m"] = reminder.message_id
    if reminder.repeat is not None:
        data["r"], data["c"], data["z"] = reminder.repeat, reminder.clock, reminder.zone
    return json.dumps(data)


def _read(raw: str) -> Reminder:
    """Raises ValueError, KeyError or TypeError for an entry that is not a reminder."""
    data = json.loads(raw)
    return Reminder(
        chat_id=data["chat_id"],
        description=data["description"],
        fire_at_utc=datetime.fromisoformat(data["fire_at_utc"]),
        message_id=data.get("m"),
        raw=raw,
        repeat=data.get("r"),
        clock=data.get("c"),
        zone=data.get("z"),
    )


def _next_time(reminder: Reminder, now_utc: datetime) -> Reminder | None:
    """The same repeating reminder at its next time after now, or None if
    it does not repeat (or its rule cannot be read: then it is sent once
    more and the fault is logged)."""
    if reminder.repeat is None:
        return None
    try:
        hour, minute = (int(part) for part in reminder.clock.split(":"))
        when = next_repeat_utc(reminder.repeat, hour, minute, reminder.zone, now_utc)
    except (ValueError, KeyError, AttributeError, TypeError, OSError):
        logger.error("A repeating reminder of chat_id=%s has a rule that cannot be read: %.200r", reminder.chat_id, reminder.raw)
        return None
    return Reminder(
        chat_id=reminder.chat_id, description=reminder.description, fire_at_utc=when,
        message_id=reminder.message_id, repeat=reminder.repeat, clock=reminder.clock, zone=reminder.zone,
    )


async def _redis_command(client: httpx.AsyncClient, url: str, token: str, *args: object) -> object:
    resp = await client.post(url, headers={"Authorization": f"Bearer {token}"}, json=list(args))
    resp.raise_for_status()
    data = resp.json()
    if data.get("error"):
        raise RuntimeError(f"Redis error: {data['error']}")
    return data.get("result")


async def store_reminder(reminder: Reminder) -> None:
    """Save it in the shared list first: from then on it will go off. If the
    chat's own list cannot be written after that, the reminder is still
    saved, so this is logged and not an error (an error would make the user
    send it again and get it twice)."""
    url, token = _rest_config()
    member = _member(reminder)
    score = reminder.fire_at_utc.timestamp()
    async with httpx.AsyncClient(timeout=_HTTP_TIMEOUT) as client:
        await _redis_command(client, url, token, "ZADD", _KEY, score, member)
        try:
            await _redis_command(client, url, token, "ZADD", _USER_KEY.format(reminder.chat_id), score, member)
        except (httpx.HTTPError, RuntimeError):
            logger.exception("Reminder saved, but not shown in /pending for chat_id=%s", reminder.chat_id)


async def get_zone(chat_id: int) -> str | None:
    """The time zone this chat chose, or None if it chose none."""
    url, token = _rest_config()
    async with httpx.AsyncClient(timeout=_HTTP_TIMEOUT) as client:
        zone = await _redis_command(client, url, token, "GET", _ZONE_KEY.format(chat_id))
    return zone if isinstance(zone, str) and zone else None


async def set_zone(chat_id: int, zone: str) -> None:
    url, token = _rest_config()
    async with httpx.AsyncClient(timeout=_HTTP_TIMEOUT) as client:
        await _redis_command(client, url, token, "SET", _ZONE_KEY.format(chat_id), zone)


async def list_reminders(chat_id: int, *, now_utc: datetime | None = None) -> list[Reminder]:
    """One chat's waiting reminders, earliest first."""
    url, token = _rest_config()
    now_utc = now_utc or datetime.now(timezone.utc)
    key = _USER_KEY.format(chat_id)
    async with httpx.AsyncClient(timeout=_HTTP_TIMEOUT, limits=_HTTP_LIMITS) as client:
        await _copy_old_reminders(client, url, token)
        raw_members = await _redis_command(client, url, token, "ZRANGE", key, 0, -1) or []
        waiting: list[Reminder] = []
        gone = False
        for raw in raw_members:
            try:
                reminder = _read(raw)
            except (ValueError, KeyError, TypeError):
                logger.error("An entry in the list of chat_id=%s could not be read: %.200r", chat_id, raw)
                continue
            if now_utc - reminder.fire_at_utc > _GONE_AFTER:
                gone = True
            else:
                waiting.append(reminder)
        if gone:
            # Tidy up, so the list does not grow. Not worth failing /pending for.
            try:
                await _redis_command(
                    client, url, token, "ZREMRANGEBYSCORE", key, 0, (now_utc - _GONE_AFTER).timestamp()
                )
            except (httpx.HTTPError, RuntimeError):
                logger.exception("Could not tidy the list of chat_id=%s", chat_id)
    return waiting


async def list_todos(chat_id: int) -> list[tuple[str, str]]:
    """A chat's to-dos, oldest first: (text, the entry as stored). The
    stored entry is what remove_todo() takes."""
    url, token = _rest_config()
    async with httpx.AsyncClient(timeout=_HTTP_TIMEOUT) as client:
        raw_members = await _redis_command(client, url, token, "ZRANGE", _TODO_KEY.format(chat_id), 0, -1) or []
    todos = []
    for raw in raw_members:
        try:
            todos.append((str(json.loads(raw)["t"]), raw))
        except (ValueError, KeyError, TypeError):
            logger.error("A to-do of chat_id=%s could not be read: %.200r", chat_id, raw)
    return todos


async def add_todos(chat_id: int, texts: list[str], message_id: int, sent_at: datetime) -> None:
    """Store the to-dos of one message with one command. Each entry holds
    the message it came from and its place in it, so the same message
    handled twice (Telegram sends it again after an error) adds nothing
    new, while the same text in two messages is two to-dos. They sort by
    the time the message was sent, then by their place in it."""
    url, token = _rest_config()
    pairs: list[object] = []
    for place, text in enumerate(texts):
        pairs += [sent_at.timestamp() + place / 1000, json.dumps({"t": text, "m": message_id, "n": place})]
    async with httpx.AsyncClient(timeout=_HTTP_TIMEOUT) as client:
        await _redis_command(client, url, token, "ZADD", _TODO_KEY.format(chat_id), *pairs)


async def remove_todo(chat_id: int, raw: str) -> bool:
    """Tick one to-do off. False if it was not there any more."""
    url, token = _rest_config()
    async with httpx.AsyncClient(timeout=_HTTP_TIMEOUT) as client:
        return bool(await _redis_command(client, url, token, "ZREM", _TODO_KEY.format(chat_id), raw))


async def texts_at(chat_id: int, when_utc: datetime) -> list[str]:
    """The texts of this chat's reminders that are set for exactly this moment."""
    url, token = _rest_config()
    score = when_utc.timestamp()
    async with httpx.AsyncClient(timeout=_HTTP_TIMEOUT) as client:
        raw_members = await _redis_command(client, url, token, "ZRANGEBYSCORE", _USER_KEY.format(chat_id), score, score) or []
    texts = []
    for raw in raw_members:
        try:
            texts.append(_read(raw).description)
        except (ValueError, KeyError, TypeError):
            continue
    return texts


async def cancel_reminder(reminder: Reminder) -> bool:
    """Take one reminder out. False if it was not there any more: it went
    off, or was cancelled, a moment ago. Only the shared list decides that,
    as in pop_due_reminders, so it is either sent or cancelled, never both."""
    url, token = _rest_config()
    member = _member(reminder)
    async with httpx.AsyncClient(timeout=_HTTP_TIMEOUT) as client:
        removed = await _redis_command(client, url, token, "ZREM", _KEY, member)
        try:
            await _redis_command(client, url, token, "ZREM", _USER_KEY.format(reminder.chat_id), member)
        except (httpx.HTTPError, RuntimeError):
            logger.exception("Could not take a reminder off the list of chat_id=%s", reminder.chat_id)
    return bool(removed)


async def _copy_old_reminders(client: httpx.AsyncClient, url: str, token: str) -> None:
    """Reminders saved before the per-chat lists existed are only in the
    shared list. They still go off, but /pending would not show them. The
    first /pending after the update copies each one into its chat's list,
    then sets a mark so this is done only once. Copying the same entry
    twice changes nothing, so a run that stops halfway is safe to repeat."""
    if await _redis_command(client, url, token, "GET", _MOVED_KEY):
        return
    raw_members = await _redis_command(client, url, token, "ZRANGE", _KEY, 0, -1) or []
    copies = []
    for raw in raw_members:
        try:
            reminder = _read(raw)
        except (ValueError, KeyError, TypeError):
            continue  # pop_due_reminders drops and logs it when its time comes
        copies.append(_redis_command(
            client, url, token, "ZADD", _USER_KEY.format(reminder.chat_id), reminder.fire_at_utc.timestamp(), raw
        ))
    await asyncio.gather(*copies)
    await _redis_command(client, url, token, "SET", _MOVED_KEY, "1")


async def _save_next_times(
    client: httpx.AsyncClient, url: str, token: str, raw_members: list[str], now_utc: datetime
) -> list[str]:
    """For each due entry that repeats, store its next time in both lists.
    Returns the entries whose next time could NOT be stored."""
    async def save(raw: str) -> str | None:
        try:
            following = _next_time(_read(raw), now_utc)
        except (ValueError, KeyError, TypeError):
            return None  # not readable: pop_due_reminders drops and logs it
        if following is None:
            return None
        member, score = _member(following), following.fire_at_utc.timestamp()
        try:
            await _redis_command(client, url, token, "ZADD", _KEY, score, member)
        except (httpx.HTTPError, RuntimeError):
            logger.exception("Could not save the next time of a repeating reminder for chat_id=%s", following.chat_id)
            return raw
        try:
            await _redis_command(client, url, token, "ZADD", _USER_KEY.format(following.chat_id), score, member)
        except (httpx.HTTPError, RuntimeError):
            logger.exception("Next time saved, but not shown in /pending for chat_id=%s", following.chat_id)
        return None

    return [raw for raw in await asyncio.gather(*(save(raw) for raw in raw_members)) if raw is not None]


async def _put_back(client: httpx.AsyncClient, url: str, token: str, raw_members: list[str]) -> None:
    """Store again the entries whose removal may have happened although its
    answer was lost. Each goes back with its own time: if it was still in
    storage that changes nothing, and if it was gone the next check sends
    it, one minute late."""
    async def put(raw: str) -> bool:
        try:
            score = _read(raw).fire_at_utc.timestamp()
        except (ValueError, KeyError, TypeError):
            return True  # not a reminder: it could never be sent, so nothing is lost
        try:
            await _redis_command(client, url, token, "ZADD", _KEY, score, raw)
        except (httpx.HTTPError, RuntimeError):
            return False
        return True

    not_stored = (await asyncio.gather(*(put(raw) for raw in raw_members))).count(False)
    if not_stored:
        logger.error(
            "%d due reminders could not be removed and could not be stored again. "
            "Those that Redis did remove are lost", not_stored,
        )


async def pop_due_reminders(
    *, now_utc: datetime | None = None, limit: int = _MAX_PER_CHECK
) -> list[Reminder]:
    """Return up to `limit` reminders whose fire time has passed, removing
    each from storage as it's read off -- a reminder is popped, not peeked,
    so a retried/overlapping check-reminders call can't double-send it.
    A reminder only counts as ours if ZREM actually removed it (returns 1);
    if an overlapping call removed it first, that call sends it instead.
    A ZREM whose answer is lost may have removed the reminder with nobody
    told to send it, so that entry is stored again for the next check.
    The ZREM calls go out 20 at a time (_HTTP_LIMITS), not one after
    another, so 200 due reminders take 10 round trips, not 200. Upstash counts
    one command per ZREM either way (a Lua script would be counted per
    call inside it too, and costs more when only one reminder is due)."""
    url, token = _rest_config()
    now_utc = now_utc or datetime.now(timezone.utc)

    async with httpx.AsyncClient(timeout=_HTTP_TIMEOUT, limits=_HTTP_LIMITS) as client:
        raw_members = await _redis_command(
            client, url, token, "ZRANGEBYSCORE", _KEY, 0, now_utc.timestamp(), "LIMIT", 0, limit
        ) or []
        # A repeating reminder: save its next time BEFORE this one is taken
        # out. If the function stops in between, one reminder is missed but
        # the series goes on. Saving the same next time twice (two checks at
        # once) changes nothing. If the next time cannot be saved, this one
        # stays in storage and the next check tries again.
        kept_back = set(await _save_next_times(client, url, token, raw_members, now_utc))
        raw_members = [raw for raw in raw_members if raw not in kept_back]
        removed = await asyncio.gather(
            *(_redis_command(client, url, token, "ZREM", _KEY, raw) for raw in raw_members),
            return_exceptions=True,
        )
        unsure = [raw for raw, r in zip(raw_members, removed) if isinstance(r, BaseException) and not isinstance(r, _NOT_DONE)]
        if unsure:
            await _put_back(client, url, token, unsure)
    failed = [r for r in removed if isinstance(r, BaseException)]
    if failed and len(failed) == len(removed):
        raise failed[0]  # storage is down: nothing can be sent now, say so to the caller
    if failed:
        # Those are in storage for the next check: never removed, or stored
        # again above. The ones that WERE removed must still be sent now.
        logger.warning("%d of %d due reminders could not be taken out of storage: %r", len(failed), len(removed), failed[0])
    due: list[Reminder] = []
    for raw, was_removed in zip(raw_members, removed):
        if isinstance(was_removed, BaseException) or not was_removed:
            continue
        try:
            due.append(_read(raw))
        except (ValueError, KeyError, TypeError):
            # One stored entry that cannot be read must not lose the others,
            # which are already out of storage. It is dropped (it could never
            # be sent) and written to the log.
            logger.error("A stored reminder could not be read and was dropped: %.200r", raw)
    if due:
        # Off the chats' own lists too. A failure here loses nothing: the
        # reminders are sent anyway, and list_reminders hides what is left.
        async with httpx.AsyncClient(timeout=_HTTP_TIMEOUT, limits=_HTTP_LIMITS) as client:
            tidied = await asyncio.gather(
                *(_redis_command(client, url, token, "ZREM", _USER_KEY.format(r.chat_id), r.raw) for r in due),
                return_exceptions=True,
            )
        if any(isinstance(t, BaseException) for t in tidied):
            logger.warning("Some sent reminders could not be taken off their /pending lists")
    return due
