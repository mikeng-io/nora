"""Nora's own services at the host: the directory her private door recognises them by, and
`nora auth service`, which issues one credential. Neither ever logs a credential or recogniser."""

from __future__ import annotations

import argparse
import sys

from nora.config import Config
from nora.web.v1.services import Services, issue_service_credential


def service_directory(cfg: Config) -> Services:
    """The services `[api.services]` registers, each with the recogniser its `recogniser_env`
    names in secret.toml; raises on a missing, malformed or shared one."""
    values = cfg.credentials
    return Services(
        (registration, values.get(env, "")) for registration, env in cfg.api.registrations()
    )


def add_auth_subcommand(
    subparsers: argparse._SubParsersAction[argparse.ArgumentParser],
    parent: argparse.ArgumentParser,
) -> None:
    """Register `nora auth service`."""
    auth = subparsers.add_parser("auth", parents=[parent], help="issue credentials at the host")
    auth_sub = auth.add_subparsers(dest="auth_command", required=True)
    service = auth_sub.add_parser(
        "service", parents=[parent],
        help="issue a credential for one of Nora's services, shown once and not stored",
    )
    service.set_defaults(func=cmd_auth_service)


async def cmd_auth_service(_args: argparse.Namespace) -> int:
    """Print a new service credential once, and the recogniser Nora keeps for it."""
    credential, recogniser = issue_service_credential()
    sys.stdout.write(f"credential {credential}\nrecogniser {recogniser}\n")
    sys.stderr.write(
        "Give the credential to the service alone; Nora does not keep it and it is not shown "
        "again. Put the recogniser in secret.toml under the name the service's "
        "[api.services.<name>] recogniser_env gives, then restart both.\n"
    )
    return 0
