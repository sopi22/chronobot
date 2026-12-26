"""Tests for the Vercel serverless webhook entrypoint (api/index.py).

Uses Flask's test client and mocks telegram.Bot.send_message -- no real
network call to Telegram happens here, same offline-testable spirit as
tests/test_bot.py."""
from __future__ import annotations

from datetime import datetime
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

import pytest

from api.index import app


@pytest.fixture(autouse=True)
def env(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123456:fake-token-not-real")
    monkeypatch.setenv("WEBHOOK_SECRET_TOKEN", "test-secret")
    monkeypatch.setenv("DEFAULT_TIMEZONE", "Asia/Manila")
    monkeypatch.setenv("CRON_SECRET", "test-cron-secret")


@pytest.fixture(autouse=True)
def own_zone():
    """The chat's own time zone is read from storage for every message that
    has a time in it. In these tests the chat has chosen none, unless a test
    sets own_zone.return_value."""
    with patch("api.index.reminders.get_zone", new_callable=AsyncMock, return_value=None) as get_zone:
        yield get_zone


@pytest.fixture(autouse=True)
def same_time():
    """Before a reminder is saved, the bot looks for others at the same
    time. In these tests there are none, unless a test sets same_time.return_value."""
    with patch("api.index.reminders.texts_at", new_callable=AsyncMock, return_value=[]) as texts_at:
        yield texts_at


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    """The pause before a second try of a failed answer is not waited out in tests."""
    pauses = []

    async def pause(seconds):
        pauses.append(seconds)

    monkeypatch.setattr("api.index.asyncio.sleep", pause)
    return pauses


@pytest.fixture
def client():
    app.config.update(TESTING=True)
    return app.test_client()


def _update(text: str, chat_id: int = 999) -> dict:
    return {
        "update_id": 1,
        "message": {
            "message_id": 1,
            "date": 0,
            "chat": {"id": chat_id, "type": "private"},
            "text": text,
        },
    }


def _post(client, text: str, secret: str = "test-secret"):
    headers = {}
    if secret is not None:
        headers["X-Telegram-Bot-Api-Secret-Token"] = secret
    return client.post("/api/webhook", json=_update(text), headers=headers)


class TestSecretTokenGuard:
    def test_missing_secret_token_rejected(self, client):
        resp = _post(client, "1pm", secret=None)
        assert resp.status_code == 403

    def test_wrong_secret_token_rejected(self, client):
        resp = _post(client, "1pm", secret="wrong")
        assert resp.status_code == 403

    def test_a_secret_with_letters_outside_plain_english_is_rejected_not_an_error(self, client):
        # compare_digest refuses text that is not plain ASCII with an error;
        # a caller must get 403 for it, not a crash (500).
        resp = client.post("/api/webhook", json=_update("1pm"), headers={"X-Telegram-Bot-Api-Secret-Token": "se\u00f1al"})
        assert resp.status_code == 403
        resp = client.post("/api/check-reminders?token=se%C3%B1al")
        assert resp.status_code == 403


class TestCommands:
    def test_start_command(self, client):
        with patch("api.index.Bot.send_message", new_callable=AsyncMock) as send:
            resp = _post(client, "/start")
            assert resp.status_code == 200
            send.assert_awaited_once()
            args, kwargs = send.await_args
            assert "never guesses" not in "".join(str(a) for a in args)  # sanity: not About text
            assert 999 in args or kwargs.get("chat_id") == 999

    def test_about_command(self, client):
        with patch("api.index.Bot.send_message", new_callable=AsyncMock) as send:
            _post(client, "/about")
            send.assert_awaited_once()

    def test_help_menu_and_start_each_have_their_own_text(self, client, own_zone):
        from bot.bot import HELP_TEXT, MENU_TEXT, START_TEXT

        for text, want in [
            ("/help", HELP_TEXT), ("/help@ChronoSopiBot", HELP_TEXT), ("/HELP", HELP_TEXT),
            ("/menu", MENU_TEXT), ("/menu@ChronoSopiBot", MENU_TEXT), ("/start", START_TEXT),
        ]:
            with patch("api.index.Bot.send_message", new_callable=AsyncMock) as send:
                resp = _post(client, text)
                assert resp.status_code == 200
                send.assert_awaited_once_with(999, want)   # two arguments only: plain text, no Markdown or HTML mode
        own_zone.assert_not_awaited()                      # and nothing is read from storage for them

    def test_unknown_command_gets_a_short_answer(self, client):
        from bot.bot import UNKNOWN_COMMAND_TEXT

        with patch("api.index.Bot.send_message", new_callable=AsyncMock) as send:
            resp = _post(client, "/foo")
            assert resp.status_code == 200
            send.assert_awaited_once_with(999, UNKNOWN_COMMAND_TEXT)


def _post_update(client, update: dict):
    return client.post("/api/webhook", json=update, headers={"X-Telegram-Bot-Api-Secret-Token": "test-secret"})


def _message(chat_type: str = "private", **content) -> dict:
    return {"message_id": 1, "date": 0, "chat": {"id": 999, "type": chat_type}, **content}


_PHOTO = {"photo": [{"file_id": "f", "file_unique_id": "u", "width": 10, "height": 10}]}
_VOICE = {"voice": {"file_id": "f", "file_unique_id": "u", "duration": 2}}
_STICKER = {"sticker": {"file_id": "f", "file_unique_id": "u", "width": 10, "height": 10, "is_animated": False, "is_video": False, "type": "regular"}}


class TestNotAPlainTextMessage:
    @pytest.mark.parametrize("content", [_PHOTO, _VOICE, _STICKER], ids=["photo", "voice", "sticker"])
    def test_photo_voice_or_sticker_is_told_text_only(self, client, content):
        from bot.bot import TEXT_ONLY_TEXT

        with patch("api.index.Bot.send_message", new_callable=AsyncMock) as send:
            resp = _post_update(client, {"update_id": 1, "message": _message(**content)})
        assert resp.status_code == 200
        send.assert_awaited_once_with(999, TEXT_ONLY_TEXT)

    def test_edited_message_is_told_to_send_again_and_sets_no_reminder(self, client):
        from bot.bot import EDITED_TEXT

        with (
            patch("api.index.Bot.send_message", new_callable=AsyncMock) as send,
            patch("api.index.reminders.store_reminder", new_callable=AsyncMock) as store,
        ):
            resp = _post_update(client, {"update_id": 1, "edited_message": _message(text="call mom tomorrow at 5pm", edit_date=1)})
        assert resp.status_code == 200
        send.assert_awaited_once_with(999, EDITED_TEXT)
        store.assert_not_awaited()

    def test_in_a_group_a_photo_or_an_edit_gets_no_answer(self, client):
        with patch("api.index.Bot.send_message", new_callable=AsyncMock) as send:
            _post_update(client, {"update_id": 1, "message": _message("group", **_PHOTO)})
            _post_update(client, {"update_id": 2, "edited_message": _message("supergroup", text="5pm", edit_date=1)})
        send.assert_not_awaited()

    def test_an_update_that_is_not_a_message_is_left_alone(self, client):
        with patch("api.index.Bot.send_message", new_callable=AsyncMock) as send:
            resp = _post_update(client, {"update_id": 1, "channel_post": _message("channel", text="5pm")})
            assert resp.status_code == 200
            resp = _post_update(client, {"update_id": 2})
            assert resp.status_code == 200
        send.assert_not_awaited()


class TestTimeMessages:
    def test_normalized_time_reply(self, client):
        with (
            patch("api.index.Bot.send_message", new_callable=AsyncMock) as send,
            patch("api.index.reminders.store_reminder", new_callable=AsyncMock) as store,
        ):
            _post(client, "5pm call mom")
            send.assert_awaited_once()
            _, kwargs = send.await_args
            text = kwargs.get("text") or send.await_args.args[-1]
            assert "call mom" in text
            assert "17:00" in text
            # A NORMALIZED time is schedulable -- it should have been stored
            # as a reminder, not just echoed back as a confirmation.
            store.assert_awaited_once()
            reminder = store.await_args.args[0]
            assert reminder.chat_id == 999
            assert reminder.description == "call mom"

    def test_clarify_time_reply(self, client):
        with (
            patch("api.index.Bot.send_message", new_callable=AsyncMock) as send,
            patch("api.index.reminders.store_reminder", new_callable=AsyncMock) as store,
        ):
            _post(client, "154")
            send.assert_awaited_once()
            _, kwargs = send.await_args
            text = kwargs.get("text") or send.await_args.args[-1]
            assert "01:54" in text
            assert "13:54" in text
            # Ambiguous -- there is no single time to schedule against.
            store.assert_not_awaited()

    def test_on_and_tomorrow_phrasing_schedules_correctly(self, client):
        with (
            patch("api.index.Bot.send_message", new_callable=AsyncMock) as send,
            patch("api.index.reminders.store_reminder", new_callable=AsyncMock) as store,
        ):
            _post(client, "wake me up at 7am tomorrow")
            send.assert_awaited_once()
            store.assert_awaited_once()
            reminder = store.await_args.args[0]
            assert reminder.description == "wake me up"
            # force_tomorrow means the stored fire time is strictly after
            # "now" by at least several hours no matter when this test
            # actually runs -- a same-day 7am occurrence would be within
            # the next 24h either way, so check it landed on a distinct
            # calendar date from today in Asia/Manila (the test default_tz).
            from datetime import datetime
            from zoneinfo import ZoneInfo

            fire_local = reminder.fire_at_utc.astimezone(ZoneInfo("Asia/Manila"))
            now_local = datetime.now(ZoneInfo("Asia/Manila"))
            assert fire_local.date() > now_local.date()


    @pytest.mark.parametrize(
        "text",
        [
            "remind me to re schedule my appointment at 11:59 pm today",
            "remind me to re schedule my appointment at 2359H today",
        ],
    )
    def test_today_and_hours_suffix_schedule_today(self, client, text):
        # The exact phrasings that failed in real use on 2026-10-25.
        # 23:59 is still ahead "today" unless the suite runs in that minute.
        from datetime import datetime
        from zoneinfo import ZoneInfo

        with (
            patch("api.index.Bot.send_message", new_callable=AsyncMock) as send,
            patch("api.index.reminders.store_reminder", new_callable=AsyncMock) as store,
        ):
            _post(client, text)
            send.assert_awaited_once()
            store.assert_awaited_once()
            reminder = store.await_args.args[0]
            assert reminder.description == "remind me to re schedule my appointment"
            fire_local = reminder.fire_at_utc.astimezone(ZoneInfo("Asia/Manila"))
            assert fire_local.date() == datetime.now(ZoneInfo("Asia/Manila")).date()
            assert (fire_local.hour, fire_local.minute) == (23, 59)

    def test_today_time_already_passed_is_refused(self, client):
        with (
            patch("api.index.Bot.send_message", new_callable=AsyncMock) as send,
            patch("api.index.reminders.store_reminder", new_callable=AsyncMock) as store,
        ):
            _post(client, "call the agent at 12:00 am today")
            store.assert_not_awaited()
            text = send.await_args.kwargs.get("text") or send.await_args.args[-1]
            assert text == "❌ That time has already passed. Send a later date or time."


class TestCheckReminders:
    def _hit(self, client, token: str | None = "test-cron-secret"):
        url = "/api/check-reminders" + (f"?token={token}" if token is not None else "")
        return client.post(url)

    def test_secret_in_header_works(self, client):
        with patch("api.index.reminders.pop_due_reminders", new_callable=AsyncMock, return_value=[]):
            resp = client.post("/api/check-reminders", headers={"Authorization": "Bearer test-cron-secret"})
        assert resp.status_code == 200

    def test_wrong_secret_in_header_rejected(self, client):
        resp = client.post("/api/check-reminders", headers={"Authorization": "Bearer wrong"})
        assert resp.status_code == 403

    def test_missing_token_rejected(self, client):
        resp = self._hit(client, token=None)
        assert resp.status_code == 403

    def test_wrong_token_rejected(self, client):
        resp = self._hit(client, token="wrong")
        assert resp.status_code == 403

    def test_fires_due_reminders_and_reports_count(self, client):
        from reminders import Reminder
        from datetime import datetime, timezone

        due = [
            Reminder(chat_id=111, description="water the plants", fire_at_utc=datetime.now(timezone.utc)),
            Reminder(chat_id=222, description="call mom", fire_at_utc=datetime.now(timezone.utc)),
        ]
        with (
            patch("api.index.Bot.send_message", new_callable=AsyncMock) as send,
            patch("api.index.reminders.pop_due_reminders", new_callable=AsyncMock, return_value=due) as pop,
        ):
            resp = self._hit(client)
            assert resp.status_code == 200
            assert resp.get_json() == {"sent": 2}
            pop.assert_awaited_once()
            assert send.await_count == 2
            sent_chat_ids = {c.args[0] for c in send.await_args_list}
            assert sent_chat_ids == {111, 222}

    def test_nothing_due_sends_nothing(self, client):
        with (
            patch("api.index.Bot.send_message", new_callable=AsyncMock) as send,
            patch("api.index.reminders.pop_due_reminders", new_callable=AsyncMock, return_value=[]),
        ):
            resp = self._hit(client)
            assert resp.status_code == 200
            assert resp.get_json() == {"sent": 0}
            send.assert_not_awaited()

    def test_one_failed_send_does_not_block_the_rest_of_the_batch(self, client):
        # A dead chat must not crash the whole check: other due reminders
        # sharing this tick still need to fire. The dead one is not kept:
        # trying again cannot help.
        from reminders import Reminder
        from datetime import datetime, timezone
        from telegram.error import BadRequest

        due = [
            Reminder(chat_id=111, description="dead chat", fire_at_utc=datetime.now(timezone.utc)),
            Reminder(chat_id=222, description="call mom", fire_at_utc=datetime.now(timezone.utc)),
        ]
        with (
            patch(
                "api.index.Bot.send_message",
                new_callable=AsyncMock,
                side_effect=[BadRequest("Chat not found"), None],
            ) as send,
            patch("api.index.reminders.pop_due_reminders", new_callable=AsyncMock, return_value=due),
            patch("api.index.reminders.store_reminder", new_callable=AsyncMock) as store,
        ):
            resp = self._hit(client)
            assert resp.status_code == 200
            # Only the successful send counts -- not a 500, not silently
            # claiming both went out.
            assert resp.get_json() == {"sent": 1}
            assert send.await_count == 2
            store.assert_not_awaited()


class TestDateMessages:
    def test_date_and_time_schedule_that_exact_minute(self, client):
        from datetime import datetime
        from zoneinfo import ZoneInfo

        with (
            patch("api.index.Bot.send_message", new_callable=AsyncMock) as send,
            patch("api.index.reminders.store_reminder", new_callable=AsyncMock) as store,
        ):
            _post(client, "remind me to study C# on June 2, 2030 at 9am")
            store.assert_awaited_once()
            reminder = store.await_args.args[0]
            assert reminder.description == "remind me to study C#"
            assert reminder.fire_at_utc == datetime(2030, 6, 2, 9, 0, tzinfo=ZoneInfo("Asia/Manila"))
            text = send.await_args.args[-1]
            assert "on Sun 2 Jun 2030 at 09:00" in text
            assert "I'll message you here" in text

    def test_question_stores_nothing(self, client):
        with (
            patch("api.index.Bot.send_message", new_callable=AsyncMock) as send,
            patch("api.index.reminders.store_reminder", new_callable=AsyncMock) as store,
        ):
            _post(client, "call mom 2/6/2030 at 1pm")
            store.assert_not_awaited()
            text = send.await_args.args[-1]
            assert "call mom 2030-06-02 at 1300" in text
            assert "call mom 2030-02-06 at 1300" in text

    def test_refusal_stores_nothing(self, client):
        with (
            patch("api.index.Bot.send_message", new_callable=AsyncMock) as send,
            patch("api.index.reminders.store_reminder", new_callable=AsyncMock) as store,
        ):
            _post(client, "dentist February 30 at 9am")
            store.assert_not_awaited()
            assert "does not exist" in send.await_args.args[-1]


class TestSendingManyReminders:
    def _due(self, count):
        from datetime import datetime, timezone
        from reminders import Reminder

        return [Reminder(chat_id=i, description=f"r{i}", fire_at_utc=datetime.now(timezone.utc)) for i in range(count)]

    def test_sends_in_groups_with_a_pause_between(self, client):
        with (
            patch("api.index.Bot.send_message", new_callable=AsyncMock) as send,
            patch("api.index.reminders.pop_due_reminders", new_callable=AsyncMock, return_value=self._due(60)),
            patch("api.index.asyncio.sleep", new_callable=AsyncMock) as sleep,
        ):
            resp = client.post("/api/check-reminders", headers={"Authorization": "Bearer test-cron-secret"})
        assert resp.get_json() == {"sent": 60}
        assert send.await_count == 60
        assert sleep.await_count == 2  # groups of 25, 25 and 10

    def test_rate_limited_reminder_is_put_back(self, client):
        from telegram.error import RetryAfter

        due = self._due(2)
        with (
            patch("api.index.Bot.send_message", new_callable=AsyncMock, side_effect=[RetryAfter(3), None]),
            patch("api.index.reminders.pop_due_reminders", new_callable=AsyncMock, return_value=due),
            patch("api.index.reminders.store_reminder", new_callable=AsyncMock) as store,
        ):
            resp = client.post("/api/check-reminders", headers={"Authorization": "Bearer test-cron-secret"})
        assert resp.get_json() == {"sent": 1}
        store.assert_awaited_once_with(due[0])

    @pytest.mark.parametrize("error_name", ["TimedOut", "NetworkError", "TelegramError"])
    def test_a_passing_failure_keeps_the_reminder_for_the_next_check(self, client, error_name):
        # The reminder is already out of storage when the send is tried. A
        # time out or a network fault is not the reminder's fault: it goes
        # back, and the next minute check sends it.
        import telegram.error

        error = getattr(telegram.error, error_name)("the line dropped")
        due = self._due(2)
        with (
            patch("api.index.Bot.send_message", new_callable=AsyncMock, side_effect=[error, None]),
            patch("api.index.reminders.pop_due_reminders", new_callable=AsyncMock, return_value=due),
            patch("api.index.reminders.store_reminder", new_callable=AsyncMock) as store,
        ):
            resp = client.post("/api/check-reminders", headers={"Authorization": "Bearer test-cron-secret"})
        assert resp.status_code == 200
        assert resp.get_json() == {"sent": 1}
        store.assert_awaited_once_with(due[0])

    @pytest.mark.parametrize("error_name", ["Forbidden", "BadRequest"])
    def test_blocked_bot_or_missing_chat_is_not_kept(self, client, error_name):
        import telegram.error

        error = getattr(telegram.error, error_name)("bot was blocked by the user")
        with (
            patch("api.index.Bot.send_message", new_callable=AsyncMock, side_effect=[error, None]),
            patch("api.index.reminders.pop_due_reminders", new_callable=AsyncMock, return_value=self._due(2)),
            patch("api.index.reminders.store_reminder", new_callable=AsyncMock) as store,
        ):
            resp = client.post("/api/check-reminders", headers={"Authorization": "Bearer test-cron-secret"})
        assert resp.get_json() == {"sent": 1}
        store.assert_not_awaited()

    def test_a_reminder_that_keeps_failing_is_given_up_after_an_hour(self, client):
        from datetime import datetime, timedelta, timezone
        from reminders import Reminder
        from telegram.error import RetryAfter, TimedOut

        now = datetime.now(timezone.utc)
        fresh = Reminder(chat_id=1, description="59 minutes late", fire_at_utc=now - timedelta(minutes=59))
        old = Reminder(chat_id=2, description="61 minutes late", fire_at_utc=now - timedelta(minutes=61))
        old_too = Reminder(chat_id=3, description="61 minutes late, rate limit", fire_at_utc=now - timedelta(minutes=61))
        with (
            patch("api.index.Bot.send_message", new_callable=AsyncMock, side_effect=[TimedOut(), TimedOut(), RetryAfter(3)]),
            patch("api.index.reminders.pop_due_reminders", new_callable=AsyncMock, return_value=[fresh, old, old_too]),
            patch("api.index.reminders.store_reminder", new_callable=AsyncMock) as store,
        ):
            resp = client.post("/api/check-reminders", headers={"Authorization": "Bearer test-cron-secret"})
        assert resp.get_json() == {"sent": 0}
        store.assert_awaited_once_with(fresh)

    def test_storage_down_while_putting_back_does_not_stop_the_other_sends(self, client):
        import httpx
        from telegram.error import TimedOut

        with (
            patch("api.index.Bot.send_message", new_callable=AsyncMock, side_effect=[TimedOut(), None]),
            patch("api.index.reminders.pop_due_reminders", new_callable=AsyncMock, return_value=self._due(2)),
            patch("api.index.reminders.store_reminder", new_callable=AsyncMock, side_effect=httpx.ConnectError("down")),
        ):
            resp = client.post("/api/check-reminders", headers={"Authorization": "Bearer test-cron-secret"})
        assert resp.status_code == 200
        assert resp.get_json() == {"sent": 1}


class TestWhenSomethingIsDown:
    @pytest.mark.parametrize("fault", ["network", "redis_error", "not_configured"])
    def test_storage_down_the_user_is_told_it_was_not_saved(self, client, fault):
        import httpx

        import reminders
        from api.index import NOT_SAVED_TEXT

        error = {
            "network": httpx.ConnectTimeout("slow"),
            "redis_error": RuntimeError("Redis error: READONLY"),
            "not_configured": reminders.RedisNotConfigured("no credentials"),
        }[fault]
        with (
            patch("api.index.Bot.send_message", new_callable=AsyncMock) as send,
            patch("api.index.reminders.store_reminder", new_callable=AsyncMock, side_effect=error),
        ):
            resp = _post(client, "call mom tomorrow at 5pm")
        # 200, so Telegram does not send the same message again and again
        assert resp.status_code == 200
        send.assert_awaited_once_with(999, NOT_SAVED_TEXT)

    def test_answer_cannot_be_sent_after_saving_telegram_is_not_asked_to_resend(self, client):
        # The reminder is saved, then the confirmation times out. A 500 here
        # makes Telegram send the message again: "in 10 minutes" would then be
        # saved a second time, counted from the resend.
        from telegram.error import TimedOut

        with (
            patch("api.index.Bot.send_message", new_callable=AsyncMock, side_effect=TimedOut()),
            patch("api.index.reminders.store_reminder", new_callable=AsyncMock) as store,
        ):
            resp = _post(client, "call mom tomorrow at 5pm")
        assert resp.status_code == 200
        store.assert_awaited_once()

    def test_answer_to_a_command_cannot_be_sent_is_not_an_error_either(self, client):
        from telegram.error import NetworkError

        with patch("api.index.Bot.send_message", new_callable=AsyncMock, side_effect=NetworkError("down")):
            resp = _post(client, "/start")
        assert resp.status_code == 200


class TestPendingAndCancel:
    @staticmethod
    def _stored(*texts):
        from datetime import datetime, timezone

        import reminders

        when = datetime(2027, 6, 3, 5, 0, tzinfo=timezone.utc)  # 13:00 in Manila
        return [reminders.Reminder(999, text, when, message_id=n, raw=f"raw {n}") for n, text in enumerate(texts)]

    def _send(self, client, text, stored, cancel_result=True):
        with (
            patch("api.index.Bot.send_message", new_callable=AsyncMock) as send,
            patch("api.index.reminders.list_reminders", new_callable=AsyncMock, return_value=stored) as listed,
            patch("api.index.reminders.cancel_reminder", new_callable=AsyncMock, return_value=cancel_result) as cancel,
            patch("api.index.reminders.store_reminder", new_callable=AsyncMock) as store,
        ):
            resp = _post(client, text)
        assert resp.status_code == 200
        store.assert_not_awaited()
        listed.assert_awaited_once_with(999)
        send.assert_awaited_once()
        return send.await_args.args[-1], cancel

    def test_pending_lists_this_chats_reminders(self, client):
        reply, cancel = self._send(client, "/pending", self._stored("call mom", "pay rent"))
        assert reply.splitlines()[:4] == [
            "Your reminders (2), times in Asia/Manila:",
            "Thu 3 Jun 2027, 13:00",
            "  1. call mom",
            "  2. pay rent",
        ]
        cancel.assert_not_awaited()

    def test_cancel_removes_the_numbered_one_and_names_it(self, client):
        stored = self._stored("call mom", "pay rent")
        reply, cancel = self._send(client, "/cancel 2", stored)
        cancel.assert_awaited_once_with(stored[1])
        assert reply.startswith("Cancelled: 'pay rent' on Thu 3 Jun 2027 at 13:00 (Asia/Manila).")
        assert reply.endswith("  • pay rent 2027-06-03 at 1300")

    def test_cancel_with_a_wrong_number_removes_nothing(self, client):
        from bot.bot import CANCEL_USAGE_TEXT

        assert CANCEL_USAGE_TEXT.startswith("Send /cancel")
        for text, want in [("/cancel all", "I cancel one reminder at a time"), ("/cancel zzz", "No reminder has 'zzz'.")]:
            reply, cancel = self._send(client, text, self._stored("call mom"))
            assert reply.startswith(want)
            cancel.assert_not_awaited()
        reply, cancel = self._send(client, "/cancel 5", self._stored("call mom"))
        assert reply.startswith("There is no reminder 5. You have 1 reminder:")
        cancel.assert_not_awaited()

    def test_cancel_a_reminder_that_went_off_a_moment_ago(self, client):
        from bot.bot import JUST_WENT_OFF_TEXT

        reply, _ = self._send(client, "/cancel 1", self._stored("call mom"), cancel_result=False)
        assert reply == JUST_WENT_OFF_TEXT

    @pytest.mark.parametrize("text", ["/pending", "/cancel 1"])
    def test_storage_down_gets_an_answer_and_no_error(self, client, text):
        import httpx

        from bot.bot import LIST_NOT_READ_TEXT

        with (
            patch("api.index.Bot.send_message", new_callable=AsyncMock) as send,
            patch("api.index.reminders.list_reminders", new_callable=AsyncMock, side_effect=httpx.ConnectTimeout("slow")),
        ):
            resp = _post(client, text)
        assert resp.status_code == 200
        send.assert_awaited_once_with(999, LIST_NOT_READ_TEXT)

    def test_a_new_reminder_remembers_which_message_asked_for_it(self, client):
        with (
            patch("api.index.Bot.send_message", new_callable=AsyncMock),
            patch("api.index.reminders.store_reminder", new_callable=AsyncMock) as store,
        ):
            _post(client, "call mom tomorrow at 5pm")
        assert store.await_args.args[0].message_id == 1


class TestTimezone:
    def test_a_reminder_uses_the_zone_the_chat_chose(self, client, own_zone):
        from datetime import datetime, timezone

        own_zone.return_value = "Europe/Oslo"
        with (
            patch("api.index.Bot.send_message", new_callable=AsyncMock) as send,
            patch("api.index.reminders.store_reminder", new_callable=AsyncMock) as store,
        ):
            _post(client, "call mom 2028-06-02 at 1700 LT")
        assert send.await_args.args[-1].startswith("✅ 'call mom' on Fri 2 Jun 2028 at 17:00 (Europe/Oslo)")
        # 17:00 in Oslo in summer is 15:00 UTC (it would be 09:00 UTC in Manila)
        assert store.await_args.args[0].fire_at_utc == datetime(2028, 6, 2, 15, 0, tzinfo=timezone.utc)

    def test_pending_shows_times_in_the_chats_zone(self, client, own_zone):
        own_zone.return_value = "Europe/Oslo"
        stored = TestPendingAndCancel._stored("call mom")
        with (
            patch("api.index.Bot.send_message", new_callable=AsyncMock) as send,
            patch("api.index.reminders.list_reminders", new_callable=AsyncMock, return_value=stored),
        ):
            _post(client, "/pending")
        assert send.await_args.args[-1].splitlines()[:2] == [
            "Your reminders (1), times in Europe/Oslo:",
            "Thu 3 Jun 2027, 07:00",
        ]

    def test_setting_a_zone_saves_it_for_this_chat(self, client):
        with (
            patch("api.index.Bot.send_message", new_callable=AsyncMock) as send,
            patch("api.index.reminders.set_zone", new_callable=AsyncMock) as set_zone,
        ):
            _post(client, "/timezone Oslo")
        set_zone.assert_awaited_once_with(999, "Europe/Oslo")
        assert send.await_args.args[-1].startswith("Your time zone is now Europe/Oslo.")

    @pytest.mark.parametrize("text", ["/timezone", "/timezone xyzzy", "/timezone +5:30"])
    def test_showing_or_a_zone_it_cannot_read_saves_nothing(self, client, text):
        with (
            patch("api.index.Bot.send_message", new_callable=AsyncMock) as send,
            patch("api.index.reminders.set_zone", new_callable=AsyncMock) as set_zone,
        ):
            _post(client, text)
        set_zone.assert_not_awaited()
        send.assert_awaited_once()

    def test_zone_cannot_be_read_no_reminder_is_set_in_the_wrong_zone(self, client, own_zone):
        import httpx

        from bot.bot import SETTINGS_NOT_READ_TEXT

        own_zone.side_effect = httpx.ConnectTimeout("slow")
        with (
            patch("api.index.Bot.send_message", new_callable=AsyncMock) as send,
            patch("api.index.reminders.store_reminder", new_callable=AsyncMock) as store,
        ):
            resp = _post(client, "call mom tomorrow at 5pm")
        assert resp.status_code == 200
        store.assert_not_awaited()
        send.assert_awaited_once_with(999, SETTINGS_NOT_READ_TEXT)

    def test_zone_cannot_be_saved_says_so(self, client):
        import httpx

        with (
            patch("api.index.Bot.send_message", new_callable=AsyncMock) as send,
            patch("api.index.reminders.set_zone", new_callable=AsyncMock, side_effect=httpx.ConnectTimeout("slow")),
        ):
            resp = _post(client, "/timezone Oslo")
        assert resp.status_code == 200
        assert send.await_args.args[-1].startswith("I could not save your time zone")

    def test_a_saved_zone_this_computer_does_not_know_falls_back_to_the_default(self, client, own_zone):
        own_zone.return_value = "Mars/Olympus_Mons"
        with (
            patch("api.index.Bot.send_message", new_callable=AsyncMock) as send,
            patch("api.index.reminders.store_reminder", new_callable=AsyncMock),
        ):
            _post(client, "call mom 2028-06-02 at 1700 LT")
        assert "(Asia/Manila)" in send.await_args.args[-1]

    def test_help_does_not_read_the_zone(self, client, own_zone):
        with patch("api.index.Bot.send_message", new_callable=AsyncMock):
            _post(client, "/help")
        own_zone.assert_not_awaited()


class TestButtons:
    @staticmethod
    def _tap(data, text="⏰ Reminder: call mom", with_message=True):
        message = {"message_id": 77, "date": 1798333200, "chat": {"id": 999, "type": "private"}, "text": text}
        if not with_message:
            # what Telegram sends for a message that is too old
            message = {"message_id": 77, "date": 0, "chat": {"id": 999, "type": "private"}}
        return {
            "update_id": 5,
            "callback_query": {
                "id": "tap-1",
                "from": {"id": 999, "is_bot": False, "first_name": "S"},
                "chat_instance": "c",
                "data": data,
                "message": message,
            },
        }

    def _post_tap(self, client, update, store_error=None):
        with (
            patch("api.index.Bot.send_message", new_callable=AsyncMock) as send,
            patch("api.index.Bot.edit_message_text", new_callable=AsyncMock) as edit,
            patch("api.index.Bot.answer_callback_query", new_callable=AsyncMock) as answer,
            patch("api.index.reminders.store_reminder", new_callable=AsyncMock, side_effect=store_error) as store,
        ):
            resp = _post_update(client, update)
        assert resp.status_code == 200
        send.assert_not_awaited()
        return edit, answer, store

    def test_a_reminder_goes_out_with_three_buttons(self, client):
        from datetime import datetime, timezone

        from reminders import Reminder

        when = datetime(2026, 12, 14, 1, 0, tzinfo=timezone.utc)
        with (
            patch("api.index.Bot.send_message", new_callable=AsyncMock) as send,
            patch("api.index.reminders.pop_due_reminders", new_callable=AsyncMock, return_value=[Reminder(999, "call mom", when)]),
        ):
            client.post("/api/check-reminders", headers={"Authorization": "Bearer test-cron-secret"})
        assert send.await_args.args == (999, "⏰ Reminder: call mom")
        row = send.await_args.kwargs["reply_markup"].inline_keyboard[0]
        assert [b.text for b in row] == ["Done", "Snooze 10 min", "Tomorrow"]
        assert [b.callback_data for b in row] == [f"{kind}:{int(when.timestamp())}" for kind in ("done", "snooze", "tomorrow")]

    def test_done_rewrites_the_message_and_saves_nothing(self, client):
        edit, answer, store = self._post_tap(client, self._tap("done:1798333200"))
        store.assert_not_awaited()
        edit.assert_awaited_once_with("✅ Done: call mom", chat_id=999, message_id=77)
        answer.assert_awaited_once()

    def test_snooze_saves_the_same_text_for_ten_minutes_later(self, client):
        from datetime import datetime, timedelta, timezone

        edit, answer, store = self._post_tap(client, self._tap("snooze:1798333200"))
        saved = store.await_args.args[0]
        assert (saved.chat_id, saved.description, saved.message_id) == (999, "call mom", 77)
        ahead = saved.fire_at_utc - datetime.now(timezone.utc)
        assert timedelta(minutes=9) <= ahead <= timedelta(minutes=10)
        assert edit.await_args.args[0].startswith("😴 Snoozed: call mom\nI'll remind you again on ")
        answer.assert_awaited_once()

    def test_tomorrow_uses_the_chats_own_zone(self, client, own_zone):
        own_zone.return_value = "Europe/Oslo"
        edit, _, store = self._post_tap(client, self._tap("tomorrow:1798333200"))
        assert store.await_args.args[0].fire_at_utc.astimezone(ZoneInfo("Europe/Oslo")).strftime("%H:%M") == (
            datetime.fromtimestamp(1798333200, ZoneInfo("Europe/Oslo")).strftime("%H:%M")
        )
        assert "(Europe/Oslo)" in edit.await_args.args[0]

    @pytest.mark.parametrize("data", ["delete:1", "", "snooze:x"])
    def test_a_button_it_does_not_know_changes_nothing(self, client, data):
        from bot.bot import BUTTON_TOO_OLD_TEXT

        edit, answer, store = self._post_tap(client, self._tap(data))
        store.assert_not_awaited()
        edit.assert_not_awaited()
        answer.assert_awaited_once_with("tap-1", text=BUTTON_TOO_OLD_TEXT, show_alert=True)

    def test_a_message_too_old_to_read_gets_a_polite_answer(self, client):
        from bot.bot import BUTTON_TOO_OLD_TEXT

        edit, answer, store = self._post_tap(client, self._tap("snooze:1798333200", with_message=False))
        store.assert_not_awaited()
        edit.assert_not_awaited()
        answer.assert_awaited_once_with("tap-1", text=BUTTON_TOO_OLD_TEXT, show_alert=True)

    def test_a_tap_on_a_message_already_handled_changes_nothing(self, client):
        edit, _, store = self._post_tap(client, self._tap("snooze:1798333200", text="✅ Done: call mom"))
        store.assert_not_awaited()
        edit.assert_not_awaited()

    def test_storage_down_keeps_the_buttons_and_says_so(self, client):
        import httpx

        from bot.bot import BUTTON_NOT_SAVED_TEXT

        edit, answer, _ = self._post_tap(client, self._tap("snooze:1798333200"), store_error=httpx.ConnectTimeout("slow"))
        edit.assert_not_awaited()
        answer.assert_awaited_once_with("tap-1", text=BUTTON_NOT_SAVED_TEXT, show_alert=True)

    def test_the_message_cannot_be_rewritten_the_reminder_is_saved_anyway(self, client):
        from telegram.error import TimedOut

        with (
            patch("api.index.Bot.edit_message_text", new_callable=AsyncMock, side_effect=TimedOut()),
            patch("api.index.Bot.answer_callback_query", new_callable=AsyncMock),
            patch("api.index.reminders.store_reminder", new_callable=AsyncMock) as store,
        ):
            resp = _post_update(client, self._tap("snooze:1798333200"))
        assert resp.status_code == 200
        store.assert_awaited_once()


class TestRepeating:
    def test_a_repeating_reminder_is_stored_with_its_rule_clock_and_zone(self, client, own_zone):
        own_zone.return_value = "Europe/Oslo"
        with (
            patch("api.index.Bot.send_message", new_callable=AsyncMock) as send,
            patch("api.index.reminders.store_reminder", new_callable=AsyncMock) as store,
        ):
            _post(client, "take medicine every day at 8pm")
        saved = store.await_args.args[0]
        assert (saved.description, saved.repeat, saved.clock, saved.zone) == ("take medicine", "d", "20:00", "Europe/Oslo")
        assert send.await_args.args[-1].startswith("🔁 'take medicine' every day at 20:00 (Europe/Oslo).")

    def test_a_single_reminder_is_stored_without_them(self, client):
        with (
            patch("api.index.Bot.send_message", new_callable=AsyncMock),
            patch("api.index.reminders.store_reminder", new_callable=AsyncMock) as store,
        ):
            _post(client, "call mom tomorrow at 5pm")
        saved = store.await_args.args[0]
        assert (saved.repeat, saved.clock, saved.zone) == (None, None, None)

    def test_pending_and_cancel_show_the_series(self, client):
        from datetime import datetime, timezone

        import reminders

        series = reminders.Reminder(
            999, "take medicine", datetime(2027, 6, 3, 12, 0, tzinfo=timezone.utc), message_id=1, raw="raw",
            repeat="d", clock="20:00", zone="Asia/Manila",
        )
        with (
            patch("api.index.Bot.send_message", new_callable=AsyncMock) as send,
            patch("api.index.reminders.list_reminders", new_callable=AsyncMock, return_value=[series]),
            patch("api.index.reminders.cancel_reminder", new_callable=AsyncMock, return_value=True),
        ):
            _post(client, "/pending")
            _post(client, "/cancel 1")
        listed, cancelled = (call.args[-1] for call in send.await_args_list)
        assert "  1. take medicine (every day)" in listed
        assert cancelled.startswith("Cancelled: 'take medicine', every day at 20:00 (Asia/Manila). It will not come again.")


class TestSeveralReminders:
    def test_every_line_is_stored_and_one_answer_lists_them(self, client):
        with (
            patch("api.index.Bot.send_message", new_callable=AsyncMock) as send,
            patch("api.index.reminders.store_reminder", new_callable=AsyncMock) as store,
        ):
            _post(client, "call mom 2028-06-02 at 5pm\ncall dad 2028-06-02 at 6pm")
        assert [call.args[0].description for call in store.await_args_list] == ["call mom", "call dad"]
        send.assert_awaited_once()
        assert send.await_args.args[-1].startswith("2 reminders set:")

    def test_one_unclear_line_stores_nothing(self, client):
        with (
            patch("api.index.Bot.send_message", new_callable=AsyncMock) as send,
            patch("api.index.reminders.store_reminder", new_callable=AsyncMock) as store,
        ):
            _post(client, "call mom 2028-06-02 at 5pm\ncall dad 2028-06-02 at 5")
        store.assert_not_awaited()
        assert send.await_args.args[-1].startswith("I set nothing")

    def test_the_answer_says_when_that_time_is_already_taken(self, client, same_time):
        same_time.return_value = ["call dad"]
        with (
            patch("api.index.Bot.send_message", new_callable=AsyncMock) as send,
            patch("api.index.reminders.store_reminder", new_callable=AsyncMock),
        ):
            _post(client, "call mom 2028-06-02 at 5pm")
        assert "\nYou already have 'call dad' at that time.\n" in send.await_args.args[-1]
        same_time.assert_awaited_once()

    def test_looking_for_the_same_time_fails_the_reminder_is_saved_anyway(self, client, same_time):
        import httpx

        same_time.side_effect = httpx.ConnectTimeout("slow")
        with (
            patch("api.index.Bot.send_message", new_callable=AsyncMock) as send,
            patch("api.index.reminders.store_reminder", new_callable=AsyncMock) as store,
        ):
            _post(client, "call mom 2028-06-02 at 5pm")
        store.assert_awaited_once()
        assert send.await_args.args[-1].startswith("✅ 'call mom'")

    def test_storage_fails_halfway_the_answer_names_what_was_saved(self, client):
        import httpx

        with (
            patch("api.index.Bot.send_message", new_callable=AsyncMock) as send,
            patch("api.index.reminders.store_reminder", new_callable=AsyncMock, side_effect=[None, httpx.ConnectTimeout("slow")]),
        ):
            resp = _post(client, "call mom 2028-06-02 at 5pm\ncall dad 2028-06-02 at 6pm\ncall sis 2028-06-02 at 7pm")
        assert resp.status_code == 200
        assert send.await_args.args[-1] == (
            "I could not save all of them just now. Saved: 'call mom'. Not saved: 'call dad', 'call sis'. "
            "Please send only those again in a minute."
        )


class TestFindAndMove:
    def _send(self, client, text, stored, cancel_result=True, store_error=None):
        with (
            patch("api.index.Bot.send_message", new_callable=AsyncMock) as send,
            patch("api.index.reminders.list_reminders", new_callable=AsyncMock, return_value=stored),
            patch("api.index.reminders.cancel_reminder", new_callable=AsyncMock, return_value=cancel_result) as cancel,
            patch("api.index.reminders.store_reminder", new_callable=AsyncMock, side_effect=store_error) as store,
        ):
            resp = _post(client, text)
        assert resp.status_code == 200
        send.assert_awaited_once()
        return send.await_args.args[-1], store, cancel

    def test_cancel_by_a_word(self, client):
        stored = TestPendingAndCancel._stored("call mom", "pay rent")
        reply, _, cancel = self._send(client, "/cancel rent", stored)
        cancel.assert_awaited_once_with(stored[1])
        assert reply.startswith("Cancelled: 'pay rent'")

    def test_pending_with_a_word(self, client):
        reply, _, _ = self._send(client, "/pending rent", TestPendingAndCancel._stored("call mom", "pay rent"))
        assert reply.splitlines()[0] == "Your reminders with 'rent' (1 of 2), times in Asia/Manila:"
        assert "  2. pay rent" in reply and "call mom" not in reply

    def test_move_saves_the_new_time_first_then_takes_out_the_old_one(self, client):
        from datetime import timezone

        stored = TestPendingAndCancel._stored("call mom", "pay rent")   # both Thu 3 Jun 2027, 13:00 Manila
        order = []
        with (
            patch("api.index.Bot.send_message", new_callable=AsyncMock) as send,
            patch("api.index.reminders.list_reminders", new_callable=AsyncMock, return_value=stored),
            patch("api.index.reminders.store_reminder", new_callable=AsyncMock, side_effect=lambda r: order.append(("store", r))),
            patch("api.index.reminders.cancel_reminder", new_callable=AsyncMock, side_effect=lambda r: order.append(("cancel", r)) or True),
        ):
            _post(client, "/move 2 to 6pm")
        assert [step for step, _ in order] == ["store", "cancel"]
        new, old = order[0][1], order[1][1]
        assert old is stored[1]
        assert (new.description, new.message_id, new.chat_id) == ("pay rent", old.message_id, 999)
        assert new.fire_at_utc == datetime(2027, 6, 3, 10, 0, tzinfo=timezone.utc)   # 18:00 in Manila
        assert send.await_args.args[-1].splitlines() == [
            "Moved: 'pay rent' to Thu 3 Jun 2027 at 18:00 (Asia/Manila).",
            "Before: Thu 3 Jun 2027 at 13:00.",
        ]

    @pytest.mark.parametrize(
        "text, part",
        [
            ("/move rent to 6pm", "Send /move"), ("/move 2", "Send /move"),
            ("/move 9 to 6pm", "There is no reminder 9"), ("/move 2 to 6", "/move 2 2027-06-03 at 1800"),
            ("/move 2 to yesterday", "❌"),
        ],
    )
    def test_a_move_it_cannot_do_changes_nothing(self, client, text, part):
        reply, store, cancel = self._send(client, text, TestPendingAndCancel._stored("call mom", "pay rent"))
        assert part in reply
        store.assert_not_awaited()
        cancel.assert_not_awaited()

    def test_move_when_the_new_time_cannot_be_saved_leaves_the_old_one(self, client):
        import httpx

        from bot.bot import LIST_NOT_READ_TEXT

        reply, _, cancel = self._send(
            client, "/move 1 to 6pm", TestPendingAndCancel._stored("call mom"), store_error=httpx.ConnectTimeout("slow")
        )
        cancel.assert_not_awaited()
        assert reply == LIST_NOT_READ_TEXT

    def test_move_a_reminder_that_just_went_off_sets_it_again(self, client):
        reply, store, _ = self._send(client, "/move 1 to 6pm", TestPendingAndCancel._stored("call mom"), cancel_result=False)
        store.assert_awaited_once()
        assert reply.endswith("(It had just gone off at the old time. It is set again for the new one.)")

    def test_move_on_a_repeating_reminder_changes_the_series_and_takes_out_the_old_one(self, client):
        from datetime import timezone

        import reminders

        series = reminders.Reminder(
            999, "take medicine", datetime(2027, 6, 3, 12, 0, tzinfo=timezone.utc), message_id=7, raw="raw",
            repeat="d", clock="20:00", zone="Asia/Manila",
        )
        reply, store, cancel = self._send(client, "/move 1 to 9pm", [series])
        new = store.await_args.args[0]
        assert (new.description, new.repeat, new.clock, new.zone, new.message_id) == ("take medicine", "d", "21:00", "Asia/Manila", 7)
        cancel.assert_awaited_once_with(series)
        assert reply.startswith("Moved: 'take medicine' is now every day at 21:00 (Asia/Manila).")
        # its day cannot be moved: nothing is stored or taken out
        reply, store, cancel = self._send(client, "/move 1 Friday", [series])
        assert "Number 1 repeats (every day)" in reply
        store.assert_not_awaited()
        cancel.assert_not_awaited()

    def test_move_with_no_reminders(self, client):
        from bot.bot import NO_REMINDERS_TEXT

        reply, _, _ = self._send(client, "/move 1 to 6pm", [])
        assert reply == NO_REMINDERS_TEXT


class TestSecondTryForAFailedAnswer:
    """One send to Telegram timed out in the live test and the user got
    silence. Now a failed answer is tried once more, and if nothing was
    saved Telegram is asked to send the message again."""

    @staticmethod
    def _failure(kind="connect"):
        import httpx
        from telegram.error import NetworkError, TimedOut

        error = {"connect": TimedOut, "read": TimedOut, "refused connection": NetworkError, "pool": TimedOut}[kind]("failed")
        error.__cause__ = {
            "connect": httpx.ConnectTimeout, "read": httpx.ReadTimeout,
            "refused connection": httpx.ConnectError, "pool": httpx.PoolTimeout,
        }[kind]("failed")
        return error

    @staticmethod
    def _fresh(text):
        import time

        update = _update(text)
        update["message"]["date"] = int(time.time())
        return update

    def _post(self, client, text, send_results, age_seconds=0, **storage):
        import time

        update = self._fresh(text)
        update["message"]["date"] = int(time.time()) - age_seconds
        patches = {name: patch(f"api.index.reminders.{name}", new_callable=AsyncMock, **kw) for name, kw in storage.items()}
        with patch("api.index.Bot.send_message", new_callable=AsyncMock, side_effect=send_results) as send:
            for p in patches.values():
                p.start()
            try:
                resp = _post_update(client, update)
            finally:
                for p in patches.values():
                    p.stop()
        return resp, send

    def test_the_first_send_fails_and_the_second_one_brings_the_answer(self, client, no_waiting):
        resp, send = self._post(client, "call mom at 5", [self._failure("connect"), None])
        assert resp.status_code == 200
        assert send.await_count == 2
        assert send.await_args_list[0].args == send.await_args_list[1].args   # the same answer
        assert "could be 05:00 or 17:00" in send.await_args.args[-1]
        assert no_waiting == [1.0]

    @pytest.mark.parametrize("kind", ["connect", "refused connection", "pool"])
    def test_both_fail_and_nothing_was_saved_telegram_is_asked_to_send_it_again(self, client, kind):
        resp, send = self._post(client, "call mom at 5", [self._failure(kind), self._failure(kind)])
        assert resp.status_code == 503
        assert send.await_count == 2

    def test_both_fail_after_a_reminder_was_saved_it_is_not_asked_again(self, client):
        with patch("api.index.reminders.store_reminder", new_callable=AsyncMock) as store:
            resp, send = self._post(client, "call mom tomorrow at 5pm", [self._failure(), self._failure()])
        assert resp.status_code == 200
        store.assert_awaited_once()
        assert send.await_count == 2

    def test_a_time_out_while_waiting_for_the_reply_may_have_arrived_so_it_is_not_asked_again(self, client):
        resp, send = self._post(client, "call mom at 5", [self._failure("read"), self._failure("read")])
        assert resp.status_code == 200
        assert send.await_count == 2
        resp, _ = self._post(client, "call mom at 5", [self._failure("connect"), self._failure("read")])
        assert resp.status_code == 200

    @pytest.mark.parametrize("error_name", ["Forbidden", "BadRequest"])
    def test_a_blocked_bot_or_a_missing_chat_is_tried_once_and_not_asked_again(self, client, error_name):
        import telegram.error

        resp, send = self._post(client, "call mom at 5", [getattr(telegram.error, error_name)("no")])
        assert resp.status_code == 200
        assert send.await_count == 1

    def test_too_many_requests_waits_as_long_as_telegram_says_when_it_is_short(self, client, no_waiting):
        from telegram.error import RetryAfter

        resp, send = self._post(client, "call mom at 5", [RetryAfter(2), None])
        assert (resp.status_code, send.await_count, no_waiting) == (200, 2, [2.0])

    def test_too_many_requests_with_a_long_wait_is_left_to_telegram(self, client, no_waiting):
        from telegram.error import RetryAfter

        resp, send = self._post(client, "call mom at 5", [RetryAfter(30)])
        assert (resp.status_code, send.await_count, no_waiting) == (503, 1, [])

    def test_an_old_message_is_not_asked_again_so_it_cannot_come_back_without_end(self, client):
        resp, _ = self._post(client, "call mom at 5", [self._failure(), self._failure()], age_seconds=11 * 60)
        assert resp.status_code == 200
        resp, _ = self._post(client, "call mom at 5", [self._failure(), self._failure()], age_seconds=9 * 60)
        assert resp.status_code == 503

    def test_a_command_with_nothing_saved_is_asked_again(self, client):
        for text in ["/help", "/pending", "/timezone", "/timezone xyzzy"]:
            resp, _ = self._post(
                client, text, [self._failure(), self._failure()], list_reminders={"return_value": []},
            )
            assert resp.status_code == 503, text

    def test_a_cancel_or_a_new_zone_that_was_done_is_not_asked_again(self, client):
        stored = TestPendingAndCancel._stored("call mom")
        resp, _ = self._post(
            client, "/cancel 1", [self._failure(), self._failure()],
            list_reminders={"return_value": stored}, cancel_reminder={"return_value": True},
        )
        assert resp.status_code == 200
        resp, _ = self._post(client, "/timezone Oslo", [self._failure(), self._failure()], set_zone={})
        assert resp.status_code == 200
        # a /cancel that removed nothing may come again
        resp, _ = self._post(
            client, "/cancel 9", [self._failure(), self._failure()], list_reminders={"return_value": stored},
        )
        assert resp.status_code == 503

    def test_half_of_several_reminders_saved_is_not_asked_again(self, client):
        import httpx

        with patch("api.index.reminders.store_reminder", new_callable=AsyncMock, side_effect=[None, httpx.ConnectTimeout("slow")]):
            resp, _ = self._post(
                client, "call mom 2028-06-02 at 5pm\ncall dad 2028-06-02 at 6pm", [self._failure(), self._failure()]
            )
        assert resp.status_code == 200

    def test_the_message_that_comes_again_is_answered_as_if_it_were_new(self, client):
        # The only storage call before the answer reads the time zone. It
        # marks nothing as seen, so the same message is simply read again.
        update = self._fresh("call mom at 5")
        with patch("api.index.Bot.send_message", new_callable=AsyncMock, side_effect=[self._failure(), self._failure(), None]) as send:
            first = _post_update(client, update)
            again = _post_update(client, update)
        assert (first.status_code, again.status_code) == (503, 200)
        assert "could be 05:00 or 17:00" in send.await_args.args[-1]

    def test_the_log_lines_name_the_error_and_hold_no_text_of_the_message(self, client, caplog):
        import logging

        caplog.set_level(logging.DEBUG)
        self._post(client, "secret plan with Marisol at 5", [self._failure(), self._failure()])
        assert "TimedOut after ConnectTimeout" in caplog.text
        assert "asking Telegram to send the message again" in caplog.text
        assert "Marisol" not in caplog.text and "secret plan" not in caplog.text
        assert "fake-token" not in caplog.text

    def test_a_move_that_was_done_is_not_asked_again_and_one_that_was_not_may_come_again(self, client):
        stored = TestPendingAndCancel._stored("call mom")
        resp, _ = self._post(
            client, "/move 1 to 6pm", [self._failure(), self._failure()],
            list_reminders={"return_value": stored}, cancel_reminder={"return_value": True}, store_reminder={},
        )
        assert resp.status_code == 200
        resp, _ = self._post(
            client, "/move 1 to 6", [self._failure(), self._failure()], list_reminders={"return_value": stored},
        )
        assert resp.status_code == 503

    def test_a_button_tap_is_never_asked_again(self, client):
        with (
            patch("api.index.Bot.edit_message_text", new_callable=AsyncMock, side_effect=self._failure()),
            patch("api.index.Bot.answer_callback_query", new_callable=AsyncMock, side_effect=self._failure()),
            patch("api.index.reminders.store_reminder", new_callable=AsyncMock),
        ):
            resp = _post_update(client, TestButtons._tap("snooze:1798333200"))
        assert resp.status_code == 200


class TestTodos:
    STORED = [("buy a notebook", "raw 1"), ("call the bank", "raw 2")]

    def _send(self, client, text, stored=None, removed=True, add_error=None):
        update = _update(text)
        with (
            patch("api.index.Bot.send_message", new_callable=AsyncMock) as send,
            patch("api.index.reminders.list_todos", new_callable=AsyncMock, return_value=self.STORED if stored is None else stored),
            patch("api.index.reminders.add_todos", new_callable=AsyncMock, side_effect=add_error) as add,
            patch("api.index.reminders.remove_todo", new_callable=AsyncMock, return_value=removed) as remove,
            patch("api.index.reminders.store_reminder", new_callable=AsyncMock) as store,
        ):
            resp = _post_update(client, update)
        assert resp.status_code == 200
        store.assert_not_awaited()          # a to-do is never a reminder
        send.assert_awaited_once()
        return send.await_args.args[-1], add, remove

    def test_todo_adds_to_this_chats_list(self, client):
        reply, add, _ = self._send(client, "/todo buy pens")
        assert reply.startswith("📝 To-do 3: buy pens")
        chat_id, texts, message_id, sent_at = add.await_args.args
        assert (chat_id, texts, message_id) == (999, ["buy pens"], 1)

    def test_todo_with_several_lines_adds_each(self, client):
        reply, add, _ = self._send(client, "/todo buy pens\nbuy paper; buy ink", stored=[])
        assert add.await_args.args[1] == ["buy pens", "buy paper", "buy ink"]
        assert reply.splitlines()[0] == "📝 3 to-dos added:"

    def test_todos_shows_the_list_and_adds_nothing(self, client):
        reply, add, _ = self._send(client, "/todos")
        assert reply.splitlines()[:3] == ["Your to-dos (2):", "  1. buy a notebook", "  2. call the bank"]
        add.assert_not_awaited()

    def test_done_ticks_off_by_number_or_word(self, client):
        for text in ["/done 2", "/done bank"]:
            reply, _, remove = self._send(client, text)
            remove.assert_awaited_once_with(999, "raw 2")
            assert reply.splitlines()[:2] == ["✅ Done: call the bank", "1 to-do left."]

    def test_done_with_a_wrong_number_or_no_number_ticks_off_nothing(self, client):
        for text, start in [("/done 9", "There is no to-do 9."), ("/done all", "I tick off one at a time")]:
            reply, _, remove = self._send(client, text)
            assert reply.startswith(start)
            remove.assert_not_awaited()

    def test_done_on_one_that_was_just_ticked_off(self, client):
        from bot.bot import ALREADY_DONE_TEXT

        reply, _, _ = self._send(client, "/done 1", removed=False)
        assert reply == ALREADY_DONE_TEXT

    def test_the_list_cannot_be_read_or_saved_gets_an_answer(self, client):
        import httpx

        from bot.bot import TODOS_NOT_READ_TEXT

        reply, _, _ = self._send(client, "/todo buy pens", add_error=httpx.ConnectTimeout("slow"))
        assert reply == TODOS_NOT_READ_TEXT
        with (
            patch("api.index.Bot.send_message", new_callable=AsyncMock) as send,
            patch("api.index.reminders.list_todos", new_callable=AsyncMock, side_effect=RuntimeError("Redis error")),
        ):
            assert _post(client, "/todos").status_code == 200
        send.assert_awaited_once_with(999, TODOS_NOT_READ_TEXT)

    def test_to_dos_do_not_read_the_time_zone(self, client, own_zone):
        self._send(client, "/todo buy pens")
        self._send(client, "/todos")
        self._send(client, "/done 1")
        own_zone.assert_not_awaited()

    def test_a_message_with_no_time_gets_the_hint_and_sets_nothing(self, client):
        with (
            patch("api.index.Bot.send_message", new_callable=AsyncMock) as send,
            patch("api.index.reminders.store_reminder", new_callable=AsyncMock) as store,
            patch("api.index.reminders.add_todos", new_callable=AsyncMock) as add,
        ):
            _post(client, "buy a notebook")
        store.assert_not_awaited()
        add.assert_not_awaited()          # only a hint: the bot does not decide it is a to-do
        assert send.await_args.args[-1].splitlines() == [
            "❌ I didn't find a time in that. Write it like 'call mom at 5pm' or 'call mom 17:00'.",
            "No time needed? Keep it as a to-do: /todo buy a notebook",
        ]

    def test_a_question_or_a_wrong_time_gets_no_to_do_hint(self, client):
        for text in ["call mom at 5", "1354pm", "call mom yesterday at 5pm"]:
            with patch("api.index.Bot.send_message", new_callable=AsyncMock) as send:
                _post(client, text)
            assert "/todo" not in send.await_args.args[-1], text

    def test_a_failed_answer_after_a_to_do_was_saved_is_not_asked_again(self, client):
        failure = TestSecondTryForAFailedAnswer._failure
        update = TestSecondTryForAFailedAnswer._fresh("/todo buy pens")
        with (
            patch("api.index.Bot.send_message", new_callable=AsyncMock, side_effect=[failure(), failure()]),
            patch("api.index.reminders.list_todos", new_callable=AsyncMock, return_value=[]),
            patch("api.index.reminders.add_todos", new_callable=AsyncMock) as add,
        ):
            resp = _post_update(client, update)
        assert resp.status_code == 200
        add.assert_awaited_once()
        update = TestSecondTryForAFailedAnswer._fresh("/todos")
        with (
            patch("api.index.Bot.send_message", new_callable=AsyncMock, side_effect=[failure(), failure()]),
            patch("api.index.reminders.list_todos", new_callable=AsyncMock, return_value=[]),
        ):
            assert _post_update(client, update).status_code == 503     # nothing changed: may come again


class TestACommandThatCameAlone:
    BOT_ID = 123456   # the number before ":" in the test token

    @staticmethod
    def _stored():
        return TestPendingAndCancel._stored("call mom", "pay rent")

    TODOS = [("buy a notebook", "raw 1"), ("call the bank", "raw 2")]

    def _update(self, text, reply_to=None, chat_type="private", from_bot=True, bot_id=None, **content):
        import time

        message = {"message_id": 50, "date": int(time.time()), "chat": {"id": 999, "type": chat_type}, **content}
        if text is not None:
            message["text"] = text
        if reply_to is not None:
            message["reply_to_message"] = {
                "message_id": 40, "date": 0, "chat": {"id": 999, "type": chat_type}, "text": reply_to,
                "from": {"id": self.BOT_ID if bot_id is None else bot_id, "is_bot": from_bot, "first_name": "b"},
            }
        return {"update_id": 9, "message": message}

    def _post(self, client, update, stored=None, todos=None, send_results=None):
        with (
            patch("api.index.Bot.send_message", new_callable=AsyncMock, side_effect=send_results) as send,
            patch("api.index.reminders.list_reminders", new_callable=AsyncMock, return_value=self._stored() if stored is None else stored) as listed,
            patch("api.index.reminders.list_todos", new_callable=AsyncMock, return_value=self.TODOS if todos is None else todos) as list_todos,
            patch("api.index.reminders.cancel_reminder", new_callable=AsyncMock, return_value=True) as cancel,
            patch("api.index.reminders.store_reminder", new_callable=AsyncMock) as store,
            patch("api.index.reminders.add_todos", new_callable=AsyncMock) as add,
            patch("api.index.reminders.remove_todo", new_callable=AsyncMock, return_value=True) as remove,
        ):
            resp = _post_update(client, update)
        return resp, send, dict(listed=listed, list_todos=list_todos, cancel=cancel, store=store, add=add, remove=remove)

    def _nothing_changed(self, calls):
        for name in ("cancel", "store", "add", "remove"):
            calls[name].assert_not_awaited()

    # ---- the question

    def test_todo_alone_asks_what_to_add_and_reads_nothing(self, client, own_zone):
        from bot.bot import ASK_TODO

        resp, send, calls = self._post(client, self._update("/todo"))
        assert resp.status_code == 200
        assert send.await_args.args == (999, ASK_TODO)
        markup = send.await_args.kwargs["reply_markup"]
        assert (markup.force_reply, markup.selective, markup.input_field_placeholder) == (True, True, "buy a notebook")
        self._nothing_changed(calls)
        calls["list_todos"].assert_not_awaited()
        own_zone.assert_not_awaited()

    @pytest.mark.parametrize("command, question, hint", [
        ("/cancel", "Which one should I remove? Send its number or a word.", "2"),
        ("/move", "Which one, and to when? Like: 2 to 6pm", "2 to 6pm"),
    ])
    def test_cancel_and_move_alone_show_the_list_and_ask(self, client, command, question, hint):
        resp, send, calls = self._post(client, self._update(command))
        text = send.await_args.args[-1]
        assert text.splitlines()[:4] == ["Your reminders (2), times in Asia/Manila:", "Thu 3 Jun 2027, 13:00", "  1. call mom", "  2. pay rent"]
        assert text.splitlines()[-1] == question
        assert send.await_args.kwargs["reply_markup"].input_field_placeholder == hint
        self._nothing_changed(calls)

    def test_done_alone_shows_the_to_dos_and_asks(self, client):
        resp, send, calls = self._post(client, self._update("/done"))
        text = send.await_args.args[-1]
        assert text.splitlines() == ["Your to-dos (2):", "  1. buy a notebook", "  2. call the bank", "", "Which one is done? Send its number or a word."]
        assert send.await_args.kwargs["reply_markup"].force_reply is True
        self._nothing_changed(calls)

    @pytest.mark.parametrize("command", ["/cancel", "/move", "/done"])
    def test_with_an_empty_list_there_is_no_question(self, client, command):
        from bot.bot import NO_REMINDERS_TEXT, NO_TODOS_TEXT

        resp, send, calls = self._post(client, self._update(command), stored=[], todos=[])
        want = NO_TODOS_TEXT if command == "/done" else NO_REMINDERS_TEXT
        send.assert_awaited_once_with(999, want)      # two arguments: no answer box is opened
        self._nothing_changed(calls)

    def test_in_a_group_the_question_is_tied_to_the_message_that_asked(self, client):
        resp, send, _ = self._post(client, self._update("/todo", chat_type="group"))
        assert send.await_args.kwargs["reply_parameters"].message_id == 50
        resp, send, _ = self._post(client, self._update("/todo"))
        assert "reply_parameters" not in send.await_args.kwargs

    # ---- the answer

    def test_the_next_message_is_the_to_do_also_several_lines(self, client, own_zone):
        from bot.bot import ASK_TODO

        resp, send, calls = self._post(client, self._update("buy pens\nbuy paper", reply_to=ASK_TODO))
        assert calls["add"].await_args.args[1] == ["buy pens", "buy paper"]
        assert send.await_args.args[-1].splitlines()[0] == "📝 2 to-dos added:"
        calls["store"].assert_not_awaited()            # not read as a reminder
        own_zone.assert_not_awaited()

    def test_a_to_do_with_a_time_in_it_stays_a_to_do(self, client):
        from bot.bot import ASK_TODO

        resp, send, calls = self._post(client, self._update("call mom at 5pm", reply_to=ASK_TODO))
        assert calls["add"].await_args.args[1] == ["call mom at 5pm"]
        calls["store"].assert_not_awaited()

    def test_a_number_or_a_word_answers_cancel(self, client):
        question = "Your reminders (2), times in Asia/Manila:\n  1. call mom\n  2. pay rent\n\nWhich one should I remove? Send its number or a word."
        for answer in ["2", "rent", " 2 "]:
            resp, send, calls = self._post(client, self._update(answer, reply_to=question))
            calls["cancel"].assert_awaited_once()
            assert calls["cancel"].await_args.args[0].description == "pay rent"
            assert send.await_args.args[-1].startswith("Cancelled: 'pay rent'")

    def test_an_answer_to_done_ticks_it_off(self, client):
        question = "Your to-dos (2):\n  1. buy a notebook\n\nWhich one is done? Send its number or a word."
        resp, send, calls = self._post(client, self._update("bank", reply_to=question))
        calls["remove"].assert_awaited_once_with(999, "raw 2")
        assert send.await_args.args[-1].startswith("✅ Done: call the bank")

    def test_an_answer_to_move_moves_it(self, client):
        question = "list\n\nWhich one, and to when? Like: 2 to 6pm"
        resp, send, calls = self._post(client, self._update("2 to 6pm", reply_to=question))
        calls["store"].assert_awaited_once()
        calls["cancel"].assert_awaited_once()
        assert send.await_args.args[-1].startswith("Moved: 'pay rent' to Thu 3 Jun 2027 at 18:00")

    # ---- the tricky cases

    def test_an_answer_that_is_itself_a_command_is_that_command(self, client):
        from bot.bot import ASK_TODO, MENU_TEXT

        resp, send, calls = self._post(client, self._update("/menu", reply_to=ASK_TODO))
        send.assert_awaited_once_with(999, MENU_TEXT)
        self._nothing_changed(calls)
        resp, send, calls = self._post(client, self._update("/todos", reply_to=ASK_TODO))
        assert send.await_args.args[-1].startswith("Your to-dos (2):")
        calls["add"].assert_not_awaited()

    def test_a_number_that_is_not_in_the_list_any_more_changes_nothing(self, client):
        question = "old list\n\nWhich one should I remove? Send its number or a word."
        resp, send, calls = self._post(client, self._update("7", reply_to=question))
        assert send.await_args.args[-1].startswith("There is no reminder 7. You have 2 reminders:")
        self._nothing_changed(calls)

    def test_a_reply_to_an_old_question_names_what_it_removed(self, client):
        # The list has changed since the question: number 1 is another reminder now.
        question = "Your reminders (2):\n  1. something that is gone\n\nWhich one should I remove? Send its number or a word."
        resp, send, calls = self._post(client, self._update("1", reply_to=question))
        assert send.await_args.args[-1].splitlines()[0].startswith("Cancelled: 'call mom' on ")
        assert "To set it again, send this:" in send.await_args.args[-1]

    def test_a_word_that_fits_several_lists_them_and_changes_nothing(self, client):
        question = "list\n\nWhich one should I remove? Send its number or a word."
        stored = TestPendingAndCancel._stored("call mom", "call dad")
        resp, send, calls = self._post(client, self._update("call", reply_to=question), stored=stored)
        assert send.await_args.args[-1].startswith("2 reminders have 'call'.")
        self._nothing_changed(calls)

    def test_a_reply_to_another_message_of_the_bot_is_a_normal_message(self, client):
        for other in ["⏰ Reminder: call mom", "✅ 'call mom' on Thu 3 Jun 2027 at 13:00 (Asia/Manila)", "🌸 chronobot menu"]:
            resp, send, calls = self._post(client, self._update("call dad 2028-06-02 at 5pm", reply_to=other))
            calls["store"].assert_awaited_once()                       # read as a reminder, as always
            assert calls["store"].await_args.args[0].description == "call dad"
            calls["add"].assert_not_awaited()

    def test_a_reply_to_the_same_words_from_someone_else_is_a_normal_message(self, client):
        from bot.bot import ASK_TODO

        for update in [
            self._update("buy pens", reply_to=ASK_TODO, bot_id=777),                    # another bot
            self._update("buy pens", reply_to=ASK_TODO, from_bot=False, bot_id=555),     # a person who typed the same text
        ]:
            resp, send, calls = self._post(client, update)
            calls["add"].assert_not_awaited()
            assert "I didn't find a time in that" in send.await_args.args[-1]

    def test_a_photo_as_the_answer_is_told_text_only(self, client):
        from bot.bot import ASK_TODO, TEXT_ONLY_TEXT

        photo = {"photo": [{"file_id": "f", "file_unique_id": "u", "width": 1, "height": 1}]}
        resp, send, calls = self._post(client, self._update(None, reply_to=ASK_TODO, **photo))
        send.assert_awaited_once_with(999, TEXT_ONLY_TEXT)
        self._nothing_changed(calls)

    def test_a_failed_question_may_come_again_but_a_failed_answer_after_a_change_does_not(self, client):
        from bot.bot import ASK_TODO

        failure = TestSecondTryForAFailedAnswer._failure
        # the question was not delivered and nothing changed: Telegram may send "/todo" again
        resp, send, calls = self._post(client, self._update("/todo"), send_results=[failure(), failure()])
        assert resp.status_code == 503
        assert "reply_markup" in send.await_args_list[1].kwargs          # the second try is the same question
        # the to-do was added, then the answer failed twice: not asked again, so it is not added twice
        resp, send, calls = self._post(client, self._update("buy pens", reply_to=ASK_TODO), send_results=[failure(), failure()])
        assert resp.status_code == 200
        calls["add"].assert_awaited_once()

    def test_a_command_with_its_words_in_one_message_works_as_before(self, client):
        resp, send, calls = self._post(client, self._update("/todo buy pens"))
        assert calls["add"].await_args.args[1] == ["buy pens"]
        assert "reply_markup" not in send.await_args.kwargs
        resp, send, calls = self._post(client, self._update("/cancel 2"))
        assert send.await_args.args[-1].startswith("Cancelled: 'pay rent'")

    def test_about_is_sent_with_no_link_preview(self, client):
        from bot.bot import ABOUT_TEXT

        resp, send, _ = self._post(client, self._update("/about"))
        assert send.await_args.args == (999, ABOUT_TEXT)
        assert send.await_args.kwargs["link_preview_options"].is_disabled is True
