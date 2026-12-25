"""Credentials made at the host: the directory Nora's private door recognises her services by,
`nora auth service`, which issues one credential, and `nora auth notifications`, which makes the
key pair notices are signed with. None ever logs a secret."""

from __future__ import annotations

import argparse
import sys

from nora.config import Config
from nora.infra.push_keys import new_key_pair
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
    """Register `nora auth service` and `nora auth notifications`."""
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
        "For one of the platform bridges it is the other way round: the credential is Nora's, as "
        "<PLATFORM>_BRIDGE_CREDENTIAL, and the recogniser the bridge's, as "
        "<PLATFORM>_BRIDGE_RECOGNISER. Make a pair of its own for each bridge.\n"
    )
    return 0
