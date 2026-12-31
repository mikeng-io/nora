"""`nora get` and `nora do`: the command line's skin over the client engine. It chooses the door,
says which one it calls, prints the answer and exits by its outcome."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, TextIO

from .contract import Contract, Schema
from .engine import DEFAULT_WAIT_SECONDS, Answer, CallError, Engine, new_operation_id
from .exits import EXIT_NOT_SIGNED_IN, EXIT_OK, exit_code
from .login import kept_sign_ins, signed_in_token
from .output import format_fields, format_table, printable
from .transport import DEFAULT_TIMEOUT_SECONDS

_EXIT_CODES = (
    "exit codes: 0 complete or found; 1 nothing found; 2 wrong use; 3 unavailable, or not known to "
    "be complete (uncertain, pending, incomplete); 4 not signed in; 5 refused (denied, rejected, "
    "unsupported, fresh proof required)")
_NO_CREDENTIAL = (
    "NORA_OPERATOR_TOKEN is unset and this device keeps no sign-in to use; at the host set it in "
    "the environment or secret.toml and restart Nora to open the private door, elsewhere run "
    "'nora login https://<server>'")


@dataclass(frozen=True)
class Door:
    """The address a command calls and the credential it calls with."""

    base_url: str
    token: str
    signed_in: bool

    @property
    def notice(self) -> str:
        """Which door is called and as whom, for the person who runs the command."""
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
    address = url or private_url
    if (door := _sign_in_at(address)) is not None:
        return door
    if address.lower().startswith("https://"):  # the private door has no TLS: this is not hers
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


def _tell(err: TextIO, outcome: str, why: str) -> int:
    err.write(f"{outcome.replace('_', ' ')}: {printable(why)}\n")
    return exit_code(outcome)


def _opened(door: Door, err: TextIO, timeout_seconds: float) -> Engine:
    if not door.token:
        raise CallError("not_signed_in", _NO_CREDENTIAL)
    engine = Engine(base_url=door.base_url, token=door.token, timeout_seconds=timeout_seconds,
                    caller="person" if door.signed_in else "operator")
    err.write(door.notice)
    return engine


def _failed(door: Door, exc: CallError, *, as_json: bool, out: TextIO, err: TextIO) -> int:
    """Tell a call that ended without an answer of the contract, and what to do about it."""
    if as_json and exc.body is not None:
        out.write(json.dumps(exc.body, indent=2) + "\n")
    why = door.refused if exc.outcome == "not_signed_in" and door.token else exc.why
    if exc.outcome == "fresh_proof_required":
        why += "; do it in Nora's web app, where you can show it"
        if isinstance(exc.body, dict) and exc.body.get("reason") == "set_up_at_host":
            why += ", once whoever runs Nora has set up a passkey or second factor with you"
    return _tell(err, exc.outcome, why)


def _pairs(given: Sequence[str]) -> list[tuple[str, str]]:
    pairs = [text.partition("=") for text in given]
    if wrong := next((name for name, equals, _ in pairs if not (name and equals)), None):
        raise CallError("wrong_use", f"{wrong!r} is not of the form name=value")
    if any(not name for name, _, _ in pairs):
        raise CallError("wrong_use", "a value needs a name: name=value")
    return [(name, value) for name, _, value in pairs]


def _typed(contract: Contract, schema: Schema, name: str, text: str) -> Any:
    try:
        return contract.typed(schema, text)
    except ValueError as exc:
        raise CallError("wrong_use", f"{name} {exc}") from None


def _filters(engine: Engine, collection: str, given: Sequence[str]) -> dict[str, Any]:
    """The filters as the contract types them; one given several times is a list."""
    found = engine.collection(collection)
    known, filters = {**found.query_fields, **found.parameters}, dict[str, Any]()
    for name, text in _pairs(given):
        if name not in known:
            raise CallError("wrong_use", f"{collection!r} has no filter {name!r}; "
                                         f"it takes {', '.join(sorted(known)) or 'none'}")
        if engine.contract().is_list(known[name]):
            filters.setdefault(name, []).append(text)
        elif name in filters:
            raise CallError("wrong_use", f"filter {name} is given twice")
        else:
            filters[name] = _typed(engine.contract(), known[name], name, text)
    return filters


def run_get(
    *, base_url: str, token: str, collection: str, item_id: str | None = None,
    filters: Sequence[str] = (), as_json: bool = False,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    stdout: TextIO | None = None, stderr: TextIO | None = None, signed_in: bool = False,
) -> int:
    """Read `collection`, or one item of it, and print the answer. `signed_in` says the token is
    this device's sign-in rather than the operator credential."""
    out = sys.stdout if stdout is None else stdout
    err = sys.stderr if stderr is None else stderr
    door = Door(base_url, token, signed_in)
    try:
        engine = _opened(door, err, timeout_seconds)
        answer = engine.read(collection, item_id, _filters(engine, collection, filters))
    except CallError as exc:
        return _failed(door, exc, as_json=as_json, out=out, err=err)
    if as_json:
        out.write(json.dumps(answer.body, indent=2) + "\n")
    elif answer.outcome == "ok":
        out.write(format_table(answer.payload))
        _tell_of_the_rest(answer.payload, err)
    if answer.outcome == "ok":
        return EXIT_OK
    if answer.outcome == "nothing_found":
        return _tell(err, answer.outcome, repr(collection if item_id is None else item_id))
    return _tell(err, answer.outcome, "Nora could not complete the read"
                 f"{_failed_sources(answer)}; check Nora's logs and retry")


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
        value = json.loads(text)
    except ValueError:  # its own message could quote a credential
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
    request = {} if data is None else _object(
        stdin.read() if from_stdin else data, "standard input" if from_stdin else "--data")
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


def _secret(name: str, stdin: TextIO) -> str:
    """One secret from standard input, without its line's end."""
    if stdin.isatty():
        raise CallError("wrong_use", f"a terminal would show {name}; pipe it into this command")
    secret = stdin.read().removesuffix("\n").removesuffix("\r")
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
        said_id = request.pop("id", None)
        if request.pop("kind", None) not in (None, engine.operation(operation).kind):
            raise CallError("wrong_use", f"the fields name another kind than {operation!r}")
        identity = operation_id or (said_id if isinstance(said_id, str) else new_operation_id())
        err.write(f"operation {printable(identity)}\n")  # said first, so a stop never loses it
        answer = engine.operate(operation, request, operation_id=identity,
                                wait_seconds=wait_seconds)
    except CallError as exc:
        return _failed(door, exc, as_json=as_json, out=out, err=err)
    if as_json and answer.body is not None:
        out.write(json.dumps(answer.body, indent=2) + "\n")
    elif answer.body is not None:
        out.write(f"{printable(answer.outcome)}: {operation}\n{format_fields(answer.payload)}")
    if answer.outcome in ("pending", "uncertain"):
        why = f" ({answer.why})" if answer.why else ""
        return _tell(err, answer.outcome, f"{operation} is not known to have ended{why}; the same "
                     f"command with --id {identity} asks again and does nothing twice")
    if answer.outcome == "unavailable":
        return _tell(err, answer.outcome, f"nothing was attempted{_failed_sources(answer)}")
    return exit_code(answer.outcome)


def _with_door(
    args: argparse.Namespace, run: Callable[..., int], *, private_url: str,
    operator_token: Callable[[], str], **asked: Any,
) -> int:
    try:
        door = choose_door(url=args.url, instance=args.instance, private_url=private_url,
                           operator_token=operator_token)
    except CallError as exc:
        return _tell(sys.stderr, exc.outcome, exc.why)
    return run(base_url=door.base_url, token=door.token, signed_in=door.signed_in,
               as_json=args.as_json, **asked)


def get_command(
    args: argparse.Namespace, *, private_url: str, operator_token: Callable[[], str],
) -> int:
    """`nora get`, from its parsed arguments."""
    return _with_door(args, run_get, private_url=private_url, operator_token=operator_token,
                      collection=args.collection, item_id=args.item_id, filters=args.filters)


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
        "get", parents=[parent], epilog=_EXIT_CODES,
        help="read a collection or item through Nora's API")
    get_cmd.add_argument("collection", help="stable collection name from /v1/contract")
    get_cmd.add_argument("item_id", nargs="?", default=None, help="optional item id")
    get_cmd.add_argument(
        "--filter", action="append", default=[], dest="filters", metavar="NAME=VALUE",
        help="a filter of the collection, `cursor` and `limit` among them; may be repeated")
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
                           help="the sign-in to use, by the name `nora login` kept it under")
        where.add_argument("--url", default=None, help="Nora API base address "
                           f"(default {private_url}, the private door, else the default sign-in)")
        command.set_defaults(func=run)
