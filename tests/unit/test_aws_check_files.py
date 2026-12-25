"""`make aws-up` reads the four files as her functions will, before it changes anything on AWS."""

import asyncio
import functools
import runpy
import tomllib
from pathlib import Path

import pytest
import tomlkit

from nora.testing.telegram_bot_api import FakeBotApi

CHECK = runpy.run_path(str(Path(__file__).resolve().parents[2] / "deploy/aws/check_files.py"))
TOKEN = "7000000001:made-up-token"  # noqa: S105 -- generated, never a real one


@pytest.fixture
def files(example_config_path, monkeypatch) -> Path:
    """A folder with the example, told to answer on Telegram, and its secrets."""
    for name in (*CHECK["FROM_THE_STACK"], "AWS_REGION", "SIGN_IN"):
        monkeypatch.setenv(name, "")  # so that what the check sets is put back
    config = tomllib.loads(example_config_path.read_text())
    config["platforms"]["telegram"] = {"enabled": True, "webhook": True, "account_key": "made-up",
                                       "base_url": "http://127.0.0.1:18094"}
    example_config_path.write_text(tomlkit.dumps(config))
    _secrets(example_config_path.parent, TOKEN)
    return example_config_path.parent


def _secrets(folder: Path, token: str) -> None:
    (folder / "secret.toml").write_text(tomlkit.dumps({"credentials": {
        "OMNIROUTE_API_KEY": "made-up", "TELEGRAM_BOT_TOKEN": token}}))


@pytest.fixture
async def wrong(aiohttp_server, files):
    """The check, asking a Telegram that knows one bot."""
    server = await aiohttp_server(FakeBotApi(token=TOKEN).app())
    check = functools.partial(
        CHECK["wrong"], files, "ap-southeast-1", telegram=str(server.make_url("")))
    return lambda: asyncio.to_thread(check)


async def test_files_that_she_can_start_with_pass(wrong):
    assert await wrong() == ""


@pytest.mark.parametrize(("token", "says"), [
    ("7000000001:another-one", "Telegram refused the bot token in TELEGRAM_BOT_TOKEN."),
    ("", "secret.toml has no TELEGRAM_BOT_TOKEN.")])
async def test_a_token_that_telegram_refuses_is_named_and_not_shown(files, wrong, token, says):
    _secrets(files, token)
    assert await wrong() == says


async def test_a_setting_she_does_not_know_is_named(files, wrong):
    config = files / "config.toml"
    config.write_text(config.read_text() + "\n[made_up]\nsetting = 1\n")
    assert "made_up" in await wrong()


def test_a_telegram_that_cannot_be_reached_is_said_and_stops_nothing(files, capsys):
    assert CHECK["wrong"](files, "ap-southeast-1", telegram="http://127.0.0.1:9") == ""
    assert "could not be asked" in capsys.readouterr().out
