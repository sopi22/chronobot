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


_ZONE_KEY = "chronobot:tz:{}"   # the time zone a chat chose with /timezone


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
    raw: the exact text it is stored as, kept so it can be removed again."""

    chat_id: int
    description: str
    fire_at_utc: datetime
    message_id: int | None = None
    raw: str | None = None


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


async def pop_due_reminders(
    *, now_utc: datetime | None = None, limit: int = _MAX_PER_CHECK
) -> list[Reminder]:
    """Return up to `limit` reminders whose fire time has passed, removing
    each from storage as it's read off -- a reminder is popped, not peeked,
    so a retried/overlapping check-reminders call can't double-send it.
    A reminder only counts as ours if ZREM actually removed it (returns 1);
    if an overlapping call removed it first, that call sends it instead.
    The ZREM calls go out at the same time, not one after another, so 200
    due reminders cost about one round trip instead of 200. Upstash counts
    one command per ZREM either way (a Lua script would be counted per
    call inside it too, and costs more when only one reminder is due)."""
    url, token = _rest_config()
    now_utc = now_utc or datetime.now(timezone.utc)

    async with httpx.AsyncClient(timeout=_HTTP_TIMEOUT, limits=_HTTP_LIMITS) as client:
        raw_members = await _redis_command(
            client, url, token, "ZRANGEBYSCORE", _KEY, 0, now_utc.timestamp(), "LIMIT", 0, limit
        ) or []
        removed = await asyncio.gather(
            *(_redis_command(client, url, token, "ZREM", _KEY, raw) for raw in raw_members),
            return_exceptions=True,
        )
    failed = [r for r in removed if isinstance(r, BaseException)]
    if failed and len(failed) == len(removed):
        raise failed[0]  # storage is down: nothing was taken, say so to the caller
    if failed:
        # Those stay in storage for the next check. The ones that WERE
        # removed must still be sent now.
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
