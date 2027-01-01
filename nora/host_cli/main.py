"""The commands as words on a command line, by themselves or among the others of `nora`."""

from __future__ import annotations

import argparse
import signal
import sys
from collections.abc import Callable, Sequence
from typing import Any

from . import doctor, init, lifecycle, platforms
from .docker import Host
from .files import Instance
from .names import CAPABILITIES, DEFAULT_ORIGIN, PLATFORMS, HostError

Command = Callable[[argparse.Namespace, Host], int]
FAILED, WRONG_USE, INTERRUPTED = 1, 2, 130


def add_host_subcommands(
    subparsers: argparse._SubParsersAction[argparse.ArgumentParser],
) -> None:
    """Register the commands. Each leaves `host_command` for `run`, and `func` for a caller that
    awaits its commands."""
    def add(name: str, command: Command, told: str, under: Any = subparsers
            ) -> argparse.ArgumentParser:
        parser: argparse.ArgumentParser = under.add_parser(name, help=told, description=told)
        parser.set_defaults(host_command=command, func=run_beside_a_loop)
        which = parser.add_mutually_exclusive_group()
        which.add_argument("--dir", metavar="FOLDER", help="the folder of the instance")
        which.add_argument("--instance", metavar="NAME",
                           help="an instance in ~/.nora/instances (default: default)")
        return parser

    _add_init(add("init", _init, "set Nora up on this computer, with every password she needs"))
    up = add("up", _up, "start her and what runs beside her, and wait until she answers")
    up.add_argument("--pull", action="store_true", help="fetch the images again first")
    up.add_argument("--no-migrate", action="store_true",
                    help="leave the database's schema to her own start")
    add("down", lambda args, host: lifecycle.down(_of(args), host),
        "stop her; what she knows stays")
    add("status", lambda args, host: lifecycle.status(_of(args), host),
        "show what runs, and whether she is well")
    logs = add("logs", _logs, "show what her services write")
    logs.add_argument("service", nargs="?", help="one service alone, such as nora")
    logs.add_argument("--follow", "-f", action="store_true", help="go on until Ctrl-C")
    logs.add_argument("--tail", metavar="N", type=_count, help="only the last N lines of each")
    add("doctor", lambda args, host: doctor.doctor(_of(args), host),
        "look for what is wrong: ends with 0 for nothing, 1 for something, 2 if she cannot run")
    upgrade = add("upgrade", _upgrade, "save the database, then take a release up")
    upgrade.add_argument("--tag", help="the release, such as v8.0.119 (default: the one in .env)")

    group = subparsers.add_parser("platform", help="add a chat platform, or take one away")
    under = group.add_subparsers(dest="platform_command", required=True)
    for name, act, told in (
            ("add", platforms.add, "add a chat platform"),
            ("remove", platforms.remove, "take a chat platform away; its session stays")):
        def command(args: argparse.Namespace, host: Host,
                    act: Callable[[Instance, Host, str], int] = act) -> int:
            return act(_of(args), host, args.name)
        add(name, command, told, under).add_argument("name", choices=PLATFORMS)


def _add_init(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--platforms", metavar="NAMES", help=f"by commas: {', '.join(PLATFORMS)}")
    parser.add_argument("--portal", action=argparse.BooleanOptionalAction, default=None,
                        help="the web app, and signing in to it")
    parser.add_argument("--capabilities", metavar="NAMES",
                        help=f"by commas: {', '.join(CAPABILITIES)}")
    parser.add_argument("--origin", metavar="URL",
                        help=f"where people open the web app (default: {DEFAULT_ORIGIN})")
    parser.add_argument("--timezone", metavar="ZONE", help="such as Europe/Paris "
                        "(default: this computer's)")
    parser.add_argument("--tag", help="the release, such as v8.0.119 (default: latest)")
    parser.add_argument("--registry", metavar="PREFIX", help="the beginning of the images' names")
    parser.add_argument("--non-interactive", action="store_true",
                        help="ask nothing; what no flag says is as it was, or its default")
    parser.add_argument("--force", action="store_true",
                        help="go over an instance again: what no flag says stays as it is")


def _count(text: str) -> str:
    if not text.isdecimal():
        raise argparse.ArgumentTypeError("a number of lines")
    return text


def _of(args: argparse.Namespace) -> Instance:
    return Instance.of(args.dir, args.instance)


def _init(args: argparse.Namespace, host: Host) -> int:
    wishes = init.Wishes(
        platforms=args.platforms, portal=args.portal, capabilities=args.capabilities,
        origin=args.origin, timezone=args.timezone, tag=args.tag, registry=args.registry)
    if not args.non_interactive and not sys.stdin.isatty():
        raise HostError("nobody is there to answer: add --non-interactive")
    return init.init(_of(args), host, wishes, ask=None if args.non_interactive else input,
                     force=args.force)


def _up(args: argparse.Namespace, host: Host) -> int:
    return lifecycle.up(_of(args), host, pull=args.pull, migrate=not args.no_migrate)


def _logs(args: argparse.Namespace, host: Host) -> int:
    return lifecycle.logs(_of(args), host, service=args.service, follow=args.follow,
                          tail=args.tail)


def _upgrade(args: argparse.Namespace, host: Host) -> int:
    return lifecycle.upgrade(_of(args), host, tag=args.tag)


def run(args: argparse.Namespace, host: Host | None = None) -> int:
    """Carry out a parsed command. What stops it is told in words, never as a traceback."""
    try:
        return int(args.host_command(args, host or Host()))
    except HostError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return FAILED
    except OSError as exc:
        print(f"error: {exc.filename or 'a file'}: {exc.strerror}", file=sys.stderr)
        return FAILED
    except (KeyboardInterrupt, EOFError):
        print("\nstopped", file=sys.stderr)
        return INTERRUPTED


async def run_beside_a_loop(args: argparse.Namespace) -> int:
    """`run` for the `nora` command, which awaits what it calls. It holds the loop, where nothing
    else runs, so that Ctrl-C reaches the command and it can put back what it began."""
    if _names_a_config(args):
        print("error: --config is for the commands that read one file. This one goes by a folder: "
              "leave --config out, and say --dir FOLDER or --instance NAME", file=sys.stderr)
        return WRONG_USE
    signal.signal(signal.SIGINT, signal.default_int_handler)
    return run(args)


def _names_a_config(args: argparse.Namespace) -> bool:
    """Whether --config was given. Its default is told from the same word given by looking."""
    given = sys.argv[1:sys.argv.index(args.command)] if args.command in sys.argv else []
    return getattr(args, "config", "config.toml") != "config.toml" or any(
        word.partition("=")[0] == "--config" for word in given)


def main(argv: Sequence[str] | None = None, host: Host | None = None) -> int:
    parser = argparse.ArgumentParser(prog="nora", description="Run Nora on this computer.")
    add_host_subcommands(parser.add_subparsers(dest="command", required=True))
    return run(parser.parse_args(argv), host)
