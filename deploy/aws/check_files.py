"""Reads the four files in a folder as her functions on AWS will, with Nora's own loader, and asks
Telegram about the bot's token. Prints what is wrong, never a value. Run by deploy.py, among Nora's
own libraries."""

import asyncio
import os
import runpy
import sys
import tempfile
import tomllib
from pathlib import Path

import tomlkit

from nora.config import Config, ConfigError, load
from nora.platform.telegram.bot_api import BotApi, BotApiError, BotApiRefusedError

#: Stands for what only the stack knows, as start.py asks for it.
FROM_THE_STACK = {
    "BUCKET": "from-the-stack", "SPANS": "from-the-stack",
    "QUEUE": "arn:aws:sqs:us-east-1:000000000000:from-the-stack.fifo",
    "SCHEDULE_ROLE": "arn:aws:iam::000000000000:role/from-the-stack",
    "PORTAL": "https://from-the-stack.example/",
    "COMPUTER": "arn:aws:bedrock-agentcore:us-east-1:000000000000:"
                "code-interpreter-custom/from_the_stack-0000000000"}


def read(folder: Path, region: str) -> Config:
    os.environ.update(FROM_THE_STACK, AWS_REGION=region,
                      SIGN_IN=f"https://stack.execute-api.{region}.amazonaws.com")
    start = runpy.run_path(str(Path(__file__).with_name("start.py")))
    config = tomllib.loads((folder / "config.toml").read_text())
    start["_put"](config, start["settings"]())
    with tempfile.TemporaryDirectory() as there:  # links alone: no secret is copied
        (Path(there) / "nora").symlink_to(Path(__file__).resolve().parents[2] / "nora")
        (Path(there) / "secret.toml").symlink_to(folder / "secret.toml")
        return load(Path(there) / "config.toml", source=tomlkit.dumps(config).encode())


async def refused(cfg: Config, telegram: str) -> str:
    """Why the function that Telegram calls would not start, or nothing."""
    settings = cfg.platforms.telegram
    if not (settings.enabled and settings.webhook):
        return ""
    token = cfg.credentials.get(settings.bot_token_env)
    if not token:
        return f"secret.toml has no {settings.bot_token_env}."
    api = BotApi(token, base_url=telegram)
    try:
        await api.call("getMe", timeout=15)
    except BotApiRefusedError as exc:
        if exc.code in (401, 404):
            return f"Telegram refused the bot token in {settings.bot_token_env}."
    except BotApiError:
        print("Telegram could not be asked about the bot token.")
    finally:
        await api.close()
    return ""


def wrong(folder: Path, region: str, telegram: str = "https://api.telegram.org") -> str:
    try:
        return asyncio.run(refused(read(folder, region), telegram))
    except ConfigError as exc:
        return f"Nora cannot read these files: {exc}"


if __name__ == "__main__":
    sys.exit(wrong(Path(sys.argv[1]), sys.argv[2]) or None)
