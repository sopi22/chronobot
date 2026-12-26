"""No secret may reach a log line. The Vercel log held the bot token in
clear: httpx wrote the address of every request to Telegram, and that
address has the token in it."""
from __future__ import annotations

import asyncio
import logging

import httpx
import pytest
from telegram import Bot
from telegram.request import HTTPXRequest

import bot.bot  # noqa: F401  (loading it sets the logging rules that are tested here)
from bot.bot import hide_secrets

TOKEN = "123456789:AAfake-token-for-tests-only-0123456789"
SECRETS = {
    "TELEGRAM_BOT_TOKEN": TOKEN,
    "WEBHOOK_SECRET_TOKEN": "webhook-secret-for-tests",
    "CRON_SECRET": "cron-secret-for-tests",
    "UPSTASH_REDIS_REST_TOKEN": "storage-token-for-tests",
}


@pytest.fixture(autouse=True)
def secrets(monkeypatch):
    for name, value in SECRETS.items():
        monkeypatch.setenv(name, value)


def _send(handler):
    """Send one message through the real Telegram library and the real
    httpx client; only the network itself is replaced by `handler`."""
    request = HTTPXRequest(httpx_kwargs={"transport": httpx.MockTransport(handler)})

    async def go():
        async with Bot(TOKEN, request=request) as telegram_bot:
            await telegram_bot.send_message(999, "hello")

    asyncio.run(go())


def _ok(request: httpx.Request) -> httpx.Response:
    if request.url.path.endswith("/getMe"):
        return httpx.Response(200, json={"ok": True, "result": {"id": 1, "is_bot": True, "first_name": "b", "username": "b"}})
    return httpx.Response(200, json={"ok": True, "result": {"message_id": 1, "date": 0, "chat": {"id": 999, "type": "private"}}})


def test_sending_a_message_writes_no_token(caplog):
    caplog.set_level(logging.DEBUG)
    _send(_ok)
    assert TOKEN not in caplog.text
    assert "api.telegram.org/bot" not in caplog.text


def test_httpx_itself_is_quiet_below_warning():
    assert logging.getLogger("httpx").getEffectiveLevel() >= logging.WARNING
    assert logging.getLogger("httpcore").getEffectiveLevel() >= logging.WARNING


@pytest.mark.parametrize("failure", [httpx.ConnectTimeout, httpx.ReadTimeout, httpx.ConnectError])
def test_a_failed_send_writes_no_token_in_the_error_or_its_traceback(caplog, failure):
    caplog.set_level(logging.DEBUG)

    def fail(request: httpx.Request) -> httpx.Response:
        raise failure(f"could not reach {request.url}", request=request)

    try:
        _send(fail)
    except Exception:
        logging.getLogger("api.index").exception("Could not answer update_id=%s", 5)
    assert "Could not answer update_id=5" in caplog.text
    assert "Traceback" in caplog.text
    assert TOKEN not in caplog.text


def test_any_log_line_of_any_library_has_its_secrets_taken_out(caplog):
    caplog.set_level(logging.DEBUG)
    for name in ("httpx", "telegram.ext", "some.other.library"):
        logging.getLogger(name).warning("HTTP Request: POST https://api.telegram.org/bot%s/sendMessage", TOKEN)
    logging.getLogger("x").error("secrets: %s", " ".join(SECRETS.values()))
    try:
        raise RuntimeError(f"Redis said no to {SECRETS['UPSTASH_REDIS_REST_TOKEN']}")
    except RuntimeError:
        logging.getLogger("x").exception("storage failed")
    for value in SECRETS.values():
        assert value not in caplog.text
    assert caplog.text.count("(hidden)") >= 8


def test_a_token_that_is_not_in_the_settings_is_hidden_by_its_shape():
    other = "987654321:AAanother-bot-token-0123456789abcdefg"
    assert hide_secrets(f"https://api.telegram.org/bot{other}/getMe") == "https://api.telegram.org/bot(hidden)/getMe"
    assert hide_secrets("call mom at 5pm, order 123456:78") == "call mom at 5pm, order 123456:78"


def test_a_log_line_that_cannot_be_checked_is_left_out_not_written(caplog):
    class Odd:
        def __str__(self):
            raise ValueError("cannot be shown")

    caplog.set_level(logging.DEBUG)
    logging.getLogger("x").error("value: %s", Odd())
    assert "(a log line was left out: ValueError)" in caplog.text
