# When to ask Telegram to send it again
2026-12-26 · chronobot, telegram, python

One connection timed out, the bot said nothing, and the fix I had made the night before was the reason.

In a live test, `call mom at 5pm; call dad at 5` got no answer. It should have got a question, because the second 5 could be morning or afternoon. The Vercel log had one `ConnectTimeout` on the way to Telegram, and after it chronobot had returned 200: message handled.

That 200 was eleven hours old. Telegram delivers a message to a webhook and waits for the status code. On an error it delivers the message again, which is a free retry, until the message has already done something. `tea in 10 minutes`, which chronobot learned to read that night, counts from the moment it is read. Read it at 12:00 and it is due at 12:10. Read it again at 12:01 and there is a second reminder at 12:11. [7690548](https://gitlab.com/sopi22/chronobot/-/commit/7690548c578a5c1ff7356cf375a39716ef131c85) made every failed answer return 200, so no message could run twice. A failed answer was then gone for good. The fix worked exactly as written.

## Two questions before a 503

A single status for every failure was too coarse. Whether a second delivery is safe depends on what happened to the first one. [5340148](https://gitlab.com/sopi22/chronobot/-/commit/5340148d8b9ce50dc7f7075a063f633a7a37427b) finds that out:

```mermaid
flowchart TD
    W[Two tries failed, 1 s apart] --> Q1{May one have arrived?}
    Q1 -->|yes| OK[200: handled]
    Q1 -->|no| Q2{Anything saved?}
    Q2 -->|yes| OK
    Q2 -->|no| AG[503: deliver it again]
```

The first question has a precise answer, although python-telegram-bot hides it a little. The library raises `TimedOut` when the connection never opened and also when the request went out and the reply was slow. Those are opposite cases. The original httpx error is still there as the cause:

```
_NEVER_LEFT = (httpx.ConnectTimeout, httpx.ConnectError, httpx.PoolTimeout)

except TelegramError as error:
    if not isinstance(error.__cause__, _NEVER_LEFT):
        maybe_arrived = True
```

For the second question, `_answer_to` returns a third value next to the chat and the text: true if the message stored or changed anything. A message older than ten minutes gets a 200 in any case, because one whose answer can never be sent would keep coming back. A user who has blocked the bot gets no second try at all.

## In the log

This is a run of the tests, with both tries failing, first for a message that saved nothing and then for one that stored a reminder:

```
WARNING  Answer to update_id=1 not sent (TimedOut after ConnectTimeout), trying once more
ERROR    Answer to update_id=1 not sent on the second try (TimedOut after ConnectTimeout)
WARNING  update_id=1: nothing was saved, asking Telegram to send the message again

WARNING  Answer to update_id=1 not sent (TimedOut after ConnectTimeout), trying once more
ERROR    Answer to update_id=1 not sent on the second try (TimedOut after ConnectTimeout)
ERROR    update_id=1: something was saved, so the message is not asked again; the user has no answer
```

The last line is a choice I made. The confirmation is lost and the reminder still goes off at its time. I prefer that to two reminders.

The second try has a price as well. If the first answer did arrive and only Telegram's reply was slow, the user reads the same answer twice. That is better than no answer.

The change came with 17 tests. In one of them the answer fails twice, Telegram gets its 503, and the message that comes back is answered as if it were new.
