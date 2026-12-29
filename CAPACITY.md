# How many users can chronobot carry for free?

chronobot runs on three free services: Vercel (the code), Upstash Redis (the
saved reminders) and cron-job.org (the check every minute). Telegram sends
the messages. I wanted to know how far this goes before it breaks or costs
money.

All limits below come from the official pages, read on **13 December 2026**.
Limits change, so check the pages again before you trust a number.

## The free limits

| Service | Limit | Page |
|---|---|---|
| Vercel Hobby | 1,000,000 function calls a month | vercel.com/docs/plans/hobby |
| Vercel Hobby | 4 hours of Active CPU a month, 360 GB-hours of memory | vercel.com/docs/plans/hobby |
| Vercel Hobby | 100 GB Fast Data Transfer a month | vercel.com/docs/plans/hobby |
| Vercel Hobby | a function may run 300 seconds at most | vercel.com/docs/functions/limitations |
| Vercel Hobby | over the limit, Vercel can **pause** the project (error 503), and it does not come back on its own | vercel.com/docs/limits/fair-use-guidelines |
| Upstash Redis free | 500,000 commands a month (no daily limit listed) | upstash.com/docs/redis/overall/billing |
| Upstash Redis free | 250 MB of data (one table says 256 MB), 10 GB bandwidth a month | upstash.com/pricing/redis |
| Upstash Redis free | 10 MB per request, 100 MB per record, one database | upstash.com/pricing/redis |
| Upstash Redis free | over the limit, commands return an error | upstash.com/docs/redis/help/faq |
| Upstash Redis free | a free database with **no requests for about 30 days is deleted** (warning emails at day 15 and day 22; they keep a backup) | upstash.com/docs/redis/help/faq |
| cron-job.org | at most once a minute, 30 second timeout, reads 64 KB of the answer | cron-job.org/en/faq |
| cron-job.org | a job is switched off after more than 25 failures | cron-job.org/en/faq |
| Telegram | about 30 messages a second in total, about 1 a second in one chat, 20 a minute in a group | core.telegram.org/bots/faq |

Upstash counts every command, also inside a pipeline or a Lua script (a
script costs 1 plus 1 for each Redis call in it). So a script does not make
the minute check cheaper.

## What one user and one reminder cost

I counted the calls in the code:

| What happens | Vercel calls | Redis commands | Telegram messages |
|---|---|---|---|
| The minute check, nothing due | 1 | 1 (`ZRANGEBYSCORE`) | 0 |
| A message that sets a reminder | 1 | 4 (`GET` the chat's time zone, `ZRANGEBYSCORE` to see what else is at that time, `ZADD` into the shared list and into the chat's own list) | 1 (the answer) |
| A message with several reminders | 1 | 1, then 1 for each different time and 2 for each reminder | 1 |
| A message that asks or refuses | 1 | 1 (`GET` the chat's time zone) | 1 |
| A reminder going off | 0 (it rides on the minute check) | 2 (`ZREM` from both lists) | 1 |
| A repeating reminder going off | 0 | 4 (`ZADD` its next time into both lists, then `ZREM` this one from both) | 1 |
| `/pending` | 1 | 3 (`GET` the time zone, `GET` the "old ones copied" mark, `ZRANGE` the chat's list) | 1 |
| `/cancel 2` | 1 | 5 (the 3 of `/pending`, then `ZREM` from both lists) | 1 |
| `/pending dentist` (find by a word) | 1 | 3 (the same as `/pending`; the words are matched in the bot, not in storage) | 1 |
| `/move 2 to 6pm` | 1 | 7 (the 3 of `/pending`, `ZADD` at the new time into both lists, `ZREM` at the old time from both) | 1 |
| `/todo buy a notebook` (also with several lines) | 1 | 2 (`ZRANGE` the chat's to-do list to count it, one `ZADD` for all the lines) | 1 |
| `/todos` | 1 | 1 (`ZRANGE`) | 1 |
| `/done 2` | 1 | 2 (`ZRANGE`, `ZREM`) | 1 |
| `/timezone Oslo` | 1 | 2 (`GET` the old zone, `SET` the new one) | 1 |
| A tap on Done | 1 | 0 | 0 (the reminder message is rewritten) |
| A tap on Snooze or Tomorrow | 1 | 3 (`GET` the time zone, `ZADD` into both lists) | 0 |
| `/help`, `/about` | 1 | 0 | 1 |

- The minute check alone: 60 x 24 x 30 = **43,200** Vercel calls and 43,200
  Redis commands a month, even with no users.
- One reminder: 5 Redis commands (one to look for others at its time, two
  to save it, two to take it out). It
  was 2 before `/pending` and `/cancel`: each chat now has its own list
  beside the shared one, so the bot can show a chat its reminders without
  reading everybody's.
- Storage: one saved reminder is a short JSON text, about 150 to 650 bytes
  (the text can be up to 500 characters). 250 MB holds roughly 400,000 to
  1,500,000 waiting reminders.
- Reading the date and time takes about 0.07 ms of CPU per message on my
  laptop. I could not measure Vercel's own Active CPU without touching the
  live project. The real number is in the Vercel dashboard under Usage.

## How many users

Say an active user sends 4 messages a day and sets 2 reminders a day. That is
about 120 messages and 60 reminders a month.

- Upstash: 60 reminders x 5 commands, and 120 messages x 1 command to read
  the chat's time zone: (500,000 - 43,200) / 420 = about **1,090 users**.
  (3,800 before `/pending`, `/cancel` and `/timezone`.)
- Vercel calls: (1,000,000 - 43,200) / 120 = about 8,000 users.
- Telegram: no problem at this size.

Measured again after `/move` and finding by a word (26 December 2026): they
add nothing to a normal reminder. A move costs 7 commands when it is used.
If every user moved 5 reminders a month, that is 35 more commands each:
(500,000 - 43,200) / 455 = about 1,000 users.

Measured again after to-dos with no time (26 December 2026): they add
nothing to a reminder or to a normal message. The to-do commands do not read
the chat's time zone, so they cost 1 or 2 commands each. If every user also
added 20 to-dos a month, ticked them off and looked at the list 10 times,
that is 20 x 2 + 20 x 2 + 10 = 90 more commands each:
(500,000 - 43,200) / 510 = about 900 users. A chat can hold 100 to-dos, so
one chat cannot fill the storage.

So the free setup carries roughly **900 to 1,100 active users**, and
Upstash's commands run out first. Light users cost much less. Vercel's Active
CPU could be the real first limit, but I need the dashboard numbers to know.

## Weak points I found

1. **Many reminders in the same minute.** Before, one check sent at most 10
   reminders, one after the other. 500 reminders at 09:00 would have needed
   50 minutes.
2. **One `ZREM` per reminder, one after the other.** 200 reminders meant 200
   trips to Upstash in a row.
3. **Telegram's limit.** Sending fast can hit "too many requests" (429). Before,
   that reminder was lost.
4. **The free database can be deleted.** The minute check keeps it alive. But
   if cron-job.org switches the job off (more than 25 failures, for example
   when Vercel is down) and nobody writes to the bot for about 30 days, Upstash
   deletes the database with all reminders, even ones years ahead. I should
   read cron-job.org's failure emails.
5. **Vercel pauses the whole project** when a Hobby limit is passed. Then the
   bot stops answering, not just the reminders.
6. One time zone for everybody (`DEFAULT_TIMEZONE`). (Changed later: each
   chat can set its own with `/timezone`.)

## What I changed (still free)

- One check now handles up to **200** reminders instead of 10.
- The `ZREM` calls go out 20 at a time, so 200 reminders take 10 round trips
  instead of 200. Still one `ZREM` each, so a reminder is still
  "popped, not peeked" and two checks at once can never send it twice. The
  saved format in `chronobot:reminders` did not change.
- Reminders are sent **25 at a time, with a 1 second pause** between groups.
  That stays under Telegram's 30 a second. 200 reminders take about 8 seconds,
  well inside cron-job.org's 30 seconds. More than 200 wait for the next
  minute.
- If Telegram says "too many requests", the reminder is put back and the next
  check sends it, instead of losing it.
- Reminders far ahead are safe in Redis: saving is a single `ZADD` with no
  `EXPIRE`, and nothing trims the sorted set. A test checks this.

## When something fails (December 2026)

- **Sending fails.** A reminder is taken out of Redis before it is sent. If
  the send fails with a time out or a network error, it is put back and the
  next check tries again, for up to one hour after its time. After that it
  is given up and written to the log. It is not put back when the user has
  blocked the bot or the chat is gone.
- **An answer fails to send.** It is tried once more after one second. If
  both tries never reached Telegram and nothing was saved for the message,
  the bot answers Telegram with an error, and Telegram delivers the message
  again (for messages up to 10 minutes old). A message that comes again
  costs one more Vercel call and the same Redis commands as the first time.
  The function may run 30 seconds (`vercel.json`), enough for two tries.
- **A reminder can come twice.** A time out can mean Telegram did get the
  message. Then the retry sends it again.
- **One broken entry in Redis** no longer stops the others. It is dropped and
  written to the log.
- **Redis is down when you send a reminder.** The bot answers that it could
  not save it.
- Putting a reminder back costs one more Redis command for each try, so a
  reminder that fails for a whole hour costs about 120 commands.

### Limits I know about

- If the function stops between taking reminders out of Redis and sending
  them (for example Vercel ends it), those reminders are lost. Fixing this
  needs more Redis commands for every reminder, so I left it.
- If Redis goes down just when a failed reminder is put back, that reminder
  is lost. It is written to the log.

## If it grows (prices read 13 December 2026)

| Option | Price |
|---|---|
| Upstash pay as you go | $0.20 per 100,000 commands, storage $0.25 per GB, bandwidth free up to 200 GB |
| Upstash fixed plans | 250 MB $10 a month, 1 GB $20, 5 GB $100 |
| Vercel Pro | $20 a month with $20 of usage credit; extra function calls $0.60 per million |
| cron-job.org | free. You can give a monthly donation (sustaining member), you choose the amount, no extra rights |
| Telegram paid broadcast | 0.1 Stars per message above 30 a second, up to 1,000 a second. Needs a big Stars balance (the two Telegram pages say 10,000 and 100,000 Stars) |

Example: 1 million Redis commands a month on pay as you go is about $2. I
decide later if I need any of this. I signed up for nothing.

## Repeating reminders ("every Monday")

Built in v1.3.0. A repeating reminder is saved with its rule (weekday or
day of the month, time, time zone) next to the moment it goes off. Each
time it goes off, the check works out the next date with
`chrono_engine/dst.py` and saves it before this one is taken out, so 09:00
stays 09:00 across daylight saving. That costs two more Redis commands each
time (see the table above). `/cancel` stops the series.
