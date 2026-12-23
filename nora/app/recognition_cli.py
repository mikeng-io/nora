"""`nora persons recognise`: turn a person's face recognition on again at the host, where identities
come from files and nobody can sign in to do it themselves."""

from __future__ import annotations

from nora.config import Config
from nora.infra.sql.engine import create_sql_engine
from nora.people import SqlRecognitionChoice
from nora.persons import Persons

OPERATOR = "operator"


class RecognitionCliError(Exception):
    """Recognition could not be turned on for the person."""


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
    finally:
        await engine.dispose()
    return (f"{canonical} may be recognised again. What was learned before was erased, so Nora "
            "learns their face afresh from the posts she holds")
