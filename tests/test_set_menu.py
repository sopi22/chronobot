"""scripts/set_menu.py gives Telegram the "/" list, the two descriptions
and the menu button. Telegram is replaced by a fake here: no call leaves
the computer, and the token is a made-up one."""
from __future__ import annotations

import importlib.util
import io
import json
import urllib.error
from pathlib import Path
from unittest.mock import patch

import pytest

from bot.bot import BOT_DESCRIPTION, BOT_SHORT_DESCRIPTION, COMMANDS

TOKEN = "123456789:AAfake-token-for-tests-only-0123456789"
SCRIPT = Path(__file__).parent.parent / "scripts" / "set_menu.py"


@pytest.fixture
def set_menu():
    spec = importlib.util.spec_from_file_location("set_menu", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def env_file(tmp_path):
    path = tmp_path / ".env"
    path.write_text(f"DEFAULT_TIMEZONE=Asia/Manila\nTELEGRAM_BOT_TOKEN={TOKEN}\nWEBHOOK_SECRET_TOKEN=webhook-secret\n", encoding="utf-8")
    return path


class FakeTelegram:
    """Keeps what it is given and gives it back, like Telegram does."""

    def __init__(self, fail=None):
        self.calls = []          # (method, data)
        self.kept = {}
        self.fail = fail or {}   # method -> an exception to raise

    def __call__(self, request, timeout=None):
        method = request.full_url.rsplit("/", 1)[1]
        data = json.loads(request.data or b"{}")
        self.calls.append((method, data))
        assert f"/bot{TOKEN}/" in request.full_url
        if method in self.fail:
            raise self.fail[method](request.full_url)
        if method.startswith("set"):
            self.kept[method[3:]] = data
            result = True
        else:
            kept = self.kept.get(method[3:], {})
            result = {
                "getMyCommands": kept.get("commands", []),
                "getMyDescription": {"description": kept.get("description", "")},
                "getMyShortDescription": {"short_description": kept.get("short_description", "")},
                "getChatMenuButton": kept.get("menu_button", {"type": "default"}),
            }[method]
        return io.BytesIO(json.dumps({"ok": True, "result": result}).encode())


def _run(set_menu, env_file, telegram, capsys):
    with patch("urllib.request.urlopen", new=telegram):
        code = set_menu.main(env_file)
    return code, capsys.readouterr().out


def test_it_sets_the_four_things_from_bot_py_and_reads_them_back(set_menu, env_file, capsys):
    telegram = FakeTelegram()
    code, out = _run(set_menu, env_file, telegram, capsys)
    assert code == 0
    assert [method for method, _ in telegram.calls] == [
        "setMyCommands", "setMyDescription", "setMyShortDescription", "setChatMenuButton",
        "getMyCommands", "getMyDescription", "getMyShortDescription", "getChatMenuButton",
    ]
    assert telegram.kept["MyCommands"] == {"commands": [{"command": c, "description": t} for c, t in COMMANDS]}
    assert telegram.kept["MyDescription"] == {"description": BOT_DESCRIPTION}
    assert telegram.kept["MyShortDescription"] == {"short_description": BOT_SHORT_DESCRIPTION}
    assert telegram.kept["ChatMenuButton"] == {"menu_button": {"type": "commands"}}
    assert "/menu  🌸 Everything I can do" in out and "menu button: commands" in out
    assert out.strip().endswith("All four are as in bot/bot.py.")


def test_it_never_touches_the_webhook_or_reads_messages(set_menu, env_file, capsys):
    telegram = FakeTelegram()
    _run(set_menu, env_file, telegram, capsys)
    for method, _ in telegram.calls:
        assert "ebhook" not in method and method not in ("getUpdates", "sendMessage", "deleteMyCommands"), method


def test_the_token_is_never_printed(set_menu, env_file, capsys):
    _, out = _run(set_menu, env_file, FakeTelegram(), capsys)
    assert TOKEN not in out and "api.telegram.org" not in out and "webhook-secret" not in out


@pytest.mark.parametrize("kind", ["no network", "time out", "wrong token", "telegram says no"])
def test_a_failed_call_prints_the_kind_of_error_only_and_stops(set_menu, env_file, capsys, kind):
    def http_error(code, text):
        return lambda url: urllib.error.HTTPError(url, code, "x", {}, io.BytesIO(json.dumps({"ok": False, "description": text}).encode()))

    failure = {
        "no network": lambda url: urllib.error.URLError(f"could not reach {url}"),
        "time out": lambda url: TimeoutError(f"timed out on {url}"),
        "wrong token": http_error(401, "Unauthorized"),
        "telegram says no": http_error(400, f"Bad Request: something about bot{TOKEN}"),
    }[kind]
    telegram = FakeTelegram(fail={"setMyDescription": failure})
    code, out = _run(set_menu, env_file, telegram, capsys)
    assert code == 1
    assert "Could not set the description" in out and "Nothing after it was tried." in out
    assert TOKEN not in out and "api.telegram.org" not in out
    assert [method for method, _ in telegram.calls] == ["setMyCommands", "setMyDescription"]


@pytest.mark.parametrize("content", ["", "DEFAULT_TIMEZONE=UTC\n", "TELEGRAM_BOT_TOKEN=\n", "TELEGRAM_BOT_TOKEN=   \n"])
def test_no_token_in_the_file_makes_no_call(set_menu, tmp_path, capsys, content):
    path = tmp_path / ".env"
    path.write_text(content, encoding="utf-8")
    telegram = FakeTelegram()
    code, out = _run(set_menu, path, telegram, capsys)
    assert code == 1 and telegram.calls == [] and "No TELEGRAM_BOT_TOKEN" in out


def test_a_missing_env_file_makes_no_call(set_menu, tmp_path, capsys):
    telegram = FakeTelegram()
    code, out = _run(set_menu, tmp_path / "nowhere" / ".env", telegram, capsys)
    assert code == 1 and telegram.calls == []


def test_it_says_so_when_telegram_kept_something_else(set_menu, env_file, capsys):
    telegram = FakeTelegram()

    def forgetful(request, timeout=None):
        answer = FakeTelegram.__call__(telegram, request, timeout)
        if request.full_url.endswith("/getMyShortDescription"):
            return io.BytesIO(json.dumps({"ok": True, "result": {"short_description": "an old text"}}).encode())
        return answer

    with patch("urllib.request.urlopen", new=forgetful):
        code = set_menu.main(env_file)
    out = capsys.readouterr().out
    assert code == 1 and "NOT the same as in bot/bot.py" in out


def test_a_token_with_a_line_end_or_spaces_around_it_is_read_clean(set_menu, tmp_path):
    path = tmp_path / ".env"
    path.write_bytes(f"\ufeffTELEGRAM_BOT_TOKEN =  {TOKEN}  \r\n".encode("utf-8"))
    assert set_menu.read_token(path) == TOKEN


@pytest.mark.parametrize("method, name", [
    ("getMyCommands", "the list"), ("getMyDescription", "the description"),
    ("getMyShortDescription", "the short description"), ("getChatMenuButton", "the menu button"),
])
def test_a_failed_read_back_is_said_as_that_and_not_as_a_wrong_text(set_menu, env_file, capsys, method, name):
    # Seen for real: the internet dropped one call, and the script said
    # "NOT the same as in bot/bot.py" although everything was set.
    telegram = FakeTelegram(fail={method: lambda url: urllib.error.URLError(f"could not reach {url}")})
    code, out = _run(set_menu, env_file, telegram, capsys)
    assert code == 1
    assert f"All four were set, but I could not read {name} back" in out
    assert "NOT the same" not in out and "All four are as in" not in out
    assert TOKEN not in out and "api.telegram.org" not in out
    assert [m for m, _ in telegram.calls][:4] == ["setMyCommands", "setMyDescription", "setMyShortDescription", "setChatMenuButton"]
