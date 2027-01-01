"""One command line over Nora's two parts that need nothing else of hers: `nora.host_cli`, which
runs her with Docker, and `nora.clients`, which calls her API."""

from __future__ import annotations

import argparse
import os
import signal
import sys
from collections.abc import Sequence

from nora import __version__
from nora.clients import (
    EXIT_WRONG_USE,
    add_call_subcommands,
    add_mcp_subcommand,
    add_sign_in_subcommands,
    do_command,
    get_command,
    mcp_command,
    run_login,
    run_logout,
)
from nora.host_cli import add_host_subcommands
from nora.host_cli.main import INTERRUPTED
from nora.host_cli.main import run as run_host_command

#: Where Nora's private door is, seen from the computer or container she runs in.
PRIVATE_DOOR = "http://127.0.0.1:9110"
_OPERATOR_TOKEN_ENV = "NORA_OPERATOR_TOKEN"  # noqa: S105 -- the name of a variable
#: Nora's own command inside her container, whose image puts no `nora` on the PATH.
INSIDE = "docker compose exec nora uv run --no-sync python -m nora"
#: The commands that need Nora's code or her database, which this distribution leaves out.
SERVER_COMMANDS = frozenset({
    "assess", "auth", "bridges", "config", "db", "groups", "lessons", "memory", "migrate",
    "openai-codex-login", "passkeys", "persons", "presence", "price", "public-door", "registry",
    "serve", "settings", "setup", "snapshot", "work-door", "xai-login",
})
#: Words people try that her own command has under another name; None where `nora up` does it.
_OTHER_NAMES = {"db": "migrate", "serve": None}


def _server_command(name: str) -> str:
    """Where to run it. Only its name is repeated, since a credential may have followed it."""
    inside = _OTHER_NAMES.get(name, name)
    if inside is None:
        return f"wrong use: 'nora {name}' runs inside Nora's container; start it with 'nora up'\n"
    return (f"wrong use: 'nora {name}' needs Nora's server, which nora-cli leaves out. Run it "
            "inside her container, from the instance's folder (~/.nora/instances/default unless "
            f"you chose another):\n  {INSIDE} {inside}\n")


def _operator_token() -> str:
    return os.environ.get(_OPERATOR_TOKEN_ENV, "").strip()


def _get(args: argparse.Namespace) -> int:
    return get_command(args, private_url=PRIVATE_DOOR, operator_token=_operator_token)


def _do(args: argparse.Namespace) -> int:
    return do_command(args, private_url=PRIVATE_DOOR, operator_token=_operator_token)


def _login(args: argparse.Namespace) -> int:
    return run_login(server=args.server, instance=args.instance)


def _logout(args: argparse.Namespace) -> int:
    return run_logout(server=args.server)


def _mcp(args: argparse.Namespace) -> int:
    signal.signal(signal.SIGINT, signal.SIG_DFL)  # or calls still waiting would hold the end up
    return mcp_command(args)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="nora", description="Run Nora on this computer, and call a Nora's API.",
        epilog="Commands that need Nora's server, such as 'nora migrate', run inside her "
               "container; each says how when you try it.")
    parser.add_argument("--version", action="version", version=f"nora {__version__}")
    commands = parser.add_subparsers(dest="command", required=True, metavar="command")
    shared = argparse.ArgumentParser(add_help=False)
    add_host_subcommands(commands)
    add_call_subcommands(commands, shared, private_url=PRIVATE_DOOR, get=_get, do=_do)
    add_sign_in_subcommands(commands, shared, login=_login, logout=_logout)
    add_mcp_subcommand(commands, shared, mcp=_mcp)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    words = sys.argv[1:] if argv is None else list(argv)
    if words and words[0] in SERVER_COMMANDS:
        sys.stderr.write(_server_command(words[0]))
        return EXIT_WRONG_USE
    args = build_parser().parse_args(words)
    if hasattr(args, "host_command"):
        return run_host_command(args)
    try:
        return int(args.func(args))
    except KeyboardInterrupt:
        sys.stderr.write("\nstopped\n")
        return INTERRUPTED
