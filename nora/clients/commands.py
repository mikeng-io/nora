"""`nora get` and `nora do`: the command line's skin over the client engine. It chooses the door,
says which one it calls, prints the answer and exits by its outcome."""

from __future__ import annotations

import argparse
import ipaddress
import json
import re
import sys
import urllib.parse
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, TextIO

from .contract import MCP_CALLER, Contract, Schema
from .engine import (
    DEFAULT_WAIT_SECONDS,
    INVALID_ADDRESS,
    Answer,
    CallError,
    Engine,
    TokenSource,
    new_operation_id,
)
from .exits import EXIT_NOT_SIGNED_IN, operation_exit, read_exit
from .login import kept_sign_ins, signed_in_token
from .mcp_login import TOKEN_ENV, chosen_grant
from .mcp_tools import granted_contract
from .output import format_fields, format_table, printable
from .strict_json import parse_json
from .transport import DEFAULT_TIMEOUT_SECONDS, validated_origin

_EXIT_CODES = (
    "exit codes: 0 complete or found; 1 nothing found; 2 wrong use; 3 unavailable, or not known to "
    "be complete (uncertain, pending, incomplete); 4 not signed in; 5 refused (denied, rejected, "
    "unsupported, fresh proof required)")
_NO_CREDENTIAL = (
    "NORA_OPERATOR_TOKEN is unset and this device keeps no sign-in to use; at the host set it in "
    "the environment or secret.toml and restart Nora to open the private door, elsewhere run "
    "'nora login https://<server>'")


#: Where a private door may be: this device, or a network that no address on the internet is in.
_OWN_NETWORKS = tuple(map(ipaddress.ip_network, (
    "127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "::1/128", "fc00::/7")))
#: A host's name inside one network, such as a container's; it never starts with a digit, since
#: a bare number is an address too.
_LOCAL_NAME = re.compile(r"[a-z][a-z0-9_-]*")


@dataclass(frozen=True)
class Door:
    """The address a command calls and the credential it calls with."""

    base_url: str
    token: str | TokenSource
    signed_in: bool
    #: Where the MCP grant it calls with is from; None for any other credential.
    grant: str | None = None

    @property
    def notice(self) -> str:
        """Which door is called and as whom, for the person who runs the command."""
        if self.grant is not None:
            return f"calling Nora at {self.base_url} with {self.grant}\n"
        if self.signed_in:
            return f"calling the public door at {self.base_url} with this device's sign-in\n"
        return f"calling the private door at {self.base_url} with the operator credential\n"

    @property
    def refused(self) -> str:
        """What to do when the door does not know the credential."""
        if self.signed_in:
            return f"the sign-in at {self.base_url} was refused; run 'nora login {self.base_url}'"
        return ("the operator credential was refused; check NORA_OPERATOR_TOKEN matches Nora's "
                "running process")


def choose_door(
    *, url: str | None, instance: str | None, private_url: str,
    operator_token: Callable[[], str],
) -> Door:
    """The named instance's sign-in; else what this device holds for `url`; else the operator
    credential on the private door, and where there is none the default sign-in."""
    if instance is not None:
        kept = kept_sign_ins()
        if instance not in kept:
            raise CallError("wrong_use", f"no sign-in is kept as {instance!r}; "
                                         f"kept: {', '.join(sorted(kept)) or 'none'}")
        return _signed_in(kept[instance])
    address = private_url if url is None else url
    if validated_origin(address) is None:
        raise CallError("wrong_use", INVALID_ADDRESS)
    if (door := _sign_in_at(address)) is not None:
        return door
    if address != private_url and not _may_be_private(address):
        raise CallError("not_signed_in", f"no sign-in at {address}, and the operator credential is "
                                         f"for the private door alone; run 'nora login {address}'")
    if token := operator_token():
        return Door(address, token, signed_in=False)
    if url is None and (kept := kept_sign_ins()):
        if len(kept) > 1 and "default" not in kept:
            raise CallError("wrong_use", "several sign-ins are kept and none as 'default'; choose "
                                         f"one with --instance: {', '.join(sorted(kept))}")
        return _signed_in(kept.get("default") or next(iter(kept.values())))
    raise CallError("not_signed_in", _NO_CREDENTIAL)


def _may_be_private(address: str) -> bool:
    """Whether a private door can be there: it has no TLS and is never on the internet."""
    parsed = urllib.parse.urlsplit(address)
    host = parsed.hostname or ""
    if parsed.scheme != "http":
        return False
    try:
        found = ipaddress.ip_address(host)
    except ValueError:
        return _LOCAL_NAME.fullmatch(host) is not None
    return any(found in network for network in _OWN_NETWORKS)


def _sign_in_at(server: str) -> Door | None:
    token, why, code = signed_in_token(server)
    if why is not None:
        raise CallError("not_signed_in" if code == EXIT_NOT_SIGNED_IN else "unavailable", why)
    return None if token is None else Door(server, token, signed_in=True)


def _signed_in(server: str) -> Door:
    door = _sign_in_at(server)
    if door is None:
        raise CallError("not_signed_in", f"no sign-in at {server}; run 'nora login {server}'")
    return door


def _tell(err: TextIO, outcome: str, why: str) -> None:
    err.write(f"{printable(outcome.replace('_', ' '))}: {printable(why)}\n")


def _opened(door: Door, err: TextIO, timeout_seconds: float) -> Engine:
    if not door.token:
        raise CallError("not_signed_in", _NO_CREDENTIAL)
    caller = "person" if door.signed_in else "operator"
    engine = Engine(base_url=door.base_url, token=door.token, timeout_seconds=timeout_seconds,
                    caller=caller if door.grant is None else MCP_CALLER)
    err.write(door.notice)
    if door.grant is not None:
        granted_contract(engine)  # or what a person alone may read would reach an outside model
    return engine


def _failed(door: Door, exc: CallError, *, as_json: bool, out: TextIO, err: TextIO) -> None:
    """Tell a call that ended without an answer of the contract, and what to do about it."""
    if as_json and exc.body is not None:
        out.write(json.dumps(exc.body, indent=2) + "\n")
    refused = exc.outcome == "not_signed_in" and door.token and door.grant is None
    why = door.refused if refused else exc.why
    if exc.outcome == "fresh_proof_required":
        why += "; do it in Nora's web app, where you can show it"
        if isinstance(exc.body, dict) and exc.body.get("reason") == "set_up_at_host":
            why += ", once whoever runs Nora has set up a passkey or second factor with you"
    _tell(err, exc.outcome, why)


def _pairs(given: Sequence[str]) -> list[tuple[str, str]]:
    pairs = [text.partition("=") for text in given]
    for number, (name, equals, _) in enumerate(pairs, 1):
        if not (name and equals):  # not repeated, since it may be a credential without its name
            raise CallError("wrong_use", f"value {number} is not of the form name=value")
    return [(name, value) for name, _, value in pairs]


def _typed(contract: Contract, schema: Schema, name: str, text: str) -> Any:
    try:
        return contract.typed(schema, text)
    except ValueError as exc:
        raise CallError("wrong_use", f"{name} {exc}") from None


def _filters(engine: Engine, collection: str, given: Sequence[str]) -> dict[str, Any]:
    """The filters as the contract types them; one given several times is a list."""
    found = engine.collection(collection)
    pairs, filters = _pairs(given), dict[str, Any]()
    # Each by the route that will take them all: a list and a query may type one name differently.
    listed = {name for name, _ in pairs} <= found.parameters.keys()
    known = {**found.query_fields, **found.parameters} if listed else {
        **found.parameters, **found.query_fields}
    for name, text in pairs:
        if name not in known:
            raise CallError("wrong_use", f"{collection!r} has no filter {name!r}; "
                                         f"it takes {', '.join(sorted(known)) or 'none'}")
        if engine.contract().is_list(known[name]):
            # A list read takes several in one value, parted by commas, and so does a query here.
            asked = text.split(",") if name in found.parameters else [text]
            filters.setdefault(name, []).extend(part for part in asked if part)
        elif name in filters:
            raise CallError("wrong_use", f"filter {name} is given twice")
        else:
            filters[name] = _typed(engine.contract(), known[name], name, text)
    return filters


def run_get(
    *, base_url: str, token: str | TokenSource, collection: str, item_id: str | None = None,
    filters: Sequence[str] = (), as_json: bool = False,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    stdout: TextIO | None = None, stderr: TextIO | None = None, signed_in: bool = False,
    grant: str | None = None,
) -> int:
    """Read `collection`, or one item of it, and print the answer. `signed_in` says the token is
    this device's sign-in rather than the operator credential. `grant` says where an MCP grant is
    from: the token is then read with only once Nora has shown that it is one."""
    out = sys.stdout if stdout is None else stdout
    err = sys.stderr if stderr is None else stderr
    door = Door(base_url, token, signed_in, grant)
    try:
        engine = _opened(door, err, timeout_seconds)
        answer = engine.read(collection, item_id, _filters(engine, collection, filters))
    except CallError as exc:
        _failed(door, exc, as_json=as_json, out=out, err=err)
        return read_exit(exc.outcome)
    if as_json:
        out.write(json.dumps(answer.body, indent=2) + "\n")
    elif answer.outcome == "ok":
        out.write(format_table(answer.payload))
        _tell_of_the_rest(answer.payload, err)
    if answer.outcome == "nothing_found":
        _tell(err, answer.outcome, repr(collection if item_id is None else item_id))
    elif answer.outcome != "ok":
        _tell(err, answer.outcome, "Nora could not complete the read"
              f"{_failed_sources(answer)}; check Nora's logs and retry")
    return read_exit(answer.outcome)


def _tell_of_the_rest(page: Any, err: TextIO) -> None:
    """Say when a page is not all there is."""
    if not isinstance(page, dict):
        return
    if page.get("next_cursor"):
        err.write(f"more follows: --filter cursor={printable(str(page['next_cursor']))}\n")
    if page.get("complete") is False:
        err.write("this page is partial: something is missing that no cursor brings\n")


def _failed_sources(answer: Answer) -> str:
    source = (answer.body or {}).get("from")
    failed = source.get("failed") if isinstance(source, dict) else None
    return f" ({', '.join(map(str, failed))})" if isinstance(failed, list) and failed else ""


def _put(request: dict[str, Any], path: Sequence[str], value: Any) -> None:
    """Set the field at `path`, making the objects it lies in; a field is given once."""
    for name in path[:-1]:
        below = request.setdefault(name, {})
        if not isinstance(below, dict):
            raise CallError("wrong_use", f"{'.'.join(path)} lies in a field that is no object")
        request = below
    if path[-1] in request:
        raise CallError("wrong_use", f"field {'.'.join(path)} is given twice")
    request[path[-1]] = value


def _object(text: str, source: str) -> dict[str, Any]:
    try:
        value = parse_json(text)
    except ValueError:
        value = None
    if not isinstance(value, dict):
        raise CallError("wrong_use", f"{source} is not a JSON object")
    return value


def _fields(
    engine: Engine, operation: str, *, data: str | None, given: Sequence[str],
    secret_field: str | None, stdin: TextIO,
) -> dict[str, Any]:
    """The operation's fields; a credential comes from standard input alone, which no one lists."""
    contract, schema = engine.contract(), engine.operation(operation).request
    from_stdin = data == "-"
    if from_stdin and secret_field is not None:
        raise CallError("wrong_use", "standard input holds either the fields or one secret")
    request: dict[str, Any] = {}
    if from_stdin:
        request = _object(_piped(stdin, "the fields"), "standard input")
    elif data is not None:
        request = _object(data, "--data")
    if not from_stdin and contract.holds_secret(schema, request):
        raise CallError("wrong_use", "--data holds a credential; give it on standard input")
    for name, text in _pairs(given):
        path = name.split(".")
        field = contract.field(schema, path)
        if field is None:
            raise CallError("wrong_use", f"{operation!r} has no field {name!r}")
        value = _typed(contract, field, name, text)
        if contract.holds_secret(field, value):
            raise CallError("wrong_use", f"{name} is a credential; give it with "
                                         f"--secret-stdin {name}")
        _put(request, path, value)
    if secret_field is not None:
        path = secret_field.split(".")
        if contract.field(schema, path) is None:
            raise CallError("wrong_use", f"{operation!r} has no field {secret_field!r}")
        _put(request, path, _secret(secret_field, stdin))
    return request


def _piped(stdin: TextIO, what: str) -> str:
    """The text piped into the command; a terminal would show what is typed, so it is refused."""
    if stdin.isatty():
        raise CallError("wrong_use", f"a terminal would show {what}; pipe it into this command")
    try:
        text = stdin.read()
        text.encode()  # bytes that are no text may be read as half characters
    except UnicodeError:
        raise CallError("wrong_use", "standard input is not UTF-8 text") from None
    return text


def _identity(given: str | None, said: Any) -> str:
    """The operation's id from `--id` or the fields, which agree if both give one, else a new."""
    if said is not None and (not isinstance(said, str) or given not in (None, said)):
        raise CallError("wrong_use", "the fields' id is no text, or is another than --id")
    identity = given if given is not None else said
    if identity is not None and not identity.strip():
        raise CallError("wrong_use", "an operation's id must not be blank")
    return new_operation_id() if identity is None else identity


def _secret(name: str, stdin: TextIO) -> str:
    """One secret from standard input, without its line's end."""
    secret = _piped(stdin, name).removesuffix("\n").removesuffix("\r")
    if not secret:
        raise CallError("wrong_use", f"standard input holds no {name}")
    return secret


def run_do(
    *, base_url: str, token: str, operation: str, data: str | None = None,
    fields: Sequence[str] = (), secret_field: str | None = None,
    operation_id: str | None = None, wait_seconds: float = DEFAULT_WAIT_SECONDS,
    as_json: bool = False, timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    stdin: TextIO | None = None, stdout: TextIO | None = None, stderr: TextIO | None = None,
    signed_in: bool = False,
) -> int:
    """Submit one operation, wait for its end and print it. A lost answer is told as `uncertain`
    with the operation's id, by which the same command asks again and does nothing twice."""
    out = sys.stdout if stdout is None else stdout
    err = sys.stderr if stderr is None else stderr
    door = Door(base_url, token, signed_in)
    try:
        engine = _opened(door, err, timeout_seconds)
        request = _fields(engine, operation, data=data, given=fields, secret_field=secret_field,
                          stdin=sys.stdin if stdin is None else stdin)
        identity = _identity(operation_id, request.pop("id", None))
        if request.pop("kind", None) not in (None, engine.operation(operation).kind):
            raise CallError("wrong_use", f"the fields name another kind than {operation!r}")
        err.write(f"operation {printable(identity)}\n")  # said first, so a stop never loses it
        answer = engine.operate(operation, request, operation_id=identity,
                                wait_seconds=wait_seconds)
    except CallError as exc:
        _failed(door, exc, as_json=as_json, out=out, err=err)
        return operation_exit(exc.outcome)
    if as_json and answer.body is not None:
        out.write(json.dumps(answer.body, indent=2) + "\n")
    elif answer.body is not None:
        out.write(f"{printable(answer.outcome)}: {operation}\n{format_fields(answer.payload)}")
    if answer.outcome in ("pending", "uncertain"):
        why = f" ({answer.why})" if answer.why else ""
        _tell(err, answer.outcome, f"{operation} is not known to have ended{why}; the same "
              f"command with --id {identity} asks again and does nothing twice")
    elif answer.outcome == "unavailable":
        _tell(err, answer.outcome, f"nothing was attempted{_failed_sources(answer)}")
    return operation_exit(answer.outcome)


def _with_door(
    args: argparse.Namespace, run: Callable[..., int], *, private_url: str,
    operator_token: Callable[[], str], **asked: Any,
) -> int:
    try:
        door = choose_door(url=args.url, instance=args.instance, private_url=private_url,
                           operator_token=operator_token)
    except CallError as exc:
        _tell(sys.stderr, exc.outcome, exc.why)
        return operation_exit(exc.outcome)
    return run(base_url=door.base_url, token=door.token, signed_in=door.signed_in,
               as_json=args.as_json, **asked)


def get_command(
    args: argparse.Namespace, *, private_url: str, operator_token: Callable[[], str],
) -> int:
    """`nora get`, from its parsed arguments. With `--mcp` it knows no other credential than an MCP
    grant, and never looks for one."""
    filters = [*args.filters, *([] if args.unit is None else [f"unit={args.unit}"])]
    asked = {"collection": args.collection, "item_id": args.item_id, "filters": filters}
    if not args.mcp and args.token_env is None:
        return _with_door(args, run_get, private_url=private_url, operator_token=operator_token,
                          **asked)
    try:
        if not args.mcp:
            raise CallError("wrong_use", "--token-env names an MCP grant's token; pass --mcp too")
        found = chosen_grant(url=args.url, instance=args.instance, token_env=args.token_env)
    except CallError as exc:
        _tell(sys.stderr, exc.outcome, exc.why)
        return read_exit(exc.outcome)
    return run_get(base_url=found.url, token=found.token, grant=found.held, as_json=args.as_json,
                   **asked)


def do_command(
    args: argparse.Namespace, *, private_url: str, operator_token: Callable[[], str],
) -> int:
    """`nora do`, from its parsed arguments."""
    return _with_door(args, run_do, private_url=private_url, operator_token=operator_token,
                      operation=args.operation, data=args.data, fields=args.fields,
                      secret_field=args.secret_stdin, operation_id=args.operation_id,
                      wait_seconds=args.wait)


def add_call_subcommands(
    subparsers: argparse._SubParsersAction[argparse.ArgumentParser],
    parent: argparse.ArgumentParser, *, private_url: str,
    get: Callable[[argparse.Namespace], Any], do: Callable[[argparse.Namespace], Any],
) -> None:
    """Register `nora get <collection> [id]` and `nora do <contract>.<kind>`."""
    get_cmd = subparsers.add_parser(
        "get", parents=[parent], epilog=_EXIT_CODES, allow_abbrev=False,  # as `nora mcp`
        help="read a collection or item through Nora's API")
    get_cmd.add_argument("collection", help="stable collection name from /v1/contract")
    get_cmd.add_argument("item_id", nargs="?", default=None, help="optional item id")
    get_cmd.add_argument(
        "--filter", action="append", default=[], dest="filters", metavar="NAME=VALUE",
        help="a filter of the collection, `cursor` and `limit` among them; may be repeated")
    get_cmd.add_argument("--unit", default=None, help="short for --filter unit=UNIT")
    get_cmd.add_argument(
        "--mcp", action="store_true",
        help="read with the MCP grant of `nora mcp login` and nothing else, as a script or hook "
             "must whose output an outside model reads; --url or --instance names the Nora")
    get_cmd.add_argument(
        "--token-env", default=None, metavar="NAME",
        help="with --mcp, the environment variable that holds the grant's token (default "
             f"{TOKEN_ENV}, and without it the kept MCP sign-in)")
    do_cmd = subparsers.add_parser(
        "do", parents=[parent], epilog=_EXIT_CODES,
        help="change something through Nora's API, and wait for the outcome")
    do_cmd.add_argument("operation", metavar="contract.kind",
                        help="operation kind from /v1/contract, for example files.archive")
    do_cmd.add_argument(
        "--field", action="append", default=[], dest="fields", metavar="NAME=VALUE",
        help="one field, a dot going into an object; anything but text is given as JSON")
    do_cmd.add_argument("--data", default=None, metavar="JSON",
                        help="the fields as a JSON object, or - to read it from standard input")
    do_cmd.add_argument(
        "--secret-stdin", default=None, metavar="FIELD",
        help="read this field from standard input; a credential is never taken as an argument")
    do_cmd.add_argument("--id", default=None, dest="operation_id",
                        help="the operation's own id, to ask again about one already sent")
    do_cmd.add_argument("--wait", type=float, default=DEFAULT_WAIT_SECONDS, metavar="SECONDS",
                        help="how long to wait for a pending outcome (default %(default)g)")
    for command, run in ((get_cmd, get), (do_cmd, do)):
        command.add_argument("--json", action="store_true", dest="as_json",
                             help="print the API's own answer as JSON")
        where = command.add_mutually_exclusive_group()
        where.add_argument("--instance", default=None,
                           help="the sign-in to use, by the name its login kept it under")
        where.add_argument("--url", default=None, help="Nora API base address "
                           f"(default {private_url}, the private door, else the default sign-in)")
        command.set_defaults(func=run)
