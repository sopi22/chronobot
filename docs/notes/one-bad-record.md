# One bad record took the whole minute with it
2026-12-26 · chronobot, redis, python

A stored reminder that could not be read stopped the check after the others had already left storage, so nobody due in that minute got a message.

My test puts five reminders in the same minute. Two are fine, and three are damaged in different ways: text that isn't JSON, an entry with a chat id and nothing else, a list where an object should be. The old code did this with them:

```
reminders.py:108: in pop_due_reminders
    data = json.loads(raw)
json.decoder.JSONDecodeError: Expecting value: line 1 column 1 (char 0)
```

An exception in a check that runs every minute sounds harmless, because the next check is sixty seconds away. The next check finds nothing. By line 108 all five were out of Redis, including the two good ones.

## Remove first, read after

Reminders live in one Redis sorted set, scored by the time they are due. Once a minute chronobot asks for everything with a score in the past, removes each entry with `ZREM`, and sends what it removed.

Removing before sending is deliberate. `ZREM` answers 1 to the caller that took the entry out and 0 to anyone who came later, so when two checks overlap, one of them sends and the other keeps quiet. I wanted to keep that. It does mean that everything after the `ZREM` is handling the only copy.

```mermaid
sequenceDiagram
    participant C as Check
    participant R as Redis
    participant T as Telegram
    C->>R: what is due?
    R-->>C: A, damaged, B
    C->>R: ZREM all three
    R-->>C: 1, 1, 1
    Note over C: damaged one<br/>raises an error
    Note over T: A and B never arrive
```

## The network could do it too

The removals go out together through `asyncio.gather`. By default `gather` raises the first exception it meets and the caller never sees the other results, although those requests ran and their entries are gone. One slow answer from Redis had the same effect as one damaged record. The second new test fails a single removal out of three, and against the old code it ends in `httpx.ReadTimeout: slow` with the two finished removals lost.

Nobody reported either case. I found them by reading `pop_due_reminders` line by line, after fixing [a failed send that dropped its reminder](https://gitlab.com/sopi22/chronobot/-/commit/94528a93b5e7c976a3dfd2947f36f2cbf2eade3b).

## Every entry fails alone

```
removed = await asyncio.gather(
    *(_redis_command(client, url, token, "ZREM", _KEY, raw)
      for raw in raw_members),
    return_exceptions=True,
)
failed = [r for r in removed if isinstance(r, BaseException)]
if failed and len(failed) == len(removed):
    raise failed[0]

for raw, was_removed in zip(raw_members, removed):
    if isinstance(was_removed, BaseException) or not was_removed:
        continue
    try:
        due.append(_read(raw))
    except (ValueError, KeyError, TypeError):
        logger.error(
            "A stored reminder could not be read and was dropped: %.200r", raw)
```

When every removal fails, Redis is down, and that still raises. The check then answers with an error, which is what the service that calls it should see.

A damaged entry is dropped for good. It has no text or no time, so there is nothing to send, and putting it back would only bring the same error a minute later. The log keeps its first 200 characters.

The change is [4657fb8](https://gitlab.com/sopi22/chronobot/-/commit/4657fb8b48ce1880a7aa52f6bd5dcfa9c141edb8). The five go in, `first` and `last` come out, and three lines in the log say what happened to the rest.
