"""The `nora passkeys` commands: what whoever runs Nora does at the host for somebody who has no
passkey yet, lost theirs or lent their phone (docs/operations/ory.md, «Passkeys at the host»).
For an AWS stack they run on the operator's own machine, with the flags that say where it is."""

from __future__ import annotations

import argparse
import os
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager

from aiohttp import ClientSession
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError

from nora.app.composition_notifications import forget_devices
from nora.app.sign_in_flags import add_address_flags, add_region_flag, sign_in_settings
from nora.config import Config
from nora.domain.authentication import HeldProof
from nora.domain.managed import ManagedPerson, Outcome, OutcomeStatus, PersonLifecycle
from nora.domain.managed_ports import BindingStore
from nora.infra.ory import OrySignInError
from nora.infra.sql.engine import create_sql_engine
from nora.people import HostProofs, managed_services, ory_session
from nora.policy import Policy

#: What a stack's commands call: `remove` opens a session at the public address.
_ADDRESSES = ("kratos_admin_url", "kratos_public_url")
_STACK = ("region", *_ADDRESSES)
_UNREAD = "it could not be read just now; try again"
_HALF_DONE = ("it could not be finished just now. Part of it may be done, and they may still be "
              "signed in somewhere: run the same command again until it says that they are signed "
              "out everywhere")


class PasskeysCliError(Exception):
    """What was asked at the host could not be done."""


def add_passkeys_subcommand(
    subparsers: argparse._SubParsersAction[argparse.ArgumentParser],
    parent: argparse.ArgumentParser,
) -> None:
    """Register `nora passkeys`."""
    group = subparsers.add_parser(
        "passkeys", parents=[parent],
        help="see, remove and replace somebody's passkeys and authenticator app at the host")
    commands = group.add_subparsers(dest="passkeys_command", required=True)
    for name, told in (
            ("show", "list what they have set up, with the id `remove` takes"),
            ("remove", "remove one, and sign them out everywhere"),
            ("code", "make a code, shown once, with which somebody who has none adds one")):
        command = commands.add_parser(name, parents=[parent], help=told)
        command.add_argument("person", help="their id, or their name exactly as Nora shows it")
        if name == "remove":
            command.add_argument("proof", help="the id that `show` gives")
        if name != "show":
            command.add_argument("--by", required=True, metavar="PERSON",
                                 help="who you are, for the record: your id or name")
        add_region_flag(command)
        add_address_flags(command, *_ADDRESSES)
        # None is a flag that was not given: an empty one still means a stack, and is refused.
        command.set_defaults(func=passkeys, **dict.fromkeys(_STACK))


async def passkeys(args: argparse.Namespace) -> int:
    """`nora passkeys show|remove|code`."""
    from nora.app.cli import CliError, _config, _database_url, _policy

    cfg = _config(args)
    try:
        if any(getattr(args, name) is not None for name in _STACK):
            cfg, url = _of_the_stack(cfg, args)
        else:
            url = _database_url(cfg)
        async with at_host(cfg, url, _policy(cfg)) as (host, bindings):
            print("\n".join(await carry_out(args, host, bindings)))
    except PasskeysCliError as exc:
        if args.region and isinstance(exc.__cause__, OrySignInError):
            raise CliError(str(exc.__cause__)) from exc  # no AWS sign-in: nothing was done
        raise CliError(str(exc)) from exc
    return 0


# A stack's functions are given these two, so the operator's files name neither.
def _of_the_stack(cfg: Config, args: argparse.Namespace) -> tuple[Config, str]:
    missing = [f"--{name.replace('_', '-')}" for name in _STACK if not getattr(args, name)]
    if missing:
        raise PasskeysCliError(f"for an AWS stack, give {' and '.join(missing)} too")
    # Never from secret.toml, which may hold the database of another installation.
    url = os.environ.get("DATABASE_URL", "")
    if not url:
        raise PasskeysCliError("set DATABASE_URL to the stack's database, as for the handover")
    try:
        managed = sign_in_settings(args)
    except ValidationError as exc:  # its own words hold no address
        raise PasskeysCliError("; ".join(error["msg"] for error in exc.errors())) from None
    # Not validated again: these commands call Kratos alone, so no Keto address is asked for.
    identity = cfg.identity.model_copy(update={"backend": "managed", "managed": managed})
    return cfg.model_copy(update={"identity": identity}), url


async def named(bindings: BindingStore, said: str) -> ManagedPerson:
    """The one person with this id or display name; never a guess between two."""
    found = await bindings.person(said)
    if found is not None:
        return found
    same = [person for person in await bindings.persons() if person.display_name == said]
    if len(same) == 1:
        return same[0]
    raise PasskeysCliError(
        f"nobody here has the id or name {said!r}" if not same else
        f"{len(same)} people are called {said!r}: give the id, one of "
        + ", ".join(sorted(person.person_id for person in same)))


def _checked(outcome: Outcome, words: dict[str, str]) -> None:
    if outcome.status is not OutcomeStatus.COMPLETE:
        raise PasskeysCliError(words.get(outcome.detail, _HALF_DONE))


def _line(proof: HeldProof) -> str:
    kind = "passkey" if proof.kind == "passkey" else "authenticator app"
    # Whoever added it wrote the label, so nothing in it may move or hide the line.
    label = "".join(c if c.isprintable() else "?" for c in proof.label or "-")
    return f"{proof.id}  {kind}  {label}  added {proof.added_at:%Y-%m-%d %H:%M %Z}"


async def carry_out(
    args: argparse.Namespace, host: HostProofs, bindings: BindingStore,
) -> Sequence[str]:
    """Do what was asked and say in lines what is true after."""
    person = await named(bindings, args.person)
    who, name = person.person_id, person.display_name or person.person_id
    if args.passkeys_command == "show":
        _, held = await host.held(who)
        if held is None:
            raise PasskeysCliError(_UNREAD)
        return [_line(proof) for proof in held] or [f"{name} has set up none"]
    by = (await named(bindings, args.by)).person_id
    if person.lifecycle is not PersonLifecycle.ACTIVE:
        raise PasskeysCliError(f"{name} is suspended and cannot sign in; let them in again first")
    if args.passkeys_command == "remove":
        _checked(await host.remove(who, args.proof, by=by),
                 {"no-such-proof": f"{name} has none with that id, and is signed out everywhere; "
                                   "`show` lists what they have"})
        return [f"removed; {name} is signed out everywhere"]
    outcome, code = await host.give_code(who, by=by)
    _checked(outcome, {
        "holds-a-proof": f"{name} still has a passkey or an authenticator app and proves "
                         "themselves with that. If it is lost, remove it first",
        "manages-nothing": f"{name} manages nothing, so the code of an ordinary sign-in is enough "
                           "for them to add a passkey under You"})
    return [
        f"{code}",
        f"For {name} alone, once, within ten minutes. Say it to them in person or in a call, never "
        "in a chat. They are signed out everywhere: they sign in, add a passkey under You, and "
        "type this code when Nora asks for it."]


@asynccontextmanager
async def at_host(
    cfg: Config, url: str, policy: Policy,
) -> AsyncIterator[tuple[HostProofs, BindingStore]]:
    """What the commands need, over the database and the sign-in service of this configuration."""
    if cfg.identity.backend == "file":
        raise PasskeysCliError("nobody signs in here, so there are no passkeys")
    engine = create_sql_engine(url)
    try:
        async with ClientSession() as session:
            services = managed_services(
                managed=cfg.identity.managed, policy=policy, engine=engine,
                session=await ory_session(cfg.identity.managed, session),
                credentials=cfg.credentials, sessions_ended=forget_devices(engine))
            if services.proofs is None:
                raise PasskeysCliError("this configuration names no service that holds passkeys")
            yield HostProofs(bindings=services.bindings, statements=services.statements,
                             proofs=services.proofs, registry=services.registry), services.bindings
    except (SQLAlchemyError, OSError, OrySignInError) as exc:
        raise PasskeysCliError(
            f"the database or the sign-in service could not be used ({type(exc).__name__}): "
            + _HALF_DONE) from exc
    finally:
        await engine.dispose()
