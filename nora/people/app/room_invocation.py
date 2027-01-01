"""Share one management path for room commands and member_update. Only verified transport supplies
actor, room and replay key. A message proves no login or binding. Check authority before
resolving targets so all unauthorized requests see the same refusal. Recheck live authority and
target provenance under the gate to reject revoked delegation or moved bindings. File mode
denies."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal, cast

from nora.domain.access_contract import Action, Effect, Identity
from nora.domain.authentication import RoomAuthentication
from nora.domain.identity import Identifier, UnmatchableIdentifierError, id_kinds
from nora.domain.lineage import PORTAL
from nora.domain.link_commands import link_command
from nora.domain.managed import (
    CheckResult,
    Outcome,
    OutcomeStatus,
    Verdict,
    complete,
    denied,
    room_scope_id,
    unavailable,
)
from nora.domain.management import (
    AccessChange,
    AccountRegistration,
    Actor,
    ActorKind,
    Operation,
    Scope,
    ScopeKind,
    Target,
    TargetKind,
)
from nora.domain.models import MENTION_PLACEHOLDER, NormalizedMessage
from nora.domain.ports import RosterSource
from nora.people.app.managed import ManagedServices
from nora.people.app.managed_ops import _REQUIRED_PERMIT, _ident_from, _scope_authority
from nora.people.app.management_invocation import (
    HumanManagement,
    ResolvedTarget,
)

#: What marks a message as an instruction to administer.
MARK = "!!!"
#: The room-management command verb — `!!!member <verb> [reference]`.
ROOM_COMMAND = "!!!member"

RequestKind = Literal["register", "add", "remove"]

_USAGE = (
    "try `!!!member register <account or @who>` to register one account, "
    "or `!!!member add @who` / `!!!member remove @who` for room membership"
)

_KIND_VERBS = {"register", "add", "remove"}

#: Authoritative refusals rendered for the room — detail → the reply that
#: says WHY without quoting store internals back.
_DENIED_REPLIES = {
    "portal-room": "I don't change rooms or access from this chat — do it in the control panel, "
    "where you confirm that it's you",
    "file-mode": "I can't do that here — this room isn't on managed identity",
    "not-a-fresh-message": "that message isn't a fresh instruction — send it as a new message",
    "unknown-scope": "I don't know this room's authority scope — nothing applied",
    "sender-unregistered": "your account isn't registered, so I can't take room commands from you",
    "operator-not-authorized": "you don't have room-management authority here",
    "authentication-changed": "your account changed under me — send that again",
    "unscoped-operation": "that command lost its room scope — nothing applied",
    "unsupported-human-invocation": "that isn't a room-management request I can take",
    "no-such-account": "that's my own account — I can't be registered as somebody",
    "account-already-registered": "that account is already registered",
    "identifier-conflict": "that account is already bound — nothing applied",
    "operation-conflict": "that message already did something else — nothing applied",
    "stale-ownership-revision": "the account's binding moved under me — try again",
    "stale-identity-revision": "that person changed under me — try again",
    "target-binding-changed": "that account moved under me — nothing applied",
}

_UNAVAILABLE_REPLIES = {
    "topology-unavailable": "I can't read the room topology — try again",
    "bindings-unavailable": "I couldn't reach the identity store — try again",
    "own-account-unknown": "I can't tell right now whether that account is mine — try again",
    "authority-unavailable": "I couldn't check your authority just now — try again",
    "authentication-unavailable": "I couldn't verify your account just now — try again",
    "store-failure": "I couldn't confirm what applied — ask the operator to check before retrying",
}


@dataclass(frozen=True)
class RoomRequest:
    """Carry intent only. None selects a mention, an account can register an independent person, and
    a room name can target membership only. Reference kind guides lookup without granting
    authority."""

    kind: RequestKind
    reference: str | None = None
    reference_kind: Literal["mention", "account", "name"] = "mention"


@dataclass(frozen=True)
class Clarify:
    """Submit nothing without one target. Ambiguous covers multiple candidates or no named target.
    Only confirmed absence returns nothing_found."""

    question: str
    status: Literal["ambiguous", "nothing_found"] = "ambiguous"


def marked_in_the_portal(message: NormalizedMessage) -> bool:
    """Whether this is an administration request from the portal room, by the browser or a client
    sign-in: no platform authenticates an account for it, so it is only ever refused."""
    return (message.platform == PORTAL and message.edit_of is None and message.touch is None
            and message.body.lstrip().startswith(MARK) and link_command(message) is None)


def is_room_command(message: NormalizedMessage) -> bool:
    """Dispatch before engagement only from a fresh message's own command text. Edits, reactions and
    quoted content cannot supply new instructions."""
    if message.edit_of is not None or message.touch is not None:
        return False
    body = message.body.lstrip()
    return (
        body[: len(ROOM_COMMAND)].lower() == ROOM_COMMAND
        and (len(body) == len(ROOM_COMMAND) or body[len(ROOM_COMMAND)].isspace())
    )


def parse_room_command(message: NormalizedMessage) -> RoomRequest | str | None:
    """`None` — not a room command; `str` — malformed (the usage reply) or marked where nothing is
    administered (the refusal); `RoomRequest` — the intent `invoke` runs."""
    if marked_in_the_portal(message):
        return _DENIED_REPLIES["portal-room"]
    if not is_room_command(message):
        return None
    tokens = message.body.strip().split()
    if len(tokens) < 2 or tokens[1].lower() not in _KIND_VERBS:
        return _USAGE
    kind = cast(RequestKind, tokens[1].lower())
    reference = " ".join(tokens[2:]).strip() or None
    if reference is None or reference == MENTION_PLACEHOLDER:
        return RoomRequest(kind=kind)  # the message's own @-mention
    if reference.startswith("@"):
        reference = reference[1:].strip()
        if not reference:
            return _USAGE
        # A real platform mention renders as U+FFFC/@-form and rides in
        # `mentions`; a typed "@name" with no mention is a name lookup.
        if message.mentions:
            return RoomRequest(kind=kind, reference=reference,
                               reference_kind="mention")
        return RoomRequest(kind=kind, reference=reference, reference_kind="name")
    if _guess_kind(message.platform, reference) is not None:
        return RoomRequest(kind=kind, reference=reference, reference_kind="account")
    return RoomRequest(kind=kind, reference=reference, reference_kind="name")


def _guess_kind(platform: str, value: str) -> str | None:
    """The declared identifier kind matching this value, or None for a name."""
    kinds = id_kinds(platform)
    if re.fullmatch(r"\+\d{4,}", value) and "phone" in kinds:
        return "phone"
    if re.fullmatch(
        r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
        r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}", value,
    ) and "uuid" in kinds:
        return "uuid"
    if value.isdigit():
        for kind in ("user_id", "lid", "phone"):
            if kind in kinds:
                return kind
    if len(kinds) == 1:
        return next(iter(kinds))
    return None


def _typed_forms(platform: str, values: frozenset[str]) -> frozenset[Identifier]:
    """Type the accepted identifier shapes without guessing unknown kinds."""
    typed = set()
    for value in values:
        kind = _guess_kind(platform, value)
        if kind is None:
            continue
        try:
            typed.add(Identifier(platform=platform, kind=kind, value=value))
        except UnmatchableIdentifierError:
            continue
    return frozenset(typed)


class RoomManagement:
    """The in-room management application: message + intent → the ONE
    authenticated invocation both the `!!!member` command and the
    `member_update` tool submit."""

    def __init__(
        self,
        services: ManagedServices | None,
        *,
        rosters: dict[str, RosterSource] | None = None,
        own_ids: Callable[[str], frozenset[str]] = lambda _platform: frozenset(),
    ) -> None:
        self._services = services
        self._own_ids = own_ids
        self._rosters = rosters or {}
        self._human = (
            HumanManagement(
                services.bindings,
                services.registration, services.authority,
                services.scoped_profile,
            )
            if services is not None
            else None
        )

    def is_command(self, message: NormalizedMessage) -> bool:
        """Whether this message IS a `!!!member` command — the predicate
        the dispatcher is handed at composition."""
        return is_room_command(message)

    def parse(self, message: NormalizedMessage) -> RoomRequest | str | None:
        """The message's intent — `None`/`str`/`RoomRequest`, as
        `parse_room_command` defines."""
        return parse_room_command(message)

    @staticmethod
    def render(result: Outcome | Clarify) -> str:
        """The reply one `invoke` result speaks — the command surface's
        human text. The tool renders the same outcome structurally."""
        if isinstance(result, Clarify):
            return result.question
        if result.status is OutcomeStatus.COMPLETE:
            detail = result.detail or ""
            if detail.startswith("person_"):
                return "registered — they don't have access to this room yet"
            if detail == "still-allowed":
                return (
                    "removed their room grant, but they can still speak here "
                    "through another grant"
                )
            return "done"
        if result.status is OutcomeStatus.DENIED:
            return _DENIED_REPLIES.get(
                result.detail, f"sorry, I can't do that ({result.detail})"
            )
        if result.status is OutcomeStatus.INCOMPLETE:
            return (
                "that only partly applied — ask the operator to reconcile "
                "the recorded operation before retrying"
            )
        return _UNAVAILABLE_REPLIES.get(
            result.detail, "I couldn't reach the identity store — try again"
        )

    async def invoke(
        self, message: NormalizedMessage, request: RoomRequest
    ) -> Outcome | Clarify:
        if message.platform == PORTAL:
            return denied("portal-room")
        services = self._services
        if (
            services is None
            or self._human is None
            or services.access.is_file_backend
        ):
            # File mode is an authoritative refusal, never a pretend apply —
            # the same answer `IdentityAccess` gives managed mutators.
            return denied("file-mode")
        if message.edit_of is not None or message.touch is not None:
            return denied("not-a-fresh-message")

        context = await self._authorized_actor(message, request)
        if isinstance(context, Outcome):
            return context
        actor, authentication, scope, digest, operation_id = context

        target: ResolvedTarget | None = None
        if request.kind == "register":
            resolved = await self._account_target(message, request, operation_id)
            if isinstance(resolved, (Outcome, Clarify)):
                return resolved
            identifiers = resolved
            new_person = "person_" + hashlib.sha256(
                "\n".join(sorted(f"{i.platform}:{i.kind}:{i.value}" for i in identifiers))
                .encode()
            ).hexdigest()[:20]
            target_id = next(
                (i for i in identifiers if request.reference
                 and i.value == request.reference),
                min(identifiers, key=lambda i: (i.kind, i.value)),
            )
            operation = Operation(
                operation_id=operation_id,
                kind="register_account",
                actor=actor,
                target=Target(TargetKind.ACCOUNT, account=target_id),
                payload=AccountRegistration(
                    person_id=new_person, scope=scope, identifiers=identifiers,
                ),
                observed_revisions={"ownership": "unbound",
                                    "authority": digest},
            )
        else:
            picked = await self._person_target(message, request)
            if isinstance(picked, (Outcome, Clarify)):
                return picked
            person_id, person_revision, target = picked
            operation = Operation(
                operation_id=operation_id,
                kind="grant_access" if request.kind == "add" else "revoke_access",
                actor=actor,
                target=Target(TargetKind.SCOPE, scope=scope),
                payload=AccessChange(
                    effect=Effect.ALLOW,
                    subject=Identity(person_id),
                    actions=frozenset({Action.SPEAK, Action.VIEW}),
                ),
                observed_revisions={"authority": digest,
                                    "identity": person_revision},
            )
            outcome = await self._human.apply(operation, authentication, target=target)
            if request.kind == "remove" and outcome.status is OutcomeStatus.COMPLETE:
                still = await services.authority.check(
                    scope=scope, person_id=person_id, permit=Action.SPEAK
                )
                if still.allowed:
                    return complete("still-allowed")
            return outcome
        return await self._human.apply(operation, authentication, target=target)

    async def _authorized_actor(
        self, message: NormalizedMessage, request: RoomRequest
    ) -> tuple[Actor, RoomAuthentication, Scope, str, str] | Outcome:
        """The verified operator's context for apply, or the refusal."""
        services = self._services
        if services is None or self._human is None:  # unreachable — file mode denied first
            return unavailable("bindings-unavailable")
        # The scope is the room the message actually arrived in — topology
        # must confirm it exists, never a caller-supplied value.
        scope = Scope(
            ScopeKind.ROOM,
            room_scope_id(message.platform, message.conversation_id),
        )
        try:
            exists = await services.topology.scope_exists(scope)
        except Exception:  # noqa: BLE001 — an unreadable topology fails closed
            return unavailable("topology-unavailable")
        if not exists:
            return denied("unknown-scope")

        # The actor is the transport-verified sender, resolved live — never
        # a name, mention or body assertion.
        try:
            bound = await services.bindings.resolve(
                message.platform, message.sender_id
            )
        except Exception:  # noqa: BLE001
            return unavailable("bindings-unavailable")
        if bound is None:
            return denied("sender-unregistered")
        sender_account = next(
            (i for i in bound.identifiers if i.value == message.sender_id),
            min(bound.identifiers, key=lambda i: (i.kind, i.value)),
        )
        key = message.message_id or f"{message.sender_id}:{message.timestamp}"
        operation_id = f"room:{message.platform}:{message.conversation_id}:{key}"
        authentication = RoomAuthentication(
            issuer=message.platform,
            message_key=operation_id,
            account=sender_account,
            authenticated_at=datetime.fromtimestamp(
                message.timestamp / 1000, tz=UTC
            ),
        )
        # Authenticate before target reads; apply rechecks inside the mutation gate.
        verified = await self._human.authenticate(authentication)
        if verified.verdict is Verdict.UNAVAILABLE:
            return unavailable("authentication-unavailable")
        if verified.principal is None:
            return denied("authentication-changed")
        person_id = verified.principal.binding.person_id

        # A live scoped check precedes EVERY target read — otherwise an
        # unauthorized operator could probe bindings by naming them. The
        # gate re-runs it at commitment regardless (acceptance 2).
        permit = _REQUIRED_PERMIT[
            "register_account" if request.kind == "register" else "grant_access"
        ]
        check = await services.authority.check(
            scope=scope, person_id=person_id, permit=permit
        )
        if check.verdict is Verdict.UNAVAILABLE:
            return unavailable("authority-unavailable")
        if not check.allowed:
            return denied("operator-not-authorized")

        # The honest `authority` observation the operation carries — the
        # live `check` inside the gate is the enforcement; this pins the
        # digest the journal re-reads.
        digest = await _scope_authority(services.statements, services.topology, scope)
        if isinstance(digest, CheckResult):
            return unavailable(digest.detail or "authority-unavailable")

        actor = Actor(ActorKind.OPERATOR, person_id=person_id, scope=scope)
        return actor, authentication, scope, digest, operation_id

    async def _listed(self, message: NormalizedMessage) -> tuple[frozenset[str], ...]:
        """Each account in the room by all its id forms; none where no list could be read."""
        roster = self._rosters.get(message.platform)
        if roster is None:
            return ()
        try:
            read = await roster.roster(conversation_id=message.conversation_id)
        except Exception:  # noqa: BLE001 — pairing is best-effort
            return ()
        return read.members if read.available else ()

    def _own_refusal(
        self, platform: str, account: frozenset[Identifier],
        members: tuple[frozenset[str], ...],
    ) -> Outcome | None:
        """Why `account` may be Nora's, by any form that her platform or the member list tells."""
        own = self._own_ids(platform)
        hers = [member for member in members if member & own]
        if any(i.value in own.union(*hers) for i in account):
            return denied("no-such-account")
        # A Signal account has two uuids, so another uuid than hers does not say it is another's.
        kinds = {i.kind for i in _typed_forms(platform, own)} - {"uuid"}
        if not own or not (hers or any(i.kind in kinds for i in account)):
            return unavailable("own-account-unknown")
        return None

    @staticmethod
    def _account_forms(
        message: NormalizedMessage, members: tuple[frozenset[str], ...],
    ) -> tuple[tuple[frozenset[Identifier], ...], tuple[str, ...]]:
        """Each mention's id forms deduplicated, plus the mention values none could type."""
        forms: list[frozenset[Identifier]] = []
        unresolved: list[str] = []
        for value in sorted(message.mentions):
            grouped = next((m for m in members if value in m), frozenset({value}))
            typed = _typed_forms(message.platform, grouped)
            if not typed:
                unresolved.append(value)
            elif typed not in forms:
                forms.append(typed)
        return tuple(forms), tuple(unresolved)

    async def _account_target(
        self, message: NormalizedMessage, request: RoomRequest,
        operation_id: str,
    ) -> frozenset[Identifier] | Outcome | Clarify:
        """The one unbound account a register targets, or why it cannot."""
        services = self._services
        if services is None:  # unreachable — invoke denies file mode first
            return unavailable("bindings-unavailable")
        # Mentions and explicit references must agree on one exact account.
        members = await self._listed(message)
        forms, unresolved = self._account_forms(message, members)
        if unresolved:
            return Clarify(
                "I couldn't read every account you named — @-mention "
                "them or give the exact platform id",
                status="nothing_found",
            )
        if request.reference_kind != "mention" and request.reference is not None:
            typed = _typed_forms(
                message.platform, frozenset({request.reference})
            )
            if not typed:
                return Clarify(
                    "I can't read that as a platform account — @-mention "
                    "them or give the exact platform id"
                )
            if not any(typed & form for form in forms):
                forms = (*forms, typed)
        if not forms:
            return Clarify(
                "which account should I register — @-mention them, or "
                "give me their exact platform id?"
            )
        if len(forms) > 1:
            return Clarify(
                "that names more than one account — one at a time, "
                "please"
            )
        identifiers = forms[0]
        refusal = self._own_refusal(message.platform, identifiers, members)
        if refusal is not None:
            return refusal
        try:
            bound = False
            for ident in identifiers:
                if await services.bindings.resolve(
                    ident.platform, ident.value
                ) is not None:
                    bound = True
                    break
            if bound:
                # A bound account is accepted only for this message's exact journaled effect.
                record = await services.bindings.operation(operation_id)
                if record is None:
                    return denied("account-already-registered")
                if record.kind != "register_account" or frozenset(
                    _ident_from(i)
                    for i in record.snapshot.get("identifiers", ())
                ) != identifiers:
                    return denied("operation-conflict")
        except Exception:  # noqa: BLE001
            return unavailable("bindings-unavailable")
        return identifiers

    async def _person_target(
        self, message: NormalizedMessage, request: RoomRequest
    ) -> tuple[str, str, ResolvedTarget] | Outcome | Clarify:
        """The one canonical person a membership change targets, its revision and provenance."""
        services = self._services
        if services is None:  # unreachable — invoke denies file mode first
            return unavailable("bindings-unavailable")
        people: set[str] = set()
        refs: set[tuple[str, str]] = set()
        # EVERY reference the request carries is reconciled as one set: the
        # message's own mentions AND the explicit target. Unresolved or
        # disagreeing references ask before any mutation, never pick one.
        values = set(message.mentions)
        if request.reference_kind == "account" and request.reference is not None:
            values.add(request.reference)
        unresolved: list[str] = []
        try:
            for value in sorted(values):
                bound = await services.bindings.resolve(
                    message.platform, value
                )
                if bound is None:
                    unresolved.append(value)
                    continue
                canonical = await services.bindings.canonical_person(
                    bound.person_id
                )
                if canonical is None:
                    unresolved.append(value)
                    continue
                people.add(canonical)
                refs.add((message.platform, value))
        except Exception:  # noqa: BLE001
            return unavailable("bindings-unavailable")
        if unresolved:
            return Clarify(
                "I couldn't find every account you named — @-mention "
                "them or give their exact platform id (if the account "
                "is new here, register it first)",
                status="nothing_found",
            )
        if request.reference_kind == "name":
            try:
                named = await services.access.room_refs(
                    message.platform, message.conversation_id
                )
            except Exception:  # noqa: BLE001
                return unavailable("bindings-unavailable")
            name = (request.reference or "").strip().lower()
            exact = [r for r in named if (r.name or "").lower() == name]
            partial = exact or [
                r for r in named
                if name and name in (r.name or "").lower()
            ]
            if len(partial) == 0:
                return Clarify(
                    f"nobody called {request.reference!r} in this room — "
                    "@-mention them or give the exact platform id",
                    status="nothing_found",
                )
            if len(partial) > 1:
                return Clarify(
                    f"{request.reference!r} could be "
                    + " or ".join(r.name or r.person_id for r in partial)
                    + " — which one?"
                )
            # A name and a mention naming the same person deduplicate; a
            # disagreement meets the `len(people) > 1` clarify below.
            people.add(partial[0].person_id)
        if not people:
            return Clarify(
                "I couldn't find every account you named — @-mention "
                "them or give their exact platform id (if the account "
                "is new here, register it first)",
                status="nothing_found",
            )
        if len(people) > 1:
            return Clarify(
                "that refers to more than one person — one at a time, please"
            )
        person_id = next(iter(people))
        try:
            person = await services.bindings.person(person_id)
        except Exception:  # noqa: BLE001
            return unavailable("bindings-unavailable")
        if person is None:
            return unavailable("bindings-unavailable")
        return person_id, str(person.revision), ResolvedTarget(
            refs=frozenset(refs)
        )
