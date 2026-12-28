"""`nora setup`: print the link with which the first person comes in to a Nora whom nobody looks
after (docs/design/system/connections.md «Set-up from nothing»). It asks for the database and the
address people reach her at, and for no sign-in service."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable
from urllib.parse import urlsplit

import aiohttp
from sqlalchemy.exc import SQLAlchemyError

from nora.config import Config
from nora.domain.set_up import LASTS
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.set_up_links import SqlSetUpLinks
from nora.people import SET_UP_PAGE, new_set_up_secret
from nora.web.v1.door import validate_portal_origin

#: What a browser takes a passkey on without `https`.
_THIS_MACHINE = frozenset({"localhost", "127.0.0.1", "::1"})
_WAIT_SECONDS = 10.0


def add_set_up_subcommand(
    subparsers: argparse._SubParsersAction[argparse.ArgumentParser],
    parent: argparse.ArgumentParser,
    config: Callable[[argparse.Namespace], Config], database_url: Callable[[Config], str],
) -> None:
    """Register `nora setup`."""
    async def run(args: argparse.Namespace) -> int:
        cfg = config(args)
        return await print_link(cfg, database_url(cfg))

    subparsers.add_parser(
        "setup", parents=[parent],
        help="print the link with which the first person comes in, while nobody looks after Nora",
    ).set_defaults(func=run)


def address(cfg: Config) -> str:
    """Where people reach her, or why no passkey can be made there."""
    from nora.app.cli import CliError

    origin = cfg.api.public.portal_origin
    if cfg.identity.backend != "managed" or not cfg.api.public.enabled:
        raise CliError("nobody can sign in here: it takes [api.public] enabled = true and "
                       '[identity] backend = "managed"')
    if not origin:
        raise CliError("give the address people will reach her at first, as [api.public] "
                       "portal_origin: a passkey belongs to one address")
    try:
        validate_portal_origin(origin)
    except ValueError as exc:
        raise CliError(f"[api.public] portal_origin: {exc}") from None
    found = urlsplit(origin)
    if found.scheme != "https" and found.hostname not in _THIS_MACHINE:
        raise CliError(f"no browser makes a passkey at {origin}: it takes https, or this machine "
                       "itself as localhost")
    return origin


async def answers(origin: str) -> bool:
    """Whether her public door answers there, asked for what everybody may read."""
    try:
        async with aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=_WAIT_SECONDS)) as http, http.post(
                    f"{origin}/v1/sign-in/ways", json={}, headers={"Origin": origin},
                    allow_redirects=False) as answer:
            return answer.status == 200 and "passkey" in await answer.json()
    except (TimeoutError, aiohttp.ClientError, OSError, ValueError):
        return False


async def print_link(cfg: Config, url: str) -> int:
    """Make a link, which ends the one before, and print it once."""
    from nora.app.cli import CliError

    origin, secret = address(cfg), new_set_up_secret()
    engine = create_sql_engine(url)
    try:
        until = await SqlSetUpLinks(engine).make(secret)
    except (SQLAlchemyError, OSError) as exc:  # its own words may quote the address
        raise CliError(f"no link was made: the database cannot be used ({type(exc).__name__})"
                       ) from None
    finally:
        await engine.dispose()
    if until is None:
        raise CliError("no link was made: somebody looks after this Nora already, or did. To name "
                       "another administrator see «Bootstrap the first admin» in "
                       "docs/engineering/managed-identity-handoff.md")
    if not await answers(origin):
        print(f"Nothing of hers answers at {origin} from here yet. The link works once it does: "
              "see that her public door runs and that this address leads to it.", file=sys.stderr)
    print(f"{origin}{SET_UP_PAGE}#{secret}")
    print(f"Whoever opens it first looks after this Nora, so give it to nobody else. It works "
          f"once, for {LASTS.seconds // 60} minutes, until {until:%H:%M %Z}; `nora setup` prints "
          "another, which ends this one.", file=sys.stderr)
    return 0
