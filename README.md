# chronobot

A Telegram reminder bot that does not guess your time.

You send it a message like `call mom at 5pm` and it reminds you at 5 pm. If the
time is unclear, it asks you first. For example `154` could be 1:54 in the
morning or in the afternoon, so the bot shows both and lets you pick. A wrong
reminder is worse than no reminder, so I made it ask.

You can try it on Telegram: **@ChronoSopiBot**

## What it can do

- Understands many ways of writing a time: `5pm`, `17:00`, `1354`, `154pm`,
  `noon`, `half past two`, `13.54`, `13h54`, and 24-hour military style like
  `1548H` or `1548 LT`.
- Understands dates too: `2028.06.02`, `2028-06-02`, `June 2, 2028`,
  `2 June 2028`, `Jun 2`, `June 2nd`, `in 3 days`, `after 172 days`,
  `4 days from now`, `2 weeks and 3 days from now`, `3 weeks from today`,
  `in 6 months`, `next week`, `day after tomorrow`, `Monday`, `this Friday`
  and `next Monday`.
- Minutes and hours from now: `call mom in 20 minutes`, `in two hours`,
  `in half an hour`, `in 1.5 hours`, `in 1 hour and 30 minutes`,
  `45 mins from now`. It counts from the current minute, up to 7 days.
  If the same message also has a date or a clock time, it asks which one
  you mean.
- Written dates in many shapes: `14DEC26`, `14-Dec-2026`, `Dec. 14th, '26`,
  `the fourteenth of December`, `fourteen December`, `the 14th`. A
  misspelled month like `decmber` gets a "did you mean 14 December?"
  question.
- If part of a date is left that it cannot read, like `call mom 172 days`
  or `14 Dez`, it asks instead of setting the reminder on the wrong day.
- The date, the time and the reminder text can come in any order.
  `study C# on June 2, 2028 at 9am`, `9am June 2, 2028 study` and
  `2028.06.02 13:00 dentist` all work.
- If a date is unclear, it asks. `2/6/2028` could be 2 June or 6 February,
  so it shows both. It also asks when you say `next Friday`, when you give a
  date with no time (it offers 09:00), when `June 2` has already passed this
  year, and when you say something like `after 1pm`, `in the afternoon` or
  `tomorrow morning`.
  Every choice comes as a ready line that you can copy and send back.
- One reminder has one time. If a message has two, like
  `call mom at 5pm and dad at 6pm`, it asks and does not pick one. You can
  send one message for each reminder, or keep it as one reminder with a
  ready line. A plain number like `911` or `13.54` in the text does not
  count as a second time.
- Rejects dates that do not exist, like `February 30` or
  `February 29, 2027`, and dates that have already passed.
- The reminder text can come before or after the time. `call mom at 5pm`,
  `5pm call mom` and `call mom 5pm` all work. A plain number like `1500`
  only counts as a time at the start or after `at`, because `pay 1500` is
  more likely money.
- Keeps the word "on" when it is part of the text: `turn the oven on at
  5pm` reminds you to "turn the oven on". Before a day or a date
  (`dentist on Friday`) the "on" is left out, as before.
- Every answer shows the date, so you can see if it is today or tomorrow.
- Understands `today` and `tomorrow`. If you say a time today that already
  passed, it tells you so. It does not move it to tomorrow without asking.
- Rejects times that cannot exist, like `1354pm`.
- Checks daylight saving time with real time zone data, also for dates far
  ahead. If a time does not exist on that day, or happens twice, it asks you.
- Sends the reminder as a new message when the time comes. You can have many
  reminders at once.
- If sending a reminder fails because of the network, it tries again at the
  next minute check, for up to one hour. It can happen that a reminder then
  comes twice. That is better than a reminder that never comes.
- Several reminders in one message: one line (or one part between `;`)
  is one reminder. A line with no time shares the time of the line that
  has one, so `tomorrow 9am` on the first line and three tasks below it
  set three reminders. If one line is not clear, nothing is set and the
  answer says which line to fix. The word "and" never splits a reminder.
- If you already have a reminder at the same time, the answer says so
  ("You already have 'call dad' at that time").
- Repeating reminders: `take medicine every day at 8pm`,
  `gym every Monday 0900`, `pay rent every 15th at 9am`. The clock time
  stays the same when the clocks change for daylight saving. `/pending`
  marks them "(every day)" and shows the next time; `/cancel` stops the
  whole series. Monthly ones go up to the 28th, so every month has the
  day. Repeats it does not do (`every 2 weeks`, `every weekday`,
  `every hour`) are refused with a message, never set as one reminder.
- A reminder comes with three buttons: **Done**, **Snooze 10 min** and
  **Tomorrow** (the same clock time, tomorrow). After a tap the message
  says what happened and the buttons are gone, so one reminder cannot be
  snoozed twice. On a reminder that is too old, the buttons say so.
- `/pending` shows your waiting reminders, earliest first, ten on a page
  (`/pending 2` for the next page). `/cancel 2` removes number 2 and says
  which one it removed, with a ready line to set it again. Each chat sees
  only its own reminders.
- `/timezone` sets your own time zone: a city (`/timezone Oslo`), a zone
  name (`/timezone Europe/Oslo`) or the hours from UTC (`/timezone +8`).
  Every answer and `/pending` then use your time, and `LT` means your
  zone. Reminders you already set keep their moment. A misspelled city gets
  "did you mean" lines to send back. Until you set one, the bot uses its
  default zone and says which.
- `/move 2 to 6pm` changes a reminder without cancelling it. Only a time
  keeps the date, only a date (`/move 2 Friday`) keeps the clock time,
  and `/move 2 tomorrow 9am` changes both. A repeating reminder can change
  its clock time. If the new time is unclear, it asks with ready `/move`
  lines and moves nothing.
- Find a reminder in a long list: `/pending dentist` or `/pending october`
  shows only the ones with those words, with their numbers. `/cancel
  dentist` works when exactly one reminder fits; if several fit, it lists
  them and cancels nothing.
- To-dos with no time: `/todo buy a notebook` puts it on a list, `/todos`
  shows the list, `/done 2` (or `/done notebook`) ticks one off and gives
  the line that puts it back. Several lines after `/todo` are several
  to-dos. Nothing goes off for a to-do. A chat can hold 100.
- A message with no time in it is still not set as anything. The answer
  says so and adds a hint: "No time needed? Keep it as a to-do: /todo ...".
- The same reminder sent twice is kept twice. Before, two reminders with the
  same text and time were saved as one.
- `/help` shows the same examples as `/start`. Any other command gets a
  short answer. It reads text only: for a photo, a voice message or a
  sticker it says so, and for an edited message it asks you to send it
  again as a new message.
- If the reminder could not be saved, it tells you, so you can send it
  again.
- If the answer to your message cannot be sent (Telegram out of reach for a
  moment), the bot tries once more a second later. If that fails too and
  nothing was saved, it asks Telegram to deliver your message again, so you
  still get an answer. If something was saved, it does not, so nothing is
  ever saved twice.

## Commands

| Command | What it does |
|---|---|
| `/menu` | Everything the bot can do, in one place, with examples |
| `/start` | A short welcome. Telegram sends it when someone opens the bot the first time |
| `/help` | All the ways to write a time |
| `/pending` | Your waiting reminders, earliest first. `/pending 2` is the next page, `/pending dentist` finds the ones with that word |
| `/cancel 2` | Removes reminder number 2. `/cancel dentist` works when exactly one fits |
| `/move 2 to 6pm` | Changes a reminder. `/move 2 Friday` changes the date, `/move 2 tomorrow 9am` both |
| `/todo buy a notebook` | Puts a to-do with no time on your list |
| `/todos` | Your to-do list. `/todos 2` is the next page, `/todos notebook` finds by a word |
| `/done 2` | Ticks off to-do number 2. `/done notebook` works when exactly one fits |
| `/timezone Oslo` | Sets your time zone. `/timezone` alone shows it |
| `/about` | Who made the bot, and its license |

`/todo`, `/cancel`, `/done` and `/move` can also be sent alone: the bot then
asks for the rest ("What should I add? Just type it.") and your next message
answers it. That is what happens when you pick a command from the "/" list.
It also happens on Telegram Web when you press Enter while that list is
open: only the command is sent and the words after it are dropped. To send
a command with its words in one go there, click the arrow button.

Everything else you send is read as a reminder.

## Example

```
(said on Monday 14 Dec 2026, 10:00)
You:  call mom at 1pm
Bot:  ✅ 'call mom' on Mon 14 Dec 2026 at 13:00 (Asia/Manila)

You:  154
Bot:  ❓ '154' could be 01:54 or 13:54. Send one of these:
  • 2026-12-15 at 0154
  • 2026-12-14 at 1354

You:  1354pm
Bot:  ❌ '1354pm': hour 13 is not valid with am/pm (must be 1-12)

You:  wake me up at 7am tomorrow
Bot:  ✅ 'wake me up' on Tue 15 Dec 2026 at 07:00 (Asia/Manila)

      I'll message you here the moment it's time.

(next morning)
Bot:  ⏰ Reminder: wake me up

You:  study C# on June 2, 2028 at 9am
Bot:  ✅ 'study C#' on Fri 2 Jun 2028 at 09:00 (Asia/Manila)

      I'll message you here the moment it's time.

You:  call mom 2/6/2028 at 1pm
Bot:  ❓ '2/6/2028' could be 2 June 2028 or 6 February 2028. Send one of these:
  • call mom 2028-06-02 at 1300
  • call mom 2028-02-06 at 1300

You:  4 days from now after 1pm call mom
Bot:  ❓ 'after 1pm' is not an exact time. Send this, or change the time:
  • call mom 2026-12-18 at 1300

You:  dentist February 30 at 9am
Bot:  ❌ 30 February does not exist. Check the day.
```

The ready lines use `0900` style for the time on purpose. To my bot `09:00`
could still be 9 in the evening, but `0900` is always 24-hour time.

## How it is built

| Part | What it does |
|---|---|
| `chrono_engine/` | Reads the time and the date from the text. Only uses Python's standard library. |
| `bot/bot.py` | The Telegram bot for running on your own computer (long polling). |
| `api/index.py` | The same bot as a small Flask function for Vercel (webhook). |
| `reminders.py` | Saves reminders in Upstash Redis and sends them when they are due. |
| `tests/` | 1613 tests with pytest. `tests/examples.txt` holds the example sentences, one per line, so I can add my own. |

Made with Python 3.12, [python-telegram-bot](https://github.com/python-telegram-bot/python-telegram-bot) 21.6, Flask, httpx and tzdata.

Four notes on how the harder parts work, and the faults behind them, are in [docs/notes/](docs/notes/).

## Run it on your computer

```bash
git clone https://gitlab.com/sopi22/chronobot.git
cd chronobot
python3 -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env
```

Get a bot token: open Telegram, message **@BotFather**, send `/newbot` and
follow the steps. Put the token in `.env`:

```
TELEGRAM_BOT_TOKEN=your-token-here
DEFAULT_TIMEZONE=Asia/Manila
```

Start the bot:

```bash
python -m bot.bot
```

The bot only answers while this program is running. On your own computer it
reads the time and replies, but it does not send reminders later. Reminders
need the Vercel setup below.

Run the tests:

```bash
pip install -r requirements-dev.txt
pytest
```

### With Docker

```bash
docker build -t chronobot .
docker run -d --name chronobot --env-file .env chronobot
```

`docker logs chronobot` should show `Application started`.

**Careful:** if your bot is already live on Vercel, do not start it on your
computer with the same token. Starting it locally removes the Vercel webhook
and the live bot stops answering. I found this out by accident. Make a second
bot with @BotFather for testing.

## Put it online with Vercel (free)

My laptop is not always on, so the real bot runs on Vercel. Vercel only runs
code when a request comes in, so Telegram sends each message to the bot
(a webhook) instead of the bot asking for new messages.

1. Sign up at [vercel.com](https://vercel.com) with your GitHub account.
2. New Project, choose your copy of this repo, Deploy.
3. In Settings, Environment Variables, add:
   - `TELEGRAM_BOT_TOKEN`
   - `DEFAULT_TIMEZONE` (for example `Asia/Manila`)
   - `WEBHOOK_SECRET_TOKEN` (a long random text, see `.env.example`)
4. Redeploy.
5. Tell Telegram where the bot lives. Run this once, with your own values:

```bash
curl "https://api.telegram.org/bot<TOKEN>/setWebhook" \
  -d "url=https://<your-project>.vercel.app/api/webhook" \
  -d "secret_token=<WEBHOOK_SECRET_TOKEN>"
```

**After a new bot token, do step 5 again.** When you replace the token in
BotFather (`/revoke`), Telegram forgets where the bot lives: the webhook
address is empty again, and the bot gets no messages and answers nobody.
Nothing shows an error. The order that works: new token in BotFather, the
new token in Vercel's `TELEGRAM_BOT_TOKEN`, redeploy, then step 5 with the
new token. To see what Telegram has stored, open
`https://api.telegram.org/bot<TOKEN>/getWebhookInfo` in your own browser:
`url` must be your address. Never paste a token into a chat or a file that
is shared.

### The "/" list and the description

Telegram shows a list of the bot's commands when someone types `/`, a menu
button beside the message field, and a short text in the empty chat before
Start is pressed. Telegram only knows them if it is told. Run this once
after the bot is online, and again after each change of the commands:

```bash
python scripts/set_menu.py
```

It reads the token from `.env`, sets the list, the description, the short
description and the menu button, then reads them back and prints them. The
list and the texts are in `bot/bot.py`. It never prints the token, and it
does not touch the webhook. The live bot does not run it.

### Reminders

A Vercel function forgets everything after each request, so reminders need
two more things:

1. **A place to keep them.** In your Vercel project open Storage, Browse
   Marketplace, and add **Upstash for Redis** (free). Vercel adds the
   connection settings by itself.
2. **Something that checks every minute.** Vercel's free timer only runs once
   a day, so I use [cron-job.org](https://cron-job.org) (free):
   - Add `CRON_SECRET` to the Vercel environment variables.
   - On cron-job.org make a job: URL
     `https://<your-project>.vercel.app/api/check-reminders`, method POST,
     every 1 minute. Under Advanced, Headers, add `Authorization` with the
     value `Bearer <your CRON_SECRET>`.

After that a reminder arrives within a minute of its time.

How many users this free setup can carry, and what it would cost to grow,
is in [CAPACITY.md](CAPACITY.md).

## Things I learned

- One Telegram bot can use a webhook or long polling, not both at once.
- Vercel sent every path to the same function, so I had to check the path
  inside the code to tell a Telegram message from the reminder check.
- A secret in a URL shows up in the request logs. I moved it to a header and
  changed the secret.
- Vercel's Python does not include time zone data. Adding `tzdata` fixed it.

## Licenses of the libraries

| Library | License |
|---|---|
| python-telegram-bot | LGPL-3.0 (used as a normal library, not changed) |
| Flask | BSD-3-Clause |
| httpx | BSD-3-Clause |
| tzdata | Apache-2.0 |
| pytest (tests only) | MIT |

Some ideas for how it should feel came from
[Etar Calendar](https://github.com/Etar-Group/Etar-Calendar). No code was
copied from it.

## License

MIT. See [LICENSE](LICENSE).

Copyright (c) 2026 Jhoana Sophia Munar
