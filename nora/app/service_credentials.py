"""Credentials made at the host: the directory Nora's private door recognises her services by, and
`nora auth`, which issues a service's credential, the key pair notices are signed with, the master
key of the outside credentials and a database login for each process. None ever logs a secret."""

from __future__ import annotations

import argparse
import asyncio
import sys
from collections.abc import Callable
from pathlib import Path

from sqlalchemy.exc import DBAPIError

from nora.config import Config
from nora.infra.credentials import make_master_key
from nora.infra.push_keys import new_key_pair
from nora.infra.sql.process_logins import LoginsExistError, make_process_logins
from nora.web.v1.services import Services, issue_service_credential


def service_directory(cfg: Config) -> Services:
    """The services `[api.services]` and enabled bridged platforms register, each with the
    recogniser named in secret.toml; raises on a missing, malformed or shared one."""
    values = cfg.credentials
    return Services(
        (registration, values.get(env, "")) for registration, env in cfg.service_registrations()
    )


def add_auth_subcommand(
    subparsers: argparse._SubParsersAction[argparse.ArgumentParser],
    parent: argparse.ArgumentParser, database_url: Callable[[argparse.Namespace], str],
) -> None:
    """Register `nora auth` and what it makes."""
    auth = subparsers.add_parser("auth", parents=[parent], help="issue credentials at the host")
    auth_sub = auth.add_subparsers(dest="auth_command", required=True)
    service = auth_sub.add_parser(
        "service", parents=[parent],
        help="issue a credential for one of Nora's services, shown once and not stored",
    )
    service.set_defaults(func=cmd_auth_service)
    notifications = auth_sub.add_parser(
        "notifications", parents=[parent],
        help="make the key pair for telling devices that Nora wrote, shown once and not stored",
    )
    notifications.set_defaults(func=cmd_auth_notifications)
    master = auth_sub.add_parser(
        "master-key", parents=[parent],
        help="write the master key of the outside credentials to a new file, for [custody]",
    )
    master.add_argument("file", type=Path, help="a path only the main process reads")
    master.set_defaults(func=cmd_auth_master_key)
    logins = auth_sub.add_parser(
        "database-logins", parents=[parent],
        help="make a database login for each process, shown once and not stored",
    )
    logins.add_argument("--renew", action="store_true",
                        help="give the logins that are there new passwords")

    async def make_logins(args: argparse.Namespace) -> int:
        return await cmd_auth_database_logins(database_url(args), renew=args.renew)

    logins.set_defaults(func=make_logins)


async def cmd_auth_master_key(args: argparse.Namespace) -> int:
    """Write a new master key and print its public half; a file that is there stays."""
    try:
        public = make_master_key(args.file)
    except FileExistsError:
        sys.stderr.write(f"{args.file} is there and was not touched: whoever replaces a master key "
                         "loses every credential given under it.\n")
        return 1
    except OSError as exc:
        sys.stderr.write(f"{args.file} cannot be written: {exc.strerror}\n")
        return 1
    sys.stdout.write(f"public_key {public.text}\n")
    sys.stderr.write(
        "Put it in config.toml as [custody] public_key, and the file as master_key_file. Keep a "
        "copy of the file apart from the database's backups: without it every credential given "
        "to Nora has to be given again.\n")
    return 0


async def cmd_auth_database_logins(url: str, *, renew: bool) -> int:
    """Print each process's own database address once."""
    try:
        made = await asyncio.to_thread(make_process_logins, url, renew=renew)
    except LoginsExistError as exc:
        sys.stderr.write(f"These logins are there: {exc}. --renew gives them new passwords, and "
                         "what runs with the old ones is then shut out.\n")
        return 1
    except DBAPIError as exc:
        sys.stderr.write("The logins were not made, and nothing changed: "
                         f"{str(exc.orig).partition(chr(10))[0]}\n")
        return 1
    for process, address in made.items():
        sys.stdout.write(f'NORA_{process.upper()}_DATABASE_URL = "{address}"\n')
    sys.stderr.write(
        "Put these in secret.toml under [credentials]. A process has its own login once it "
        "is recreated. NORA_MAIN_DATABASE_URL may not change the schema: with it, run `nora "
        "migrate` as the schema's owner before each release that has a migration.\n")
    return 0


async def cmd_auth_notifications(_args: argparse.Namespace) -> int:
    """Print a new key pair for `[api.notifications]` once."""
    public, private = new_key_pair()
    sys.stdout.write(f"public_key {public}\nprivate_key {private}\n")
    sys.stderr.write(
        "Put the public key in config.toml as [api.notifications] public_key, and the private key "
        "in secret.toml under the name its private_key_env gives; then restart Nora and her "
        "public door. A new pair ends every registration made for the old one.\n"
    )
    return 0


async def cmd_auth_service(_args: argparse.Namespace) -> int:
    """Print a new service credential once, and the recogniser Nora keeps for it."""
    credential, recogniser = issue_service_credential()
    sys.stdout.write(f"credential {credential}\nrecogniser {recogniser}\n")
    sys.stderr.write(
        "Give the credential to the service alone; Nora does not keep it and it is not shown "
        "again. Put the recogniser in secret.toml under the name the service's "
        "[api.services.<name>] recogniser_env gives, then restart both.\n"
        "For one of the platform bridges, make two pairs of its own: one for Nora calling the "
        "bridge (<PLATFORM>_BRIDGE_CREDENTIAL for Nora, <PLATFORM>_BRIDGE_RECOGNISER for the "
        "bridge), and one for the bridge posting to Nora's intake "
        "(<PLATFORM>_BRIDGE_INTAKE_CREDENTIAL for the bridge, "
        "<PLATFORM>_BRIDGE_INTAKE_RECOGNISER for Nora).\n"
    )
    return 0
