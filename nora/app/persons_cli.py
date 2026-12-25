"""The `nora persons` commands, and what `recognise` does: say yes to face recognition for a person
who asked, at the host, where identities come from files and nobody can sign in to say it."""

from __future__ import annotations

import argparse
from collections.abc import Awaitable, Callable
from contextlib import AsyncExitStack

from sqlalchemy.exc import SQLAlchemyError

from nora.app.composition_recognition import ways_in
from nora.app.recognition_check import check, render
from nora.config import Config
from nora.infra.sql.engine import create_sql_engine
from nora.people import OPERATOR, SqlRecognitionChoice, answered
from nora.persons import Persons

Command = Callable[[argparse.Namespace], Awaitable[int]]


class RecognitionCliError(Exception):
    """Recognition could not be turned on for the person."""


def add_persons_subcommand(
    subparsers: argparse._SubParsersAction[argparse.ArgumentParser],
    parent: argparse.ArgumentParser,
    *, pending: Command, scan_limit: int,
) -> None:
    """Register `nora persons`."""
    persons = subparsers.add_parser(
        "persons", parents=[parent], help="identity mapping helpers",
    )
    persons_sub = persons.add_subparsers(dest="persons_command", required=True)
    listing = persons_sub.add_parser(
        "pending", parents=[parent],
        help="senders in the audit DB that map to nobody, with a paste-ready stanza",
    )
    listing.add_argument(
        "--limit", type=int, default=scan_limit,
        help=f"unattributed audit rows to scan (default {scan_limit})",
    )
    listing.set_defaults(func=pending)
    yes = persons_sub.add_parser(
        "recognise", parents=[parent],
        help="say yes to face recognition for someone who asked you to",
    )
    yes.add_argument("person_id", help="their id in identity.toml")
    yes.set_defaults(func=recognise)
    persons_sub.add_parser(
        "recognition-check", parents=[parent],
        help="counts only, changes nothing: the rooms that hold an unregistered account, and the "
             "members that including them would cover",
    ).set_defaults(func=recognition_check)


async def recognise(args: argparse.Namespace) -> int:
    """`nora persons recognise`."""
    from nora.app.cli import CliError, _config, _database_url, _persons

    cfg = _config(args)
    try:
        print(await turn_on_for(cfg, _database_url(cfg), _persons(cfg), args.person_id))
    except RecognitionCliError as exc:
        raise CliError(str(exc)) from exc
    return 0


async def recognition_check(args: argparse.Namespace) -> int:
    """`nora persons recognition-check`, READ ONLY."""
    from nora.app.cli import _config
    from nora.app.composition_readers import graph_read_dependencies

    cfg = _config(args)
    async with AsyncExitStack() as stack:
        _policy, _persons, engine, access = await graph_read_dependencies(stack, cfg)
        found = await check(engine, access, ways_in(cfg))
    print("\n".join(render(found)))
    return 0 if found.people is not None else 1


async def turn_on_for(cfg: Config, url: str, persons: Persons, person_id: str) -> str:
    """Turn `person_id` on under every id they have had, and say in one line what is true after."""
    if cfg.identity.backend != "file":
        raise RecognitionCliError(
            "people here sign in, so only they say yes to their own recognition, under You")
    canonical = persons.subject_id_for(person_id)
    if canonical not in persons.by_person:
        raise RecognitionCliError(f"identity.toml has no person {person_id!r}")
    ids = (canonical, *sorted(persons.former_ids_for(canonical)))
    engine = create_sql_engine(url)
    try:
        choices = SqlRecognitionChoice(engine)
        if answered(await choices.choices(ids), ids) == "on":
            return f"{canonical} had said yes to recognition already; nothing changed"
        await choices.turn_on(ids, set_by=OPERATOR)
        if answered(await choices.choices(ids), ids) != "on":
            raise RecognitionCliError(f"{canonical} still does not read as on; run it again")
    except (SQLAlchemyError, OSError) as exc:
        raise RecognitionCliError(
            f"the database could not be used: {type(exc).__name__}. Run it again once it is up"
        ) from exc
    finally:
        await engine.dispose()
    then = ("Nora learns their face from the posts she holds; what an off erased stays erased"
            if cfg.media.recognition.enabled
            else "Nothing is learned while [media.recognition] is off")
    return f"{canonical} may be recognised. {then}"
