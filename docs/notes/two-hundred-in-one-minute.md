# 200 reminders in one minute
2026-12-13 · chronobot, redis, capacity

The limit I had set to stop a timeout would have needed 50 minutes for 500 reminders due at 09:00. Now it takes three checks.

In November cron-job.org, the service that calls chronobot once a minute, sent me a mail: the call had timed out. It waits 30 seconds and then counts a failure. My answer in [dda11bf](https://gitlab.com/sopi22/chronobot/-/commit/dda11bfe97ace32eb315a307dbdebce7bd9a538c) was a 5 second timeout on every Redis call and at most ten reminders in one check, with the rest left for the next minute.

Ten was a safe number and a bad one. Nobody had 500 reminders at nine yet. But nine in the morning is when people want to be reminded, and 500 divided by ten is 50 minutes.

## Where the 30 seconds go

Each due reminder needs one `ZREM`, which takes it out of Redis, and one message to Telegram. The old code did all of that in a row.

I timed the removals against a local server that waits 50 ms before each answer. The 50 ms is my number for the test, and Upstash's is different. 200 removals one after another took 10.6 seconds. Sent through `asyncio.gather` over 20 connections they took 1.0.

A Lua script could remove all 200 in a single call. Upstash counts one command for the script and one for every Redis call inside it, so on a plan with 500,000 commands a month it saves nothing. I kept the plain `ZREM`.

## Telegram sets the pace

Telegram lets a bot send about 30 messages a second. chronobot sends 25, waits a second and sends the next 25:

```
for start in range(0, len(due), _SEND_BATCH):
    if start:
        await asyncio.sleep(_BATCH_PAUSE_SECONDS)
    results = await asyncio.gather(
        *(_send(bot, r) for r in due[start:start + _SEND_BATCH]))
    sent += sum(results)
```

200 reminders make eight groups with seven pauses, so 7 seconds plus the time the sends need. The 25 at once also need 25 connections. python-telegram-bot opens one by default and lets a request wait 1 second for it, so without `connection_pool_size=25` a group would queue for a single connection and the last ones could time out.

If Telegram still says "too many requests", the message was certainly not sent. The reminder goes back into Redis and the next check takes it. Before, it was lost.

| | 7 November | 13 December |
|---|---|---|
| Reminders in one check | 10 | 200 |
| 500 due at 09:00, checks needed | 50 | 3 |
| Removals from Redis | one by one | 20 at a time |
| 200 removals at 50 ms each | 10.6 s | 1.0 s |
| Messages to Telegram | one by one | 25, then a 1 s pause |

Number 201 waits a minute. With 200 the pauses take 7 of the 30 seconds, and I want the rest free for the day Redis or Telegram is slow.

The change is [4aa416a](https://gitlab.com/sopi22/chronobot/-/commit/4aa416a8e8fff86e824cf7d77f70f83f724a13ba), and the rest of the counting is in [CAPACITY.md](https://gitlab.com/sopi22/chronobot/-/blob/main/CAPACITY.md).
