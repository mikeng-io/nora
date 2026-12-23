"""The `nora persons` commands, and what `recognise` does: turn a person's face recognition on again
at the host, where identities come from files and nobody can sign in to do it themselves."""

from __future__ import annotations

import argparse
from collections.abc import Awaitable, Callable

from sqlalchemy.exc import SQLAlchemyError

from nora.config import Config
from nora.infra.sql.engine import create_sql_engine
from nora.people import SqlRecognitionChoice
from nora.persons import Persons

OPERATOR = "operator"
Command = Callable[[argparse.Namespace], Awaitable[int]]


class RecognitionCliError(Exception):
    """Recognition could not be turned on for the person."""


def add_persons_subcommand(
    subparsers: argparse._SubParsersAction[argparse.ArgumentParser],
    parent: argparse.ArgumentParser,
    *, pending: Command, recognise: Command, scan_limit: int,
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
    again = persons_sub.add_parser(
        "recognise", parents=[parent],
        help="turn face recognition on again for someone who turned it off and asked for it back",
    )
    again.add_argument("person_id", help="their id in identity.toml")
    again.set_defaults(func=recognise)


async def turn_on_again(cfg: Config, url: str, persons: Persons, person_id: str) -> str:
    """Turn `person_id` on under every id they have had, and say in one line what is true after."""
    if cfg.identity.backend != "file":
        raise RecognitionCliError(
            "people here sign in, so only they turn their own recognition on, under You")
    canonical = persons.subject_id_for(person_id)
    if canonical not in persons.by_person:
        raise RecognitionCliError(f"identity.toml has no person {person_id!r}")
    ids = (canonical, *sorted(persons.former_ids_for(canonical)))
    engine = create_sql_engine(url)
    try:
        choices = SqlRecognitionChoice(engine)
        if all(choice.state != "off" for choice in await choices.choices(ids)):
            return f"{canonical} had not turned recognition off; nothing changed"
        await choices.turn_on(ids, set_by=OPERATOR)
        if any(choice.state == "off" for choice in await choices.choices(ids)):
            raise RecognitionCliError(f"{canonical} still reads as off; run it again")
    except (SQLAlchemyError, OSError) as exc:
        raise RecognitionCliError(
            f"the database could not be used: {type(exc).__name__}. Run it again once it is up"
        ) from exc
    finally:
        await engine.dispose()
    then = ("so Nora learns their face afresh from the posts she holds"
            if cfg.media.recognition.enabled
            else "and nothing is learned while [media.recognition] is off")
    return f"{canonical} may be recognised again. What was learned before was erased, {then}"
