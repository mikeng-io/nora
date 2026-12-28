"""Plan or apply a local installation delegation of all management permits."""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, NoReturn

from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

from nora.app.sign_in_flags import add_address_flags, add_region_flag, sign_in_settings
from nora.config_identity import IdentityBackendConfig, ManagedOryConfig
from nora.domain.access_contract import (
    INSTANCE_ACTIONS,
    MANAGEMENT_ACTIONS,
    Action,
    Identity,
    Question,
)
from nora.domain.managed import (
    OperationJournalState,
    Outcome,
    OutcomeStatus,
    Verdict,
    complete,
    denied,
    unavailable,
)
from nora.domain.management import (
    Actor,
    ActorKind,
    Delegation,
    Operation,
    Scope,
    ScopeKind,
    Target,
    TargetKind,
)
from nora.domain.resource_registry import INSTANCE
from nora.infra.ory import OrySignInError
from nora.people.app.managed_ops import _effect_digest, _op_snapshot

if TYPE_CHECKING:
    from nora.people.app.managed import ManagedServices

_REASONS = frozenset({
    "delegate-management", "resume-delegation", "recorded-delegation",
    "complete", "replayed", "invalid-arguments", "unknown-person",
    "unknown-scope", "operation-conflict", "journal-conflict",
    "invalid-journal-effect", "identity-publication-pending",
    "store-failure", "read-back-mismatch", "readback-mismatch", "remote-unavailable",
    "target-failure", "interrupted", "invalid-statement", "rooms-unknown",
})


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        self.exit(2, "refused: invalid-arguments\n")


def _parser() -> argparse.ArgumentParser:
    parser = _Parser(
        prog="managed_operator_bootstrap", add_help=False, allow_abbrev=False,
    )
    parser.add_argument("command", choices=("plan", "apply"))
    parser.add_argument("--scope-kind", choices=("instance", "unit"), required=True)
    # The unit. There is one instance, so it needs none.
    parser.add_argument("--scope-id", default="")
    parser.add_argument("--delegatee", required=True)
    parser.add_argument("--policy", type=Path, required=True)
    parser.add_argument("--database-url", default=os.environ.get("DATABASE_URL", ""))
    add_address_flags(
        parser, "kratos_admin_url", "keto_read_url", "keto_write_url", required=True)
    parser.add_argument("--kratos-admin-key-env", default="")
    parser.add_argument("--keto-key-env", default="")
    add_region_flag(parser)
    parser.add_argument("--timeout-seconds", type=float, default=5.0)
    return parser


def _delegation(scope: Scope, delegatee: str) -> Operation:
    # The file this reads holds the rooms, so nobody can manage them yet.
    actions = MANAGEMENT_ACTIONS - {Action.MANAGE_ROOMS}
    if scope.kind is not ScopeKind.INSTANCE:
        actions -= INSTANCE_ACTIONS
    operation = Operation(
        operation_id="bootstrap",
        kind="delegate",
        # The actor represents the local installation invocation, independent
        # of the person receiving management authority.
        actor=Actor(ActorKind.INSTALLATION, person_id="installation:local"),
        target=Target(TargetKind.SCOPE, scope=scope),
        payload=Delegation(subject=Identity(delegatee), actions=actions),
        observed_revisions={"authority": "unversioned"},
    )
    return replace(operation, operation_id="bootstrap:" + _effect_digest(_op_snapshot(operation)))


@asynccontextmanager
async def _target_services(
    args: argparse.Namespace, managed: ManagedOryConfig,
) -> AsyncIterator[ManagedServices]:
    import aiohttp

    from nora.infra.sql.engine import create_sql_engine
    from nora.people.wire import managed_services, ory_session
    from nora.policy import load_policy

    policy = load_policy(args.policy)
    engine = create_sql_engine(args.database_url)
    try:
        async with aiohttp.ClientSession() as session:
            services = managed_services(
                managed=managed, session=await ory_session(managed, session), policy=policy,
                engine=engine, credentials=os.environ,
            )
            try:
                yield services
            finally:
                await services.aclose()
    finally:
        await engine.dispose()


async def _delegate(
    services: ManagedServices, *, command: str, scope: Scope, delegatee: str, op: Operation,
) -> Outcome:
    record = await services.bindings.operation(op.operation_id)
    if record is not None:
        if record.kind != op.kind or record.snapshot != _op_snapshot(op):
            return denied("operation-conflict")
        if command == "apply" and record.state is OperationJournalState.COMPLETE:
            return Outcome(OutcomeStatus(record.outcome or "complete"), record.detail or "replayed")

    person = await services.bindings.person(delegatee)
    if person is None or person.person_id != delegatee:
        return denied("unknown-person")
    address = await services.topology.address_of(scope)
    if address is None:
        return denied("unknown-scope")
    if command == "plan":
        if await services.bindings.identity_held(delegatee):
            return unavailable("identity-publication-pending")
        registry = await services.topology.registry()
        probe = (
            await services.grants.ask(
                (
                    Question(
                        sender=Identity(delegatee),
                        suspended=False,
                        action=Action.DELEGATE,
                        resource=address,
                    ),
                ),
                registry,
            )
        )[0]
        if probe.verdict is Verdict.UNAVAILABLE:
            return unavailable("remote-unavailable")
        if record is None:
            return complete("delegate-management")
        if record.state is OperationJournalState.COMPLETE:
            return complete("recorded-delegation")
        return complete("resume-delegation")
    if record is not None:
        return await services.authority.apply_replay(record)
    return await services.authority.apply(op)


def _report(outcome: Outcome, *, command: str) -> int:
    detail = outcome.detail or ("complete" if outcome.status is OutcomeStatus.COMPLETE else "")
    if detail.startswith(("transport:", "status:", "redirect:", "gateway:")):
        detail = "remote-unavailable"
    if detail not in _REASONS:
        detail = "detail-withheld"
    if outcome.status is OutcomeStatus.COMPLETE:
        status = "plan" if command == "plan" else "complete"
        print(f"{status}: {detail}")
        return 0
    if outcome.status is OutcomeStatus.DENIED:
        print(f"refused: {detail}")
        return 2
    print(f"{outcome.status.value}: {detail}")
    return 3


async def run(argv: list[str] | None = None) -> int:
    try:
        args = _parser().parse_args(argv)
    except SystemExit as exited:
        return exited.code if isinstance(exited.code, int) else 2
    try:
        kind = ScopeKind(args.scope_kind)
        named = args.scope_id or (INSTANCE.key if kind is ScopeKind.INSTANCE else "")
        if not named:
            return _report(denied("invalid-arguments"), command=args.command)
        scope = Scope(kind, named)
        op = _delegation(scope, args.delegatee)
        if make_url(args.database_url).drivername != "postgresql+asyncpg":
            return _report(denied("invalid-arguments"), command=args.command)
        managed = IdentityBackendConfig(backend="managed", managed=sign_in_settings(args)).managed
    except (ValueError, ArgumentError):
        return _report(denied("invalid-arguments"), command=args.command)
    try:
        async with _target_services(args, managed) as services:
            outcome = await _delegate(
                services, command=args.command, scope=scope, delegatee=args.delegatee, op=op,
            )
        return _report(outcome, command=args.command)
    except OrySignInError as exc:  # it names the setting and holds nothing of a sign-in
        print(f"unavailable: {exc}")
        return 3
    except Exception:  # noqa: BLE001 — backend and cleanup failures stay private
        return _report(unavailable("target-failure"), command=args.command)


def main() -> None:
    # The service's exception logs can include endpoints, SQL parameters and
    # tracebacks. Only this operator process limits its output to status codes.
    logging.disable(logging.CRITICAL)
    try:
        exit_code = asyncio.run(run())
    except KeyboardInterrupt:
        print("unavailable: interrupted")
        exit_code = 3
    sys.exit(exit_code)


if __name__ == "__main__":
    main()
