"""Vercel serverless entrypoint: receives Telegram's webhook POSTs.

Deliberately does NOT use telegram.ext.Application/Updater's built-in
webhook server (that's for bot/bot.py's long-running local/Docker polling
process). A serverless function has no persistent event loop to host it,
and PTB's run_webhook() always calls Bot.set_webhook() with a URL derived
from listen/port -- fine for a real server, actively wrong here, since it
would silently overwrite the real webhook with an unreachable local one on
every cold start. So this talks to telegram.Bot directly, one Update per
invocation, and reuses only the pure, framework-agnostic logic already
covered by tests/test_bot.py.

Registering the webhook itself (pointing Telegram at this function's real
public URL) is a separate, one-time step done after deploy -- see README's
Vercel section -- not something this file does at import or request time.
"""
from __future__ import annotations

import asyncio
import hmac
import logging
import os
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from flask import Flask, abort, request
import httpx
from telegram import (
    Bot,
    CallbackQuery,
    ForceReply,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    LinkPreviewOptions,
    ReplyParameters,
    Update,
)
from telegram.error import BadRequest, Forbidden, RetryAfter, TelegramError
from telegram.request import HTTPXRequest

import reminders
from bot.bot import (
    ALREADY_DONE_TEXT,
    ASK_HINTS,
    ASK_TODO,
    LIST_COMMANDS,
    TODO_COMMANDS,
    ask_about_reminders,
    ask_about_todos,
    asked_command,
    BUTTON_NOT_SAVED_TEXT,
    BUTTON_TOO_OLD_TEXT,
    BUTTONS,
    EDITED_TEXT,
    JUST_WENT_OFF_TEXT,
    LIST_NOT_READ_TEXT,
    MOVE_USAGE_TEXT,
    NO_REMINDERS_TEXT,
    REMINDER_PREFIX,
    SETTINGS_NOT_READ_TEXT,
    TEXT_ONLY_TEXT,
    TODOS_NOT_READ_TEXT,
    also_at_that_time,
    button_data,
    button_outcome,
    cancel_choice,
    cancelled_reply,
    command_reply,
    done_choice,
    done_reply,
    move_request,
    pending_reply,
    plan_message,
    plan_move,
    plan_reminder,
    read_button,
    split_command,
    timezone_reply,
    todo_added_reply,
    todo_hint,
    todo_texts,
    todos_reply,
)

logger = logging.getLogger(__name__)

# Telegram lets a bot send about 30 messages a second in total. Due
# reminders go out 25 at a time, with a 1 second pause between groups.
_SEND_BATCH = 25
_BATCH_PAUSE_SECONDS = 1.0

# A reminder whose send failed for a passing reason (time out, network,
# Telegram busy) is kept and tried again at each minute check, for this long
# after its time. After that it is given up, so one bad reminder cannot try
# for ever.
_KEEP_TRYING_FOR = timedelta(hours=1)

NOT_SAVED_TEXT = "I could not save this reminder just now. Please send it again in a minute."

app = Flask(__name__)


@app.post("/")
@app.post("/api/index")
@app.post("/api/webhook")
@app.post("/api/check-reminders")
def entrypoint():
    """Single dispatcher for both jobs this function does, deliberately not
    branching on request.path: Vercel's rewrite ("/(.*)"  ->  "/api/index" in
    vercel.json) routes every incoming path to whichever view function is
    bound to "/api/index" -- confirmed via `vercel logs`, a request actually
    sent to /api/check-reminders was logged and handled as /api/index. Two
    separately-routed view functions would mean one of them silently never
    runs. Branching on which credential is present (a `token` query param
    vs. Telegram's secret-token header) works regardless of what the
    platform does with the path, and is also literally who's calling: only
    cron-job.org sends `token`, only Telegram sends that header."""
    if _cron_credential() is not None:
        return _check_reminders()
    return _webhook()


def _cron_credential() -> str | None:
    """The cron secret, from an `Authorization: Bearer <secret>` header
    (preferred: headers don't end up in request logs) or, for older
    cron-job.org setups, a `token` query parameter (which DOES show up in
    Vercel's request log line, so it should be moved to the header)."""
    auth = request.headers.get("Authorization", "")
    if auth.startswith("Bearer "):
        return auth[len("Bearer "):]
    return request.args.get("token")


def _webhook():
    # compare_digest, as for the cron secret: the time it takes does not
    # tell a guesser how much of the secret was right.
    given = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
    if not hmac.compare_digest(given.encode(), os.environ["WEBHOOK_SECRET_TOKEN"].encode()):
        abort(403)

    bot = Bot(os.environ["TELEGRAM_BOT_TOKEN"])
    update = Update.de_json(request.get_json(force=True), bot)
    try:
        taken = asyncio.run(_handle(update, bot))
    except TelegramError:
        # Something else to Telegram failed (a button tap). Tell Telegram the
        # update was taken (200): on an error it sends the same update again,
        # and what it did would be done a second time.
        logger.exception("Could not answer update_id=%s", update.update_id if update else None)
        taken = True
    # 503: the answer did not leave and nothing was saved, so Telegram is
    # asked to send the message again (see _handle).
    return ("", 200) if taken else ("", 503)


def _check_reminders():
    """Fire every due reminder. Not user-facing -- meant to be hit on a
    schedule by an external trigger (e.g. cron-job.org), since Vercel's own
    Hobby-plan cron jobs only run once a day, nowhere near precise enough
    for "message me at 5pm"."""
    if not hmac.compare_digest((_cron_credential() or "").encode(), os.environ["CRON_SECRET"].encode()):
        abort(403)

    # One connection per message in a group, so 25 sends at once do not
    # queue for a single connection and time out.
    bot = Bot(os.environ["TELEGRAM_BOT_TOKEN"], request=HTTPXRequest(connection_pool_size=_SEND_BATCH))
    sent = asyncio.run(_fire_due_reminders(bot))
    return {"sent": sent}, 200


async def _fire_due_reminders(bot: Bot) -> int:
    """Send every popped-due reminder, 25 at a time, isolating failures
    per-reminder: one bad send (blocked chat, transient Telegram API error)
    must not abort the rest of the batch. _send decides what happens to a
    reminder that could not be sent."""
    due = await reminders.pop_due_reminders()
    sent = 0
    for start in range(0, len(due), _SEND_BATCH):
        if start:
            await asyncio.sleep(_BATCH_PAUSE_SECONDS)
        results = await asyncio.gather(*(_send(bot, r) for r in due[start:start + _SEND_BATCH]))
        sent += sum(results)
    return sent


async def _send(bot: Bot, reminder: reminders.Reminder) -> bool:
    """Send one due reminder. It is already out of storage here, so a send
    that fails for a passing reason puts it back for the next minute check.

    A time out can mean Telegram did get the message: the user may then see
    the same reminder twice. A second copy is better than a lost reminder."""
    try:
        buttons = InlineKeyboardMarkup([[
            InlineKeyboardButton(label, callback_data=button_data(kind, reminder.fire_at_utc))
            for kind, label in BUTTONS
        ]])
        await bot.send_message(reminder.chat_id, f"{REMINDER_PREFIX}{reminder.description}", reply_markup=buttons)
        return True
    except (Forbidden, BadRequest):
        # The user blocked the bot, or the chat is gone: trying again cannot
        # help. (BadRequest is a kind of NetworkError in the library, so it
        # must be caught before the passing failures below.)
        logger.warning("Reminder for chat_id=%s dropped: the bot is blocked or the chat does not exist", reminder.chat_id)
        return False
    except RetryAfter:
        await _keep_for_next_check(reminder, "Telegram rate limit")
        return False
    except TelegramError as e:
        # TimedOut, NetworkError and the like: not the reminder's fault.
        await _keep_for_next_check(reminder, f"send failed ({type(e).__name__})")
        return False


async def _keep_for_next_check(reminder: reminders.Reminder, why: str) -> None:
    """Put a reminder back so the next check (one minute later) sends it,
    unless it has been failing for longer than _KEEP_TRYING_FOR."""
    late = datetime.now(timezone.utc) - reminder.fire_at_utc
    if late > _KEEP_TRYING_FOR:
        logger.error("Reminder for chat_id=%s given up after %s of failed tries: %s", reminder.chat_id, _KEEP_TRYING_FOR, why)
        return
    logger.warning("%s for chat_id=%s, keeping the reminder for the next check", why, reminder.chat_id)
    try:
        await reminders.store_reminder(reminder)
    except (httpx.HTTPError, RuntimeError):
        logger.exception("Could not put back the reminder for chat_id=%s", reminder.chat_id)


def _not_saved(saved: list[str], missing: list[str]) -> str:
    """What to say when storage failed. For a message with several
    reminders it names the ones that were saved, so only the others are
    sent again and none comes twice."""
    if not saved:
        return NOT_SAVED_TEXT
    done = ", ".join(f"'{text[:40]}'" for text in saved)
    left = ", ".join(f"'{text[:40]}'" for text in missing)
    return f"I could not save all of them just now. Saved: {done}. Not saved: {left}. Please send only those again in a minute."


async def _already_there(chat_id: int, plans: list) -> str:
    """A note if the chat already has reminders at the time of the new
    ones. One storage call for each different time. If it cannot be read,
    there is just no note: the reminders are still saved."""
    try:
        texts: list[str] = []
        for when in dict.fromkeys(plan.fire_at_utc for plan in plans):
            texts.extend(await reminders.texts_at(chat_id, when))
        return also_at_that_time(texts)
    except (httpx.HTTPError, RuntimeError):
        logger.exception("Could not look for reminders at the same time for chat_id=%s", chat_id)
        return ""


def _repeat_fields(plan) -> dict:
    """The extra fields a repeating reminder is stored with."""
    if plan.repeat is None:
        return {}
    rule, hour, minute, zone = plan.repeat
    return {"repeat": rule, "clock": f"{hour:02d}:{minute:02d}", "zone": zone}


async def _move(waiting: list, shown: list[tuple], argument: str, tz_name: str) -> tuple[str, bool]:
    """(the answer to /move, True if the reminder was moved). The reminder
    is saved at its new time first and only then taken out at the old one,
    so a fault in between leaves it there twice, never gone."""
    number, new_time = move_request(argument)
    if not number.isdigit():
        return (MOVE_USAGE_TEXT if waiting else NO_REMINDERS_TEXT), False
    index, answer = cancel_choice(shown, tz_name, number)
    if index is None:
        return answer, False
    chosen = waiting[index]
    repeat = (chosen.repeat, chosen.clock, chosen.zone) if chosen.repeat else None
    plan = plan_move(
        index + 1, chosen.fire_at_utc, chosen.description, repeat, new_time, tz_name, datetime.now(timezone.utc)
    )
    if plan.kind != "set":
        return plan.reply, False
    await reminders.store_reminder(reminders.Reminder(
        chat_id=chosen.chat_id,
        description=chosen.description,
        fire_at_utc=plan.fire_at_utc,
        message_id=chosen.message_id,
        **_repeat_fields(plan),
    ))
    if not await reminders.cancel_reminder(chosen):
        return plan.reply + "\n(It had just gone off at the old time. It is set again for the new one.)", True
    return plan.reply, True


async def _todos(chat_id: int, text: str, message, command: str) -> tuple:
    """(the answer to /todo, /todos or /done, True if the list changed).
    /done takes the place in the list right now, so the answer always
    names what was ticked off and how to put it back. text: the message, or
    the command with the answer to its question put after it."""
    argument = split_command(text)[1]
    try:
        stored = await reminders.list_todos(chat_id)
        texts = [text for text, _ in stored]
        if command == "/todos":
            return todos_reply(texts, argument), False
        if command == "/todo":
            new, answer = todo_added_reply(todo_texts(text), len(texts))
            if new:
                await reminders.add_todos(chat_id, new, message.message_id, message.date)
            return answer, bool(new)
        if not argument:
            # /done came alone: show the list and ask which one.
            question, asks = ask_about_todos(texts)
            return (question, False, _asking(message, command)) if asks else (question, False)
        index, answer = done_choice(texts, argument)
        if index is None:
            return answer, False
        if await reminders.remove_todo(chat_id, stored[index][1]):
            return done_reply(texts[index], len(texts) - 1), True
        return ALREADY_DONE_TEXT, False
    except (httpx.HTTPError, RuntimeError):
        logger.exception("Could not read or change the to-dos of chat_id=%s", chat_id)
        return TODOS_NOT_READ_TEXT, False


async def _own_zone(chat_id: int) -> str | None:
    """The zone the chat chose with /timezone. A saved name this computer
    does not know (the zone data changed) counts as none, with a log line."""
    zone = await reminders.get_zone(chat_id)
    if zone is None:
        return None
    try:
        ZoneInfo(zone)
    except (KeyError, ValueError, OSError):
        logger.error("chat_id=%s has a saved time zone that is not known here: %.80r", chat_id, zone)
        return None
    return zone


async def _timezone(chat_id: int, text: str, current: str, own: bool) -> tuple[str, bool]:
    """(the answer, True if a zone was saved)."""
    zone, answer = timezone_reply(split_command(text)[1], current, own, datetime.now(timezone.utc))
    if zone is None:
        return answer, False
    try:
        await reminders.set_zone(chat_id, zone)
    except (httpx.HTTPError, RuntimeError):
        logger.exception("Could not save the time zone of chat_id=%s", chat_id)
        return "I could not save your time zone just now. Please send it again in a minute.", False
    return answer, True


async def _pending_or_cancel(chat_id: int, text: str, tz_name: str, message) -> tuple:
    """(the answer to /pending, /cancel or /move, True if a reminder was
    taken out or moved). All three read the chat's own list.
    The number in /cancel is the place in that list right now. If a
    reminder went off since /pending was sent, the numbers have moved, so
    the answer always names what was cancelled and how to set it again."""
    command, argument = split_command(text)
    try:
        waiting = await reminders.list_reminders(chat_id)
        if command == "/pending":
            return pending_reply([(r.fire_at_utc, r.description, r.repeat) for r in waiting], tz_name, argument), False
        shown = [(r.fire_at_utc, r.description, r.repeat) for r in waiting]
        if not argument:
            # /cancel or /move came alone: show the list and ask which one.
            question, asks = ask_about_reminders(command, shown, tz_name)
            return (question, False, _asking(message, command)) if asks else (question, False)
        if command == "/move":
            return await _move(waiting, shown, argument, tz_name)
        index, answer = cancel_choice(shown, tz_name, argument)
        if index is None:
            return answer, False
        chosen = waiting[index]
        if await reminders.cancel_reminder(chosen):
            repeat = (chosen.repeat, chosen.clock, chosen.zone) if chosen.repeat else None
            return cancelled_reply(chosen.fire_at_utc, chosen.description, tz_name, repeat), True
        return JUST_WENT_OFF_TEXT, False
    except (httpx.HTTPError, RuntimeError):
        logger.exception("Could not read or change the reminders of chat_id=%s", chat_id)
        return LIST_NOT_READ_TEXT, False


async def _button(query: CallbackQuery, bot: Bot) -> None:
    """A tap on Done, Snooze or Tomorrow under a reminder. The reminder's
    text is read from the message the button is under. Telegram does not
    send that message along when it is too old; then the tap gets a polite
    "too old". After a tap the message is rewritten without buttons, so
    the same reminder cannot be snoozed twice."""
    async def tell(text: str | None = None) -> None:
        # Stops the "loading" mark on the button. Not worth an error if it fails.
        try:
            await bot.answer_callback_query(query.id, text=text, show_alert=text is not None)
        except TelegramError:
            logger.warning("Could not answer a button tap")

    kind, fire_at = read_button(query.data or "")
    message = query.message
    text = getattr(message, "text", None)
    if kind is None or not text or not text.startswith(REMINDER_PREFIX):
        await tell(BUTTON_TOO_OLD_TEXT)
        return
    chat_id = message.chat.id
    description = text[len(REMINDER_PREFIX):]
    try:
        tz_name = await _own_zone(chat_id) or os.environ.get("DEFAULT_TIMEZONE", "UTC")
        again, new_text = button_outcome(kind, description, fire_at, tz_name, datetime.now(timezone.utc))
        if again is not None:
            # message_id: this reminder message. A second tap in the same
            # minute, before the buttons are gone, saves the same entry again
            # and not a second one.
            await reminders.store_reminder(reminders.Reminder(
                chat_id=chat_id, description=description, fire_at_utc=again, message_id=message.message_id
            ))
    except (httpx.HTTPError, RuntimeError):
        logger.exception("Could not save a snoozed reminder for chat_id=%s", chat_id)
        await tell(BUTTON_NOT_SAVED_TEXT)
        return
    try:
        await bot.edit_message_text(new_text, chat_id=chat_id, message_id=message.message_id)
    except TelegramError:
        # It is saved (or done) all the same; only the message still shows its buttons.
        logger.warning("Could not rewrite a reminder message after a button tap in chat_id=%s", chat_id)
    await tell()


# A failed answer is tried once more after this pause.
_RETRY_PAUSE_SECONDS = 1.0
# If Telegram says "too many requests, wait N seconds", the second try waits
# that long, but only up to this. A longer wait would not fit in the
# function's time (vercel.json gives it 30 seconds).
_LONGEST_WAIT_SECONDS = 3.0
# Telegram is asked to send a message again only while the message is this
# young. So a message whose answer can never be sent stops coming back.
_ASK_AGAIN_FOR = timedelta(minutes=10)
# Failures where the request never reached Telegram, so the answer cannot
# have arrived. (The library turns each into TimedOut or NetworkError and
# keeps the first error as its cause.)
_NEVER_LEFT = (httpx.ConnectTimeout, httpx.ConnectError, httpx.PoolTimeout)


async def _send_answer(bot: Bot, chat_id: int, text: str, update_id: int, extras: dict | None = None) -> str:
    """Send one answer, with a second try. Returns
      "sent"       it went out;
      "refused"    the bot is blocked or the chat is gone: trying again cannot help;
      "not sent"   both tries failed and neither reached Telegram, so the
                   user certainly has no answer;
      "maybe sent" both tries failed, but one may have arrived (a time out
                   while waiting for Telegram's reply).

    After a time out while waiting for the reply the first answer may have
    arrived, and the second try can then show it twice. That is accepted:
    an answer twice is better than none, and no reminder is saved twice by
    it. The log lines name the kind of error only: no token, no secret and
    no message text."""
    maybe_arrived = False
    for attempt in (1, 2):
        pause = _RETRY_PAUSE_SECONDS
        try:
            await bot.send_message(chat_id, text, **(extras or {}))
            return "sent"
        except (Forbidden, BadRequest) as error:
            logger.warning("Answer to update_id=%s refused by Telegram (%s)", update_id, type(error).__name__)
            return "refused"
        except RetryAfter as error:
            why = "RetryAfter"
            wait = error.retry_after
            wait = wait.total_seconds() if isinstance(wait, timedelta) else float(wait)
            if wait > _LONGEST_WAIT_SECONDS:
                logger.warning("Answer to update_id=%s not sent: Telegram asks to wait %.0f s", update_id, wait)
                break
            pause = wait
        except TelegramError as error:
            why = f"{type(error).__name__} after {type(error.__cause__).__name__}"
            if not isinstance(error.__cause__, _NEVER_LEFT):
                maybe_arrived = True
        if attempt == 1:
            logger.warning("Answer to update_id=%s not sent (%s), trying once more", update_id, why)
            await asyncio.sleep(pause)
        else:
            logger.error("Answer to update_id=%s not sent on the second try (%s)", update_id, why)
    return "maybe sent" if maybe_arrived else "not sent"


async def _handle(update: Update, bot: Bot) -> bool:
    """Handle one update. Returns False if Telegram should send it again.

    That is asked only when all of this is true: the answer certainly did
    not reach the user ("not sent"), nothing was saved or changed for this
    message (so doing it again cannot do anything twice), and the message
    is younger than _ASK_AGAIN_FOR. A button tap is never asked again."""
    if update.callback_query is not None:
        await _button(update.callback_query, bot)
        return True
    answer = await _answer_to(update)
    if answer is None:
        return True
    chat_id, text, changed, *extras = answer
    outcome = await _send_answer(bot, chat_id, text, update.update_id, extras[0] if extras else None)
    if outcome != "not sent":
        return True
    message = update.message or update.edited_message
    age = datetime.now(timezone.utc) - message.date
    if changed:
        logger.error("update_id=%s: something was saved, so the message is not asked again; the user has no answer", update.update_id)
        return True
    if age > _ASK_AGAIN_FOR:
        logger.error("update_id=%s: the message is %s old, given up", update.update_id, age)
        return True
    logger.warning("update_id=%s: nothing was saved, asking Telegram to send the message again", update.update_id)
    return False


def _asking(message, command: str) -> dict:
    """What goes with a question so that the next message answers it:
    Telegram opens the answer box as a reply to the question. In a group
    the question is tied to the message that asked, so only that person
    gets the answer box."""
    extras = {"reply_markup": ForceReply(selective=True, input_field_placeholder=ASK_HINTS[command])}
    if message.chat.type != "private":
        extras["reply_parameters"] = ReplyParameters(message_id=message.message_id)
    return extras


def _answered_question(message) -> str | None:
    """The command this message answers, if it is a reply to one of this
    bot's own questions (see bot.asked_command). A reply to anything else,
    or to another bot, is a normal message."""
    replied = message.reply_to_message
    if replied is None or replied.from_user is None:
        return None
    if str(replied.from_user.id) != os.environ.get("TELEGRAM_BOT_TOKEN", "").split(":")[0]:
        return None
    return asked_command(replied.text)


async def _answer_to(update: Update) -> tuple | None:
    """What to answer one message with: (chat, text, True if something was
    saved or changed for it), or None for an update that gets no answer.
    A fourth item, if there, holds extra settings for sending that answer
    (a question that waits for its reply; no link preview)."""
    message = update.message
    if message is None:
        # An edited message is answered in a private chat; every other kind
        # of update (a channel post, a member joining) is not for the bot.
        edited = update.edited_message
        if edited is not None and edited.chat.type == "private":
            return edited.chat_id, EDITED_TEXT, False
        return None
    text = message.text
    chat_id = message.chat_id
    default_tz = os.environ.get("DEFAULT_TIMEZONE", "UTC")

    if not text:
        # A photo, voice message, sticker and the like. Answered only in a
        # private chat, so the bot does not talk into a group about every picture.
        if message.chat.type == "private":
            return chat_id, TEXT_ONLY_TEXT, False
        return None
    if not text.startswith("/"):
        # The answer to a question the bot asked after a command came alone:
        # read it as that command with these words. A message that is itself
        # a command is never an answer; the command wins.
        asked = _answered_question(message)
        if asked:
            text = f"{asked} {text}"
    command, argument = split_command(text) if text.startswith("/") else ("", "")
    if command == "/todo" and not argument:
        return chat_id, ASK_TODO, False, _asking(message, command)   # nothing is read from storage for this
    if command in TODO_COMMANDS:
        # To-dos have no time, so the chat's time zone is not read for them.
        return (chat_id, *await _todos(chat_id, text, message, command))
    if command == "/about":
        # No preview card under it: the link in the text is a credit, not an advert.
        return chat_id, command_reply(text), False, {"link_preview_options": LinkPreviewOptions(is_disabled=True)}
    if command and command not in LIST_COMMANDS:
        return chat_id, command_reply(text), False
    # Everything from here on shows or reads a clock time, so it needs the
    # chat's own time zone. If that cannot be read, the bot does not carry
    # on with the default one: a reminder at the wrong hour is worse than
    # "send it again".
    try:
        own_zone = await _own_zone(chat_id)
    except (httpx.HTTPError, RuntimeError):
        logger.exception("Could not read the time zone of chat_id=%s", chat_id)
        return chat_id, SETTINGS_NOT_READ_TEXT, False
    tz_name = own_zone or default_tz
    if command == "/timezone":
        return (chat_id, *await _timezone(chat_id, text, tz_name, own_zone is not None))
    if command:
        return (chat_id, *await _pending_or_cancel(chat_id, text, tz_name, message))

    now = datetime.now(timezone.utc)
    plans, reply = plan_message(text, tz_name, now)
    if not plans and "no time" in plan_reminder(text, tz_name, now).reasons:
        reply += todo_hint(text)   # a one-line text with no time in it may be meant as a to-do
    if plans:
        note = await _already_there(chat_id, plans)
        saved = []
        try:
            for plan in plans:
                await reminders.store_reminder(
                    reminders.Reminder(
                        chat_id=chat_id,
                        description=plan.description,
                        fire_at_utc=plan.fire_at_utc,
                        message_id=message.message_id,
                        **_repeat_fields(plan),
                    )
                )
                saved.append(plan.description)
        except (httpx.HTTPError, RuntimeError):
            # Storage is down or not set up. Say so: silence would leave the
            # user waiting for a reminder that was never saved.
            logger.exception("Could not save the reminder for chat_id=%s", chat_id)
            return chat_id, _not_saved(saved, [plan.description for plan in plans[len(saved):]]), bool(saved)
        if note:
            reply += "\n" + note
        reply += "\n\nI'll message you here the moment it's time."
    return chat_id, reply, bool(plans)
