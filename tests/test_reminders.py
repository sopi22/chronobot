"""Tests for reminders.py's storage logic, with Redis faked out."""
import asyncio
import json
from datetime import datetime, timezone
from unittest.mock import AsyncMock, patch

import reminders


def _member(chat_id, text):
    return json.dumps(
        {"chat_id": chat_id, "description": text, "fire_at_utc": "2026-11-04T15:00:00+00:00"}
    )


def _fake_redis(members, zrem_results):
    calls = []
    zrem = iter(zrem_results)

    async def command(client, url, token, *args):
        calls.append(args)
        if args[0] == "ZRANGEBYSCORE":
            return members
        if args[0] == "ZREM":
            return next(zrem)
        raise AssertionError(args)

    return command, calls


def _run(**kwargs):
    env = {"UPSTASH_REDIS_REST_URL": "https://example.invalid", "UPSTASH_REDIS_REST_TOKEN": "x"}
    with patch.dict("os.environ", env, clear=False):
        return asyncio.run(
            reminders.pop_due_reminders(now_utc=datetime(2026, 11, 4, 15, 8, tzinfo=timezone.utc), **kwargs)
        )


def test_asks_redis_for_at_most_the_limit():
    command, calls = _fake_redis([], [])
    with patch("reminders._redis_command", new=command):
        assert _run(limit=3) == []
    assert calls[0][-3:] == ("LIMIT", 0, 3)


def test_default_limit_keeps_one_check_short():
    command, calls = _fake_redis([], [])
    with patch("reminders._redis_command", new=command):
        _run()
    assert calls[0][-1] == reminders._MAX_PER_CHECK


def test_returns_reminders_it_removed():
    members = [_member(1, "tea"), _member(2, "call mom")]
    command, _ = _fake_redis(members, [1, 1])
    with patch("reminders._redis_command", new=command):
        due = _run()
    assert [(r.chat_id, r.description) for r in due] == [(1, "tea"), (2, "call mom")]


def test_skips_reminders_another_check_already_took():
    members = [_member(1, "tea"), _member(2, "call mom")]
    command, _ = _fake_redis(members, [0, 1])
    with patch("reminders._redis_command", new=command):
        due = _run()
    assert [r.description for r in due] == ["call mom"]


def test_every_redis_call_has_a_timeout():
    assert reminders._HTTP_TIMEOUT.read is not None
    assert reminders._HTTP_TIMEOUT.read <= 10


def test_far_ahead_reminder_is_stored_with_no_expiry():
    # A reminder years ahead is one ZADD into the sorted set, scored by its
    # fire time. No EXPIRE and no trimming, so nothing removes it early.
    calls = []

    async def command(client, url, token, *args):
        calls.append(args)
        return 1

    far = datetime(2075, 6, 2, 1, 0, tzinfo=timezone.utc)
    env = {"UPSTASH_REDIS_REST_URL": "https://example.invalid", "UPSTASH_REDIS_REST_TOKEN": "x"}
    with patch("reminders._redis_command", new=command), patch.dict("os.environ", env, clear=False):
        asyncio.run(reminders.store_reminder(reminders.Reminder(1, "renew passport", far)))
    assert len(calls) == 1
    name, key, score, member = calls[0]
    assert (name, key, score) == ("ZADD", "chronobot:reminders", far.timestamp())
    assert json.loads(member)["fire_at_utc"] == "2075-06-02T01:00:00+00:00"


def test_a_big_burst_is_popped_and_each_one_checked():
    members = [_member(i, f"r{i}") for i in range(150)]
    command, calls = _fake_redis(members, [1] * 149 + [0])
    with patch("reminders._redis_command", new=command):
        due = _run()
    assert len(due) == 149  # the last one was taken by another check
    assert sum(1 for c in calls if c[0] == "ZREM") == 150


def test_one_entry_that_cannot_be_read_does_not_lose_the_others():
    # All due entries are out of storage before they are read. One damaged
    # entry used to raise there, and every reminder of that minute was lost.
    members = [_member(1, "first"), "not json at all", json.dumps({"chat_id": 3}), json.dumps([1, 2]), _member(5, "last")]
    command, _ = _fake_redis(members, [1, 1, 1, 1, 1])
    with patch("reminders._redis_command", new=command):
        due = _run()
    assert [(r.chat_id, r.description) for r in due] == [(1, "first"), (5, "last")]


def test_one_failed_removal_does_not_lose_the_reminders_already_removed():
    import httpx

    members = [_member(1, "first"), _member(2, "second"), _member(3, "third")]
    command, _ = _fake_redis(members, [1, httpx.ReadTimeout("slow"), 1])

    async def flaky(client, url, token, *args):
        result = await command(client, url, token, *args)
        if isinstance(result, Exception):
            raise result
        return result

    with patch("reminders._redis_command", new=flaky):
        due = _run()
    # the two that were removed are sent now; the other one stays stored
    assert [r.chat_id for r in due] == [1, 3]


def test_storage_down_for_every_removal_is_still_an_error():
    import httpx
    import pytest

    members = [_member(1, "first"), _member(2, "second")]

    async def down(client, url, token, *args):
        if args[0] == "ZRANGEBYSCORE":
            return members
        raise httpx.ConnectError("down")

    with patch("reminders._redis_command", new=down), pytest.raises(httpx.ConnectError):
        _run()
