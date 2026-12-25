"""The flags by which a command on an operator's machine is told where an AWS stack's sign-in
service is, shared by the handover, the first admin and `nora passkeys`."""

from __future__ import annotations

import argparse

from nora.config_identity import ManagedOryConfig


def add_address_flags(
    parser: argparse.ArgumentParser, *settings: str, required: bool = False,
) -> None:
    """A flag for each of `settings`, an address named as in `[identity.managed]`."""
    for name in settings:
        parser.add_argument(f"--{name.replace('_', '-')}", required=required, default="")


def add_region_flag(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--region", default="",
        help="[identity.managed] region: sign each Ory call as this machine's AWS role",
    )


def sign_in_settings(args: argparse.Namespace) -> ManagedOryConfig:
    """The `[identity.managed]` that the flags of a command say, by the names of its settings."""
    return ManagedOryConfig(**{
        name: value for name, value in vars(args).items() if name in ManagedOryConfig.model_fields})
