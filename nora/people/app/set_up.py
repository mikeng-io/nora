"""The first person of a Nora whom nobody looks after (docs/design/system/connections.md «Set-up
from nothing»): they come with the set-up link, make a passkey, and look after her from then on.

Kratos has their identity, passkey and session before Nora's record has anything. Until the one
transaction that registers them, whatever stands there is of somebody Nora does not know, so
every door refuses it; after it, all of it holds.
"""

from __future__ import annotations

import logging
import secrets
import uuid
from collections.abc import Mapping
from dataclasses import replace
from types import MappingProxyType
from typing import Any

from nora.domain.access_contract import (
    Action,
    Effect,
    Identity,
    Statement,
    authored,
)
from nora.domain.authentication import HeldProof, OpenedSession, ProofCeremony
from nora.domain.managed import (
    OperationJournalState,
    OperationRecord,
    Outcome,
    OutcomeStatus,
    complete,
    denied,
    unavailable,
)
from nora.domain.managed_ports import BindingStore, IdentityRegistry, TopologySource
from nora.domain.management import (
    Actor,
    ActorKind,
    Delegation,
    Operation,
    Target,
    TargetKind,
)
from nora.domain.resource_registry import INSTANCE, INSTANCE_SCOPE
from nora.domain.set_up import Ended, FirstPerson, SetUpLinks
from nora.people.app.managed_authority import AuthorityService
from nora.people.app.managed_ops import _op_snapshot
from nora.people.app.proof_records import record_passkey_session
from nora.people.domain.proofs import (
    ALONE,
    ProofAuthority,
    options_for,
    owner_checked_at_creation,
)
from nora.people.domain.sessions import SessionOpener

log = logging.getLogger("nora.people.set_up")

#: The page the link leads to. What follows it stays in the browser.
SET_UP_PAGE = "/set-up"
#: Why `finish` came to nothing, beside a link that is over: the passkey was not taken, and the
#: link still opens; or somebody else used it first.
PASSKEY_REFUSED, ANOTHER_WAS_FIRST = "passkey-refused", "another-was-first"


def new_set_up_secret() -> str:
    """What stands behind the `#` of a link: 256 bits."""
    return secrets.token_urlsafe(32)


def _looks_after(person_id: str, actions: frozenset[Action]) -> OperationRecord:
    """The journaled gift of every management action: recorded, and still to be published."""
    operation = Operation(
        operation_id=f"set-up:{person_id}", kind="delegate",
        actor=Actor(ActorKind.INSTALLATION, person_id="installation:local"),
        target=Target(TargetKind.SCOPE, scope=INSTANCE_SCOPE),
        payload=Delegation(subject=Identity(person_id), actions=actions),
        observed_revisions={"authority": "unversioned"})
    return OperationRecord(
        operation.operation_id, operation.kind, OperationJournalState.INCOMPLETE,
        MappingProxyType({"record": "done", "publish": "pending"}),
        snapshot=_op_snapshot(operation), actor=operation.actor.person_id)


def _over(ended: Ended) -> Outcome:
    return denied(ANOTHER_WAS_FIRST if ended is Ended.ANOTHER_WAS_FIRST else "closed")


class SetUp:
    """The three steps of the link. Every refusal of the link itself is one and the same."""

    def __init__(
        self, *, links: SetUpLinks, bindings: BindingStore, registry: IdentityRegistry,
        proofs: ProofAuthority, opener: SessionOpener, authority: AuthorityService,
        topology: TopologySource, portal_origin: str, name: str,
    ) -> None:
        self._links, self._bindings, self._registry = links, bindings, registry
        self._proofs, self._opener, self._authority = proofs, opener, authority
        self._topology, self._origin = topology, portal_origin
        #: What she is called, for whoever holds the link.
        self.name = name

    async def opens(self, secret: str) -> Outcome:
        """Whether the link still opens something. Asking uses nothing up."""
        return complete() if await self._links.opens(secret) else denied("closed")

    async def begin(self, secret: str, *, name: str) -> tuple[Outcome, ProofCeremony | None]:
        """What a device needs to make the passkey of somebody called `name`. Each beginning is
        an identity of its own, so two people with one link never share one."""
        if not await self._links.opens(secret):
            return denied("closed"), None
        person_id = f"person_{uuid.uuid4().hex[:20]}"
        outcome, kratos_id = await self._registry.ensure_identity(
            external_id=person_id, traits={"display_name": name, "social": True})
        if kratos_id is None:
            return unavailable(outcome.detail), None
        outcome, opened = await self._proofs.open_new(person_id, "passkey")
        options = None if opened is None or opened.options is None else options_for(
            opened.options, origin=self._origin)
        if opened is None or options is None:
            return unavailable(outcome.detail or "not-offered"), None
        if not await self._links.begin(
                secret, opened.id, FirstPerson(person_id, kratos_id, name)):
            return denied("closed"), None
        return complete(), replace(opened, options=options)

    async def finish(
        self, secret: str, *, ceremony: str, created: Mapping[str, Any],
    ) -> tuple[Outcome, OpenedSession | None]:
        """Register whoever made the passkey, let them look after her, use the link up and give
        their session. Stopped before the link is used up, the same again goes on, unless Kratos
        had spent the passkey's challenge and not kept it: then a new passkey is asked for."""
        first = await self._links.begun(secret, ceremony)
        if isinstance(first, Ended):  # before Kratos is asked for anything
            return _over(first), None
        if not owner_checked_at_creation(created["response"]["attestationObject"]):
            return denied(PASSKEY_REFUSED), None
        outcome, passkey = await self._held(first.person_id, ceremony, created)
        if passkey is None:
            return outcome, None
        outcome, opened = await self._opener.open_session(external_id=first.person_id)
        if opened is None:
            return unavailable(outcome.detail), None
        kept, given = False, self._topology.management_actions
        try:
            ended = await self._links.look_after(
                secret, ceremony, operation=_looks_after(first.person_id, given), statements=[
                    Statement(
                        Identity(first.person_id), action, INSTANCE, Effect.ALLOW, authored())
                    for action in sorted(given, key=lambda one: one.value)])
            if ended is not Ended.YOURS:
                return _over(ended), None
            log.info("somebody looks after this Nora now, by the set-up link")
            await record_passkey_session(self._bindings, opened.session.session_id, passkey)
            await self._publish(first.person_id, given)
            kept = True
            return complete(), opened
        finally:
            if not kept:  # a cancelled request included
                await self._end(opened)

    async def _held(
        self, person_id: str, ceremony: str, created: Mapping[str, Any],
    ) -> tuple[Outcome, HeldProof | None]:
        """Have Kratos hold the passkey, unless an earlier try did. It goes with no account."""
        _, held = await self._proofs.passkey_of(person_id, created["rawId"])
        if held is None:
            added = await self._proofs.add(person_id, ceremony, created)
            if added.status is OutcomeStatus.DENIED:
                return denied(PASSKEY_REFUSED), None
            _, held = await self._proofs.passkey_of(person_id, created["rawId"])
        if held is None:
            return unavailable("passkey-unread"), None
        noted = await self._proofs.describe(person_id, held.id, account=ALONE)
        if noted.status is not OutcomeStatus.COMPLETE:
            return unavailable(noted.detail), None
        return complete(), replace(held, account=ALONE)

    async def _publish(self, person_id: str, given: frozenset[Action]) -> None:
        """Bring the actions in force. If that fails the running Nora does it: they are given."""
        published = await self._authority.apply_replay(_looks_after(person_id, given))
        if published.status is not OutcomeStatus.COMPLETE:
            log.warning("what the first person may do waits to be published: %s", published.detail)

    async def _end(self, opened: OpenedSession) -> None:
        ended = await self._proofs.end_session(opened.token)
        if ended.status is not OutcomeStatus.COMPLETE:
            log.error("ending a session nobody keeps failed: %s", ended.status.value)
