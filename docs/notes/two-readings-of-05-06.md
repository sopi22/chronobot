# Two readings of 05/06
2026-12-13 · chronobot, parsing, python

chronobot finds a date anywhere in a message, and when the date can be read in two ways it sets nothing and asks.

```
> exam 05/06 at 0900
❓ '05/06' could be 5 June 2027 or 6 May 2027. Send one of these:
  • exam 2027-06-05 at 0900
  • exam 2027-05-06 at 0900
```

Both readings are normal, depending on where you went to school. A parser that picks one will be wrong for some of its users and won't say so. They get a green tick and find out in June.

## Cut the date out first

People put the date where they like. `1 pm 2028.06.02 call mom` and `2028.06.02 remind me to take my medicine at 1300` are both in my tests. So there is no grammar for the whole sentence. `find_date` runs 19 patterns over the message, each paired with the function that turns its match into a date, and takes the longest match:

```
found = [(m, handler) for pattern, handler in _CATALOGUE
         for m in pattern.finditer(text)]
best, handler = max(found, key=lambda pair: (
    pair[0].end() - pair[0].start(), -pair[0].start()))
```

Longest wins because "day after tomorrow" contains "tomorrow". The date is then cut out of the message, the clock time is searched for in what remains, and whatever is left after that is the reminder's text.

```mermaid
flowchart TD
    M[Message] --> D[Find the date, cut it out]
    D -->|two dates, or impossible| R[Refuse]
    D --> L{Part of a date left over?}
    L -->|yes| A[Ask]
    L -->|no| T[Find the time in the rest]
    T --> O{One date and one time?}
    O -->|yes| S[Set]
    O -->|no| A
```

## The leftovers

The left-over check in the middle came from a sentence that went wrong while I was building this. An earlier commit on the branch had no pattern for "after 172 days". It read `call mom after 172 days at 1300`, found a time, found no date, and set a reminder called "call mom days" for 13:00 the same day.

One more pattern fixes that sentence. The next unknown wording would have failed the same way, so [6e10edd](https://gitlab.com/sopi22/chronobot/-/commit/6e10eddda589b4981ddcfa888af6ec80508b4acd) also looks at what is left once the date is gone. If an amount of days, an ordinal or something close to a month name is still in there, part of the date was not understood, and the bot says which part.

| Sent on Monday 14 December 2026 | Answer |
|---|---|
| `1 pm 2028.06.02 call mom` | Set for Fri 2 Jun 2028, 13:00 |
| `exam friday at 0900` | Set for Fri 18 Dec 2026, 09:00 |
| `exam next friday at 0900` | Asks: 18 or 25 December |
| `exam 13/06 at 0900` | June has passed. Asks: 13 June 2027? |
| `call mom 172 days at 1300` | Asks: did not understand "172 days" |
| `exam 14 Dez at 0900` | Asks: did not understand "14 Dez" |
| `exam 31 April at 0900` | Refuses: that day does not exist |

"Next Friday" is the one people argue about. Some mean the coming one, others the one after, and both groups are sure. They all get the question, which costs one more message. The wrong Friday costs the appointment.

## The rules are a text file

Every rule stands in `tests/examples.txt` as a sentence, a bar and the expected answer:

```
call mom after 172 days at 1300 | 2027-06-04 13:00
call mom 172 days at 1300 | ASK: unclear date
```

There are 770 of these now. 507 set a reminder, 189 ask and 74 are refused. For each one that asks, the test also sends back every line the bot offered and checks that it sets a reminder with no further question. A second test writes dates in 12,720 combinations of order, separator and spelling, and checks every answer.
