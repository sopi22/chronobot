"""Give Telegram the bot's "/" list, its description and its menu button.

Run it by hand, once after the bot is online and again after a change of
the commands or these texts:

    python scripts/set_menu.py            (reads .env beside the README)
    python scripts/set_menu.py path/to/.env

The list and the texts come from bot/bot.py; there is no second copy here.
The live bot never runs this: Telegram keeps what it is given.

It reads the token from the .env file itself. It never prints the token,
and for a call that fails it prints only what kind of error it was, never
the address of the call (the address holds the token). It does not touch
the webhook and it does not start the bot.
"""
from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from bot.bot import BOT_DESCRIPTION, BOT_SHORT_DESCRIPTION, COMMANDS  # noqa: E402


def read_token(env_path: Path) -> str:
    """The value of TELEGRAM_BOT_TOKEN in the file, or '' if it is not there."""
    try:
        lines = env_path.read_text(encoding="utf-8-sig").splitlines()
    except OSError:
        return ""
    for line in lines:
        key, found, value = line.partition("=")
        if found and key.strip() == "TELEGRAM_BOT_TOKEN":
            return value.strip()
    return ""


def call(token: str, method: str, data: dict | None = None) -> dict:
    """One call to Telegram. Returns Telegram's answer, or
    {"ok": False, "description": <kind of error>} with no address in it."""
    body = json.dumps(data or {}).encode()
    request = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/{method}", data=body, headers={"Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(request, timeout=15) as answer:
            return json.load(answer)
    except urllib.error.HTTPError as error:
        try:
            said = str(json.load(error).get("description", ""))
        except (ValueError, AttributeError):
            said = ""
        return {"ok": False, "description": f"Telegram said {error.code} {said}".replace(token, "(hidden)").strip()}
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as error:
        return {"ok": False, "description": f"no answer from Telegram ({type(error).__name__})"}


def main(env_path: Path) -> int:
    token = read_token(env_path)
    if not token:
        print(f"No TELEGRAM_BOT_TOKEN in {env_path}. Put the token there and run this again.")
        return 1
    steps = [
        ("the list behind \"/\"", "setMyCommands", {"commands": [{"command": c, "description": t} for c, t in COMMANDS]}),
        ("the description", "setMyDescription", {"description": BOT_DESCRIPTION}),
        ("the short description", "setMyShortDescription", {"short_description": BOT_SHORT_DESCRIPTION}),
        ("the menu button", "setChatMenuButton", {"menu_button": {"type": "commands"}}),
    ]
    for name, method, data in steps:
        done = call(token, method, data)
        if not done.get("ok"):
            print(f"Could not set {name}: {done.get('description')}. Nothing after it was tried.")
            return 1
        print(f"set: {name}")

    # Read the four things back. A call that fails here has changed nothing:
    # all four were set above. So it is said as what it is, "could not read
    # it back", and not as "Telegram kept something else".
    read = {}
    for name, method in (
        ("the list", "getMyCommands"), ("the description", "getMyDescription"),
        ("the short description", "getMyShortDescription"), ("the menu button", "getChatMenuButton"),
    ):
        answer = call(token, method)
        if not answer.get("ok"):
            print(f"All four were set, but I could not read {name} back: {answer.get('description')}. Run this again to see them.")
            return 1
        read[method] = answer.get("result")

    print()
    print("What Telegram has now:")
    listed = read["getMyCommands"] or []
    for row in listed:
        print(f"  /{row.get('command')}  {row.get('description')}")
    description = (read["getMyDescription"] or {}).get("description", "")
    short = (read["getMyShortDescription"] or {}).get("short_description", "")
    button = (read["getChatMenuButton"] or {}).get("type", "")
    print(f"  description: {len(description)} letters, starts {description[:40]!r}")
    print(f"  short description: {short!r}")
    print(f"  menu button: {button}")
    same = (
        [(row.get("command"), row.get("description")) for row in listed] == list(COMMANDS)
        and description == BOT_DESCRIPTION and short == BOT_SHORT_DESCRIPTION and button == "commands"
    )
    print("All four are as in bot/bot.py." if same else "NOT the same as in bot/bot.py: look at the lines above.")
    return 0 if same else 1


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / ".env"))
