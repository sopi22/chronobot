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
        if args[0] == "ZREM" and args[1] == "chronobot:reminders":
            return next(zrem)
        if args[0] == "ZREM" and args[1].startswith("chronobot:u:"):
            return 1  # tidying a chat's own list
        if args[0] == "ZADD" and args[1] == "chronobot:reminders":
            return 0  # a removal with no answer: the entry is stored again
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
    # one ZADD into the shared list, one into the chat's own list
    assert len(calls) == 2
    name, key, score, member = calls[0]
    assert (name, key, score) == ("ZADD", "chronobot:reminders", far.timestamp())
    assert json.loads(member)["fire_at_utc"] == "2075-06-02T01:00:00+00:00"
    assert calls[1] == ("ZADD", "chronobot:u:1", far.timestamp(), member)


def test_a_big_burst_is_popped_and_each_one_checked():
    members = [_member(i, f"r{i}") for i in range(150)]
    command, calls = _fake_redis(members, [1] * 149 + [0])
    with patch("reminders._redis_command", new=command):
        due = _run()
    assert len(due) == 149  # the last one was taken by another check
    assert sum(1 for c in calls if c[:2] == ("ZREM", "chronobot:reminders")) == 150
    # only the 149 it took are tidied off their chats' lists
    assert sum(1 for c in calls if c[0] == "ZREM" and c[1].startswith("chronobot:u:")) == 149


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


def test_a_removal_that_redis_refused_is_not_stored_again():
    import httpx

    members = [_member(1, "first"), _member(2, "second")]
    command, calls = _fake_redis(members, [1, RuntimeError("Redis error: busy")])

    async def refusing(client, url, token, *args):
        result = await command(client, url, token, *args)
        if isinstance(result, Exception):
            raise result
        return result

    with patch("reminders._redis_command", new=refusing):
        due = _run()
    assert [r.chat_id for r in due] == [1]
    assert not [c for c in calls if c[0] == "ZADD"]


# ---- /pending and /cancel: a small Redis in memory, so the two lists can be
# checked together (save, list, cancel, go off).

class _MemoryRedis:
    def __init__(self):
        self.sets = {}      # key -> {member: score}
        self.values = {}
        self.calls = []
        self.fail = None    # a function(args) -> True to make that call fail
        self.lose_answer = None   # a function(args) -> True: Redis does it, but the answer never arrives

    async def command(self, client, url, token, *args):
        import httpx

        self.calls.append(args)
        if self.fail and self.fail(args):
            raise httpx.ReadTimeout("slow")
        name, key = args[0], args[1]
        members = self.sets.setdefault(key, {}) if name.startswith("Z") else None
        if name == "ZADD":
            new = 0
            for score, member in zip(args[2::2], args[3::2]):   # one or several (score, member) pairs
                new += member not in members
                members[member] = score
            return new
        if name == "ZREM":
            removed = 1 if members.pop(args[2], None) is not None else 0
            if self.lose_answer and self.lose_answer(args):
                raise httpx.ReadTimeout("slow")
            return removed
        if name == "ZRANGE":
            return [m for m, _ in sorted(members.items(), key=lambda item: (item[1], item[0]))]
        if name == "ZRANGEBYSCORE":
            due = [m for m, score in sorted(members.items(), key=lambda item: (item[1], item[0])) if args[2] <= score <= args[3]]
            return due[: args[6]] if len(args) > 6 else due
        if name == "ZREMRANGEBYSCORE":
            old = [m for m, score in members.items() if args[2] <= score <= args[3]]
            for m in old:
                del members[m]
            return len(old)
        if name == "GET":
            return self.values.get(key)
        if name == "SET":
            self.values[key] = args[2]
            return "OK"
        raise AssertionError(args)


NOW = datetime(2026, 12, 14, 2, 0, tzinfo=timezone.utc)
ENV = {"UPSTASH_REDIS_REST_URL": "https://example.invalid", "UPSTASH_REDIS_REST_TOKEN": "x"}


def _at(hour, minute=0):
    return datetime(2026, 12, 14, hour, minute, tzinfo=timezone.utc)


def _do(redis, coroutine):
    with patch("reminders._redis_command", new=redis.command), patch.dict("os.environ", ENV, clear=False):
        return asyncio.run(coroutine)


def _save(redis, chat_id, text, when, message_id):
    _do(redis, reminders.store_reminder(reminders.Reminder(chat_id, text, when, message_id=message_id)))


def _listed(redis, chat_id, now=NOW):
    return [(r.description, r.fire_at_utc) for r in _do(redis, reminders.list_reminders(chat_id, now_utc=now))]


def test_a_chat_sees_only_its_own_reminders_earliest_first():
    redis = _MemoryRedis()
    _save(redis, 1, "later", _at(9), 11)
    _save(redis, 1, "sooner", _at(5), 12)
    _save(redis, 2, "someone else", _at(6), 13)
    assert _listed(redis, 1) == [("sooner", _at(5)), ("later", _at(9))]
    assert _listed(redis, 2) == [("someone else", _at(6))]
    assert _listed(redis, 3) == []


def test_the_same_text_and_time_twice_is_two_reminders():
    # Before, the two were one entry in storage, so one of them was lost.
    redis = _MemoryRedis()
    _save(redis, 1, "take medicine", _at(5), 11)
    _save(redis, 1, "take medicine", _at(5), 12)
    assert len(_listed(redis, 1)) == 2
    assert len(_do(redis, reminders.pop_due_reminders(now_utc=_at(5, 1)))) == 2


def test_the_same_message_handled_twice_is_still_one_reminder():
    # Telegram sends a message again when it got no answer.
    redis = _MemoryRedis()
    _save(redis, 1, "take medicine", _at(5), 11)
    _save(redis, 1, "take medicine", _at(5), 11)
    assert len(_listed(redis, 1)) == 1


def test_a_cancelled_reminder_does_not_go_off():
    redis = _MemoryRedis()
    _save(redis, 1, "keep", _at(5), 11)
    _save(redis, 1, "drop", _at(5), 12)
    drop = [r for r in _do(redis, reminders.list_reminders(1, now_utc=NOW)) if r.description == "drop"][0]
    assert _do(redis, reminders.cancel_reminder(drop)) is True
    assert _listed(redis, 1) == [("keep", _at(5))]
    assert [r.description for r in _do(redis, reminders.pop_due_reminders(now_utc=_at(5, 1)))] == ["keep"]


def test_cancelling_a_reminder_that_just_went_off_says_so():
    redis = _MemoryRedis()
    _save(redis, 1, "tea", _at(5), 11)
    tea = _do(redis, reminders.list_reminders(1, now_utc=NOW))[0]
    assert len(_do(redis, reminders.pop_due_reminders(now_utc=_at(5, 1)))) == 1
    assert _do(redis, reminders.cancel_reminder(tea)) is False


def _shared_removal_of(text):
    return lambda args: args[0] == "ZREM" and args[1] == "chronobot:reminders" and text in args[2]


def test_a_removal_whose_answer_is_lost_does_not_lose_the_reminder():
    # Redis removed "tea", but the answer timed out. Nobody was told to send
    # it and it was out of storage: it used to be lost without an error.
    redis = _MemoryRedis()
    _save(redis, 1, "tea", _at(5), 11)
    _save(redis, 2, "call mom", _at(5), 12)
    redis.lose_answer = _shared_removal_of("tea")
    first = _do(redis, reminders.pop_due_reminders(now_utc=_at(5, 1)))
    assert [r.description for r in first] == ["call mom"]
    redis.lose_answer = None
    second = _do(redis, reminders.pop_due_reminders(now_utc=_at(5, 2)))
    assert [(r.chat_id, r.description, r.fire_at_utc) for r in second] == [(1, "tea", _at(5))]
    assert _do(redis, reminders.pop_due_reminders(now_utc=_at(5, 3))) == []   # once, not twice
    assert _listed(redis, 1, now=_at(5, 3)) == []


def test_a_removal_that_never_reached_redis_still_sends_the_reminder_once():
    redis = _MemoryRedis()
    _save(redis, 1, "tea", _at(5), 11)
    _save(redis, 2, "call mom", _at(5), 12)
    redis.fail = _shared_removal_of("tea")
    assert [r.description for r in _do(redis, reminders.pop_due_reminders(now_utc=_at(5, 1)))] == ["call mom"]
    assert len(redis.sets["chronobot:reminders"]) == 1
    redis.fail = None
    assert [r.description for r in _do(redis, reminders.pop_due_reminders(now_utc=_at(5, 2)))] == ["tea"]
    assert _do(redis, reminders.pop_due_reminders(now_utc=_at(5, 3))) == []


def test_a_repeating_reminder_whose_removal_answer_is_lost_comes_once_and_goes_on():
    import httpx
    import pytest

    redis = _MemoryRedis()
    _daily(redis)
    due_at = min(redis.sets["chronobot:reminders"].values())
    just_after = datetime.fromtimestamp(due_at + 60, timezone.utc)
    redis.lose_answer = lambda args: args[0] == "ZREM" and args[1] == "chronobot:reminders"
    with pytest.raises(httpx.ReadTimeout):   # the only removal failed: the check reports it
        _do(redis, reminders.pop_due_reminders(now_utc=just_after))
    redis.lose_answer = None
    again = _do(redis, reminders.pop_due_reminders(now_utc=datetime.fromtimestamp(due_at + 120, timezone.utc)))
    assert [r.description for r in again] == ["take medicine"]
    left = sorted(redis.sets["chronobot:reminders"].values())
    assert len(left) == 1 and left[0] > due_at + 120   # only the next day's is stored


def test_when_storing_again_fails_too_the_log_says_a_reminder_may_be_lost(caplog):
    redis = _MemoryRedis()
    _save(redis, 1, "tea", _at(5), 11)
    _save(redis, 2, "call mom", _at(5), 12)
    redis.lose_answer = _shared_removal_of("tea")
    redis.fail = lambda args: args[0] == "ZADD"
    with caplog.at_level("ERROR", logger="reminders"):
        due = _do(redis, reminders.pop_due_reminders(now_utc=_at(5, 1)))
    assert [r.description for r in due] == ["call mom"]
    assert "1 due reminders could not be removed and could not be stored again" in caplog.text


def test_a_reminder_that_went_off_leaves_the_list():
    redis = _MemoryRedis()
    _save(redis, 1, "tea", _at(5), 11)
    _do(redis, reminders.pop_due_reminders(now_utc=_at(5, 1)))
    assert _listed(redis, 1, now=_at(5, 2)) == []
    assert redis.sets["chronobot:u:1"] == {}


def test_reminders_saved_before_the_update_are_copied_in_once():
    redis = _MemoryRedis()
    old = _member(1, "saved by the old bot")
    redis.sets["chronobot:reminders"] = {old: datetime(2026, 11, 4, 15, 0, tzinfo=timezone.utc).timestamp()}
    now = datetime(2026, 11, 4, 14, 0, tzinfo=timezone.utc)
    assert [d for d, _ in _listed(redis, 1, now=now)] == ["saved by the old bot"]
    assert redis.values["chronobot:moved"] == "1"
    before = len(redis.calls)
    _listed(redis, 1, now=now)
    # the second time: one GET for the mark, one ZRANGE for the list
    assert [c[0] for c in redis.calls[before:]] == ["GET", "ZRANGE"]
    # and the old one still goes off, and can be cancelled
    reminder = _do(redis, reminders.list_reminders(1, now_utc=now))[0]
    assert _do(redis, reminders.cancel_reminder(reminder)) is True
    assert redis.sets["chronobot:reminders"] == {}


def test_a_copy_that_stops_halfway_is_done_again_next_time():
    redis = _MemoryRedis()
    import httpx
    import pytest

    # _member() is a reminder for 4 Nov 2026, 15:00 UTC
    now = datetime(2026, 11, 4, 14, 0, tzinfo=timezone.utc)
    redis.sets["chronobot:reminders"] = {_member(1, "old"): datetime(2026, 11, 4, 15, 0, tzinfo=timezone.utc).timestamp()}
    redis.fail = lambda args: args[0] == "ZADD"
    with pytest.raises(httpx.ReadTimeout):
        _listed(redis, 1, now=now)
    assert "chronobot:moved" not in redis.values
    redis.fail = None
    assert [d for d, _ in _listed(redis, 1, now=now)] == ["old"]


def test_the_chats_own_list_failing_does_not_lose_the_reminder():
    redis = _MemoryRedis()
    redis.fail = lambda args: args[1].startswith("chronobot:u:")
    _save(redis, 1, "tea", _at(5), 11)          # no error for the user
    redis.fail = None
    assert [r.description for r in _do(redis, reminders.pop_due_reminders(now_utc=_at(5, 1)))] == ["tea"]


def test_a_leftover_from_a_failed_tidy_is_hidden_and_removed():
    redis = _MemoryRedis()
    _save(redis, 1, "went off long ago", _at(1), 11)
    del redis.sets["chronobot:reminders"]       # it was sent; only the chat's list still has it
    _save(redis, 1, "still waiting", _at(9), 12)
    redis.values["chronobot:moved"] = "1"
    assert _listed(redis, 1, now=_at(4)) == [("still waiting", _at(9))]
    assert len(redis.sets["chronobot:u:1"]) == 1


def test_one_unreadable_entry_does_not_hide_the_others():
    redis = _MemoryRedis()
    _save(redis, 1, "fine", _at(5), 11)
    redis.sets["chronobot:u:1"]["not json"] = _at(6).timestamp()
    assert _listed(redis, 1) == [("fine", _at(5))]


def test_a_chat_keeps_its_own_time_zone():
    redis = _MemoryRedis()
    assert _do(redis, reminders.get_zone(1)) is None
    _do(redis, reminders.set_zone(1, "Europe/Oslo"))
    assert _do(redis, reminders.get_zone(1)) == "Europe/Oslo"
    assert _do(redis, reminders.get_zone(2)) is None
    assert redis.values == {"chronobot:tz:1": "Europe/Oslo"}


# ---- repeating reminders

def _daily(redis, chat_id=1, text="take medicine", clock="05:00", message_id=11):
    hour, minute = (int(part) for part in clock.split(":"))
    _do(redis, reminders.store_reminder(reminders.Reminder(
        chat_id, text, _at(hour, minute), message_id=message_id, repeat="d", clock=clock, zone="UTC",
    )))


def test_a_repeating_reminder_goes_off_and_is_there_again_for_the_next_day():
    redis = _MemoryRedis()
    _daily(redis)
    due = _do(redis, reminders.pop_due_reminders(now_utc=_at(5, 1)))
    assert [(r.description, r.fire_at_utc) for r in due] == [("take medicine", _at(5))]
    tomorrow = datetime(2026, 12, 15, 5, 0, tzinfo=timezone.utc)
    assert _listed(redis, 1, now=_at(5, 2)) == [("take medicine", tomorrow)]
    # and the day after, and so on
    _do(redis, reminders.pop_due_reminders(now_utc=datetime(2026, 12, 15, 5, 1, tzinfo=timezone.utc)))
    assert _listed(redis, 1, now=datetime(2026, 12, 15, 5, 2, tzinfo=timezone.utc)) == [
        ("take medicine", datetime(2026, 12, 16, 5, 0, tzinfo=timezone.utc))
    ]


def test_the_next_time_is_saved_before_this_one_is_taken_out():
    # If the function stops in between, the series must not be lost.
    redis = _MemoryRedis()
    _daily(redis)
    redis.calls.clear()
    _do(redis, reminders.pop_due_reminders(now_utc=_at(5, 1)))
    shared = [c[0] for c in redis.calls if c[1] == "chronobot:reminders"]
    assert shared == ["ZRANGEBYSCORE", "ZADD", "ZREM"]


def test_after_days_off_a_daily_reminder_comes_once_not_once_per_missed_day():
    redis = _MemoryRedis()
    _daily(redis)
    three_days_later = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)
    assert len(_do(redis, reminders.pop_due_reminders(now_utc=three_days_later))) == 1
    assert _do(redis, reminders.pop_due_reminders(now_utc=three_days_later)) == []
    assert _listed(redis, 1, now=three_days_later) == [("take medicine", datetime(2026, 12, 18, 5, 0, tzinfo=timezone.utc))]


def test_if_the_next_time_cannot_be_saved_this_one_stays_for_the_next_check():
    redis = _MemoryRedis()
    _daily(redis)
    _save(redis, 1, "one-off", _at(5), 12)
    redis.fail = lambda args: args[0] == "ZADD"
    due = _do(redis, reminders.pop_due_reminders(now_utc=_at(5, 1)))
    assert [r.description for r in due] == ["one-off"]     # the others are not held up
    redis.fail = None
    assert [r.description for r in _do(redis, reminders.pop_due_reminders(now_utc=_at(5, 2)))] == ["take medicine"]
    assert len(_listed(redis, 1, now=_at(5, 3))) == 1


def test_cancelling_a_repeating_reminder_stops_the_series():
    redis = _MemoryRedis()
    _daily(redis)
    series = _do(redis, reminders.list_reminders(1, now_utc=NOW))[0]
    assert (series.repeat, series.clock, series.zone) == ("d", "05:00", "UTC")
    assert _do(redis, reminders.cancel_reminder(series)) is True
    assert _do(redis, reminders.pop_due_reminders(now_utc=_at(5, 1))) == []
    assert redis.sets["chronobot:reminders"] == {}


def test_a_rule_that_cannot_be_read_is_sent_once_and_does_not_stop_the_check():
    redis = _MemoryRedis()
    _do(redis, reminders.store_reminder(reminders.Reminder(
        1, "odd", _at(5), message_id=11, repeat="every blue moon", clock="05:00", zone="UTC",
    )))
    _do(redis, reminders.store_reminder(reminders.Reminder(
        1, "odd zone", _at(5), message_id=12, repeat="d", clock="05:00", zone="Mars/Olympus",
    )))
    assert sorted(r.description for r in _do(redis, reminders.pop_due_reminders(now_utc=_at(5, 1)))) == ["odd", "odd zone"]
    assert redis.sets["chronobot:reminders"] == {}


def test_a_reminder_that_does_not_repeat_is_stored_as_before():
    redis = _MemoryRedis()
    _save(redis, 1, "tea", _at(5), 11)
    member = list(redis.sets["chronobot:reminders"])[0]
    assert sorted(json.loads(member)) == ["chat_id", "description", "fire_at_utc", "m"]


def test_texts_at_gives_only_this_chats_reminders_at_that_very_moment():
    redis = _MemoryRedis()
    _save(redis, 1, "call dad", _at(5), 11)
    _save(redis, 1, "finish project", _at(5), 12)
    _save(redis, 1, "later", _at(5, 1), 13)
    _save(redis, 2, "someone else", _at(5), 14)
    assert sorted(_do(redis, reminders.texts_at(1, _at(5)))) == ["call dad", "finish project"]
    assert _do(redis, reminders.texts_at(1, _at(6))) == []
    assert [c[0] for c in redis.calls[-2:]] == ["ZRANGEBYSCORE", "ZRANGEBYSCORE"]  # one call each


# ---- to-dos (no time)

def _todo_texts(redis, chat_id):
    return [text for text, _ in _do(redis, reminders.list_todos(chat_id))]


def test_to_dos_are_kept_per_chat_in_the_order_they_were_sent():
    redis = _MemoryRedis()
    _do(redis, reminders.add_todos(1, ["buy a notebook", "buy pens"], 11, _at(5)))
    _do(redis, reminders.add_todos(1, ["call the bank"], 12, _at(6)))
    _do(redis, reminders.add_todos(2, ["someone else"], 13, _at(5)))
    assert _todo_texts(redis, 1) == ["buy a notebook", "buy pens", "call the bank"]
    assert _todo_texts(redis, 2) == ["someone else"]
    assert _todo_texts(redis, 3) == []


def test_several_to_dos_of_one_message_cost_one_command():
    redis = _MemoryRedis()
    _do(redis, reminders.add_todos(1, ["a", "b", "c"], 11, _at(5)))
    assert [c[0] for c in redis.calls] == ["ZADD"]
    assert redis.calls[0][1] == "chronobot:t:1"


def test_the_same_message_handled_twice_adds_nothing_new_but_the_same_text_twice_is_two():
    redis = _MemoryRedis()
    _do(redis, reminders.add_todos(1, ["buy milk"], 11, _at(5)))
    _do(redis, reminders.add_todos(1, ["buy milk"], 11, _at(5)))     # Telegram sent it again
    assert _todo_texts(redis, 1) == ["buy milk"]
    _do(redis, reminders.add_todos(1, ["buy milk"], 12, _at(6)))     # sent again by the user
    assert _todo_texts(redis, 1) == ["buy milk", "buy milk"]


def test_ticking_off_removes_that_one_only_and_only_once():
    redis = _MemoryRedis()
    _do(redis, reminders.add_todos(1, ["a", "b"], 11, _at(5)))
    stored = _do(redis, reminders.list_todos(1))
    assert _do(redis, reminders.remove_todo(1, stored[0][1])) is True
    assert _do(redis, reminders.remove_todo(1, stored[0][1])) is False
    assert _todo_texts(redis, 1) == ["b"]


def test_to_dos_never_go_off_and_do_not_show_as_reminders():
    redis = _MemoryRedis()
    _do(redis, reminders.add_todos(1, ["buy milk"], 11, _at(5)))
    assert _do(redis, reminders.pop_due_reminders(now_utc=datetime(2030, 1, 1, tzinfo=timezone.utc))) == []
    redis.values["chronobot:moved"] = "1"
    assert _listed(redis, 1) == []


def test_one_to_do_that_cannot_be_read_does_not_hide_the_others():
    redis = _MemoryRedis()
    _do(redis, reminders.add_todos(1, ["fine"], 11, _at(5)))
    redis.sets["chronobot:t:1"]["not json"] = _at(6).timestamp()
    assert _todo_texts(redis, 1) == ["fine"]
