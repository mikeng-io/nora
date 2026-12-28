"""The one link service, for the portal and for a private chat. Whoever calls proves the holder's
exact account first and says how; bodies never supply actor, account or proof. A holder who
manages access anywhere approves with a passkey or second factor only, so never from a chat.
Both private challenges are committed with the request, and each side sees only its own."""

from __future__ import annotations

import logging
import secrets
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from nora.domain.account_linking import (
    ConsentProof,
    ConsentSurface,
    LinkState,
    LinkStateError,
    PendingLink,
)
from nora.domain.authentication import AccountAuthentication, AuthenticatedPrincipal
from nora.domain.first_account import PrivateChat
from nora.domain.identity import Identifier
from nora.domain.managed import (
    AccountState,
    CheckResult,
    ManagedAccount,
    Outcome,
    PersonLifecycle,
    Verdict,
    complete,
    denied,
    unavailable,
)
from nora.domain.managed_ports import (
    BindingStore,
    IdentityRegistry,
    LinkChallengeDelivery,
    LinkRequestStore,
)
from nora.domain.management import (
    Actor,
    ActorKind,
    LinkApproval,
    LinkPair,
    LinkRefusal,
    LinkRequest,
    LinkSide,
    Operation,
    OperationError,
    Target,
    TargetKind,
    Unlink,
)
from nora.memory import ActAuthority, act_event
from nora.people.app.authentication import AccountSessions
from nora.people.app.first_account import FirstAccountChecks, FirstAccounts
from nora.people.app.link_codes import LinkCodes
from nora.people.app.link_publication import LinkPublicationService
from nora.people.app.managed import RegistrationService
from nora.people.domain.links import exact_identifier

log = logging.getLogger(__name__)

LIFETIME = timedelta(minutes=15)

#: Only trusted provider re-authentication can supply HTTP consent.
#: Every code-login method remains authentication without consent authority.
_REAUTH_SURFACE: Mapping[str, ConsentSurface] = {
    "discord_oauth": ConsentSurface.DISCORD_REAUTH,
    "telegram_oidc": ConsentSurface.TELEGRAM_REAUTH,
}

#: These platforms cannot approve through HTTP; code-login proof is insufficient.
#: Supported private transports own their approval surface (account-linking.md).
_TRANSPORT_ONLY: frozenset[str] = frozenset({"signal", "whatsapp"})

#: Platforms a link request may name at all — each side needs a consent
#: surface (a private transport decision or a provider re-auth), so an
#: account on any other platform could never approve.
_CONSENTABLE: frozenset[str] = frozenset({"signal", "discord", "telegram"})


def _utcnow() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True)
class HolderProof:
    """That a holder controls `account`: who checked it, on which surface and when it was
    proved. Made by the code that checked, never from what a request says."""

    account: Identifier
    person_id: str
    issuer: str
    surface: ConsentSurface
    authenticated_at: datetime


@dataclass(frozen=True)
class HolderLinkView:
    """The per-side slice ONE authenticated holder may see — the request,
    their own approval state and their own challenge, never the other
    holder's (`nonce` stays out of `repr` so a logged view cannot leak it)."""

    request_id: str
    side: LinkSide
    pair: LinkPair
    surviving_person: str
    state: LinkState
    created_at: datetime
    expires_at: datetime
    approved: frozenset[LinkSide]
    nonce: str = field(repr=False)


@dataclass(frozen=True)
class LinkActionResult:
    """A decision attempt: the outcome plus the request state afterwards,
    so a refusal can still show the holder where the request landed."""

    outcome: Outcome
    state: LinkState | None = None


class HolderLinkService:
    """Revalidate holders and route link effects to publication and unlink to registration. The
    durable store owns requests and challenges."""

    def __init__(
        self,
        bindings: BindingStore,
        registry: IdentityRegistry,
        links: LinkRequestStore,
        publication: LinkPublicationService,
        registration: RegistrationService,
        *,
        signal_delivery: LinkChallengeDelivery | None = None,
        lifetime: timedelta = LIFETIME,
        clock: Callable[[], datetime] = _utcnow,
        code_key: bytes = b"",
        first_accounts: FirstAccountChecks | None = None,
    ) -> None:
        self._bindings = bindings
        self._sessions = AccountSessions(bindings, registry)
        self._links = links
        self._publication = publication
        self._registration = registration
        self._signal_delivery = signal_delivery
        self._lifetime = lifetime
        self._clock = clock
        # Two processes must read one code alike, so without a shared key there are none.
        self._codes = LinkCodes(
            bindings, key=code_key, lifetime=lifetime, clock=clock) if code_key else None
        self._first = FirstAccounts(
            bindings, registry, publication, first_accounts, key=code_key, lifetime=lifetime,
            clock=clock) if code_key and first_accounts is not None else None

    async def request_link(
        self,
        authentication: AccountAuthentication,
        *,
        request_id: str,
        receiving: Identifier,
        surviving_person: str,
    ) -> HolderLinkView | Outcome:
        """Observe live state and persist the request plus both private
        challenges in one durable write, then push each side's challenge
        where a private transport exists."""
        if not request_id.strip():
            return denied("request-id-required")
        checked = await self._principal(authentication)
        if isinstance(checked, Outcome):
            return checked
        initiating = authentication.account
        if initiating == receiving:
            return denied("same-account")
        if not {initiating.platform, receiving.platform} <= _CONSENTABLE:
            return denied("platform-not-consentable")
        link = await self._open(
            initiating, person_id=checked.binding.person_id, issuer=authentication.proof_issuer,
            receiving=receiving, surviving_person=surviving_person, request_id=request_id)
        if isinstance(link, Outcome):
            return link
        await self._deliver_signal_challenges(link)
        view = await self.view_link(authentication, request_id=link.request_id)
        return view

    @property
    def codes(self) -> LinkCodes | None:
        """The link codes, or None where the installation has no key to make them with."""
        return self._codes

    @property
    def first(self) -> FirstAccounts | None:
        """Claiming a first account, or None where the installation has no key for its codes."""
        return self._first

    async def undo_claim(self, chat: PrivateChat, *, asked_by: str) -> Outcome | None:
        """Unlink the account that `chat` is, asked for there; None unless a claim brought it to
        whoever holds it. Whoever writes in that chat holds the account, and it only takes away."""
        if self._first is None:
            return None
        found = await self._bindings.accounts_naming(chat.identifiers)
        if len(found) != 1 or found[0].state is not AccountState.BOUND or not (
                await self._first.claimed(found[0])):
            return None
        [account] = found
        person = await self._bindings.person(account.person_id)
        if person is None:
            return unavailable("identity-unavailable")
        if person.lifecycle is not PersonLifecycle.ACTIVE:
            return None  # undone, the account could be claimed out of the suspension
        proved = exact_identifier(account)
        return await self._unlink(
            Unlink(account.person_id), operation_id=f"{asked_by}:unlink",
            person_id=account.person_id, person_revision=str(person.revision), proved=proved,
            issuer=f"{chat.platform}-private-chat", account=proved,
            account_revision=str(account.revision))

    async def link_with_code(
        self, holder: HolderProof, *, code: str, request_id: str,
    ) -> PendingLink | Outcome:
        """Open a request between the holder's account and the one `code` was made for. The
        code is used up; nothing is approved. Only the code's own identity hears that it is."""
        if self._codes is None:
            return denied("codes-not-set-up")
        try:
            live = await self._codes.find(code)
            if live is None:
                return denied("no-such-code")
            if live.account.person_id == holder.person_id:
                return denied("own-code")
            receiving = exact_identifier(live.account)
            observation = await self._publication.observe(
                initiating=holder.account, receiving=receiving)
            if isinstance(observation, CheckResult):
                if observation.verdict is not Verdict.DENIED:
                    return unavailable("link-unavailable")
                # Whatever is wrong with the other side is not this holder's to know.
                own = observation.detail == "account-brought-in"
                return denied(observation.detail if own else "no-such-code")
            if await self._codes.spend(code) is None:
                return denied("no-such-code")
        except Exception as error:  # noqa: BLE001 — an unreadable store is unavailable
            log.error("link code not taken: %s", type(error).__name__)
            return unavailable("link-unavailable")
        return await self._open(
            holder.account, person_id=holder.person_id, issuer=holder.issuer,
            receiving=receiving, request_id=request_id, by_code=True)

    async def decide_shown(
        self, holder: HolderProof, *, operation_id: str, request_id: str, effect_id: str,
        approve: bool,
    ) -> LinkActionResult:
        """One holder's approval or refusal of exactly the effect they were shown. Approving a
        side that is already approved carries a waiting link on and records nothing new."""
        link = await self._read(request_id)
        if isinstance(link, Outcome):
            return LinkActionResult(link)
        side = self._side_of(link, holder.account)
        if side is None:
            return LinkActionResult(denied("not-a-party"))
        if link.effect_id != effect_id:
            return LinkActionResult(denied("stale-effect"), state=link.state)
        if approve and side in link.approved:
            return await self._settled(link)
        kind = ("approve_link" if approve
                else "cancel_link" if side is LinkSide.INITIATING else "refuse_link")
        try:
            nonce = await self._links.challenge(request_id, side=side)
            if nonce is None:
                return LinkActionResult(unavailable("challenge-unavailable"), state=link.state)
            proof = ConsentProof(
                account=holder.account, issuer=holder.issuer, surface=holder.surface,
                authenticated_at=holder.authenticated_at, request_id=request_id, nonce=nonce)
        except LinkStateError as error:
            return LinkActionResult(denied(str(error)), state=link.state)
        except Exception as error:  # noqa: BLE001 — an unreadable store is unavailable
            log.error("link challenge unavailable: %s", type(error).__name__)
            return LinkActionResult(unavailable("challenge-unavailable"), state=link.state)
        return await self._decide(
            link, side, kind, operation_id=operation_id, actor_account=holder.account,
            issuer=holder.issuer, person_id=holder.person_id, proof=proof)

    async def _open(
        self, initiating: Identifier, *, person_id: str, issuer: str, receiving: Identifier,
        request_id: str, surviving_person: str | None = None, by_code: bool = False,
    ) -> PendingLink | Outcome:
        observation = await self._publication.observe(
            initiating=initiating, receiving=receiving,
            surviving_person=surviving_person)
        if isinstance(observation, CheckResult):
            return _check_outcome(observation)
        try:
            operation = Operation(
                operation_id=request_id, kind="request_link",
                actor=Actor(
                    ActorKind.HOLDER, person_id=person_id,
                    account=initiating,
                    proof_issuer=issuer),
                target=Target(TargetKind.ACCOUNT, account=receiving),
                payload=LinkRequest(observation.surviving_person),
                observed_revisions=dict(observation.revisions),
            )
            nonces = {LinkSide.INITIATING: secrets.token_urlsafe(24),
                      LinkSide.RECEIVING: secrets.token_urlsafe(24)}
            link = PendingLink.request(
                operation, receiving_person=observation.receiving_person,
                initiating_nonce=nonces[LinkSide.INITIATING],
                receiving_nonce=nonces[LinkSide.RECEIVING],
                created_at=(now := self._clock()),
                expires_at=now + self._lifetime, by_code=by_code)
            return await self._links.create(link, nonces=nonces)
        except (OperationError, LinkStateError) as error:
            return denied(str(error) or "link-request-refused")
        except Exception:  # noqa: BLE001 — an unreadable store is unavailable
            log.error("link request store unavailable")
            return unavailable("request-unavailable")

    async def view_link(
        self,
        authentication: AccountAuthentication,
        *,
        request_id: str,
    ) -> HolderLinkView | Outcome:
        """The caller's own side of one request — including their private
        challenge — or a refusal when they are not a named holder."""
        checked = await self._principal(authentication)
        if isinstance(checked, Outcome):
            return checked
        link = await self._read(request_id)
        if isinstance(link, Outcome):
            return link
        side = self._side_of(link, authentication.account)
        if side is None:
            return denied("not-a-party")
        return await self._view(link, side)

    async def decide(
        self,
        authentication: AccountAuthentication,
        *,
        operation_id: str,
        request_id: str,
        action: str,
        nonce: str,
    ) -> LinkActionResult:
        """A private HTTP decision — a `sign_in` assertion whose method
        maps to the account's consent surface, because a retained session
        is not consent (`management.md`)."""
        if authentication.purpose != "sign_in":
            return LinkActionResult(denied("fresh-authentication-required"))
        surface = _REAUTH_SURFACE.get(authentication.method)
        if surface is None or authentication.account.platform in _TRANSPORT_ONLY:
            return LinkActionResult(denied("consent-surface-required"))
        checked = await self._principal(authentication)
        if isinstance(checked, Outcome):
            return LinkActionResult(checked)
        link = await self._read(request_id)
        if isinstance(link, Outcome):
            return LinkActionResult(link)
        side = self._side_of(link, authentication.account)
        if side is None:
            return LinkActionResult(denied("not-a-party"), state=link.state)
        kind = _decision_kind(action, side)
        if kind is None:
            return LinkActionResult(denied("unknown-decision"), state=link.state)
        try:
            proof = ConsentProof(
                account=authentication.account,
                issuer=authentication.proof_issuer, surface=surface,
                authenticated_at=authentication.authenticated_at,
                request_id=request_id, nonce=nonce)
        except LinkStateError as error:
            return LinkActionResult(denied(str(error)), state=link.state)
        return await self._decide(
            link, side, kind, operation_id=operation_id,
            actor_account=authentication.account,
            issuer=authentication.proof_issuer,
            person_id=checked.binding.person_id, proof=proof)

    async def decide_from_transport(
        self,
        *,
        sender: frozenset[Identifier],
        issuer: str,
        timestamp_ms: int,
        request_id: str,
        nonce: str,
        approve: bool,
    ) -> Outcome:
        """A private consent message from the trusted transport — account
        control is the transport's own provenance (`sourceNumber`/
        `sourceUuid`), never a session and never message-claimed text."""
        link = await self._read(request_id)
        if isinstance(link, Outcome):
            return link
        sender_ids = frozenset(i for i in sender if i.platform == "signal")
        record = await self._sender_account(sender_ids)
        if isinstance(record, Outcome):
            return record
        side = None
        for candidate in LinkSide:
            bound = await self._bindings.record_for(
                account=link.pair.account(candidate))
            if bound is not None and bound.account_id == record.account_id:
                side = candidate
        if side is None:
            return denied("not-a-party")
        authenticated_at = datetime.fromtimestamp(timestamp_ms / 1000, UTC)
        kind = ("approve_link" if approve
                else "cancel_link" if side is LinkSide.INITIATING else "refuse_link")
        try:
            proof = ConsentProof(
                account=link.pair.account(side), issuer=issuer,
                surface=ConsentSurface.SIGNAL_PRIVATE,
                authenticated_at=authenticated_at,
                request_id=request_id, nonce=nonce)
        except LinkStateError as error:
            return denied(str(error))
        result = await self._decide(
            link, side, kind,
            operation_id=f"signal:{request_id}:{side.value}:{timestamp_ms}",
            actor_account=link.pair.account(side), issuer=issuer,
            person_id=record.person_id, proof=proof)
        return result.outcome

    async def unlink(
        self,
        authentication: AccountAuthentication,
        *,
        operation_id: str,
        expected_person: str,
    ) -> Outcome:
        """Bind unlink to the live account and identity, ownership and authority revisions so
        registration revokes the exact binding and its sessions."""
        checked = await self._principal(authentication)
        if isinstance(checked, Outcome):
            return checked
        binding = checked.binding
        return await self._unlink(
            Unlink(expected_person), operation_id=operation_id, person_id=binding.person_id,
            person_revision=binding.person_revision, proved=authentication.account,
            issuer=authentication.proof_issuer, account=authentication.account,
            account_revision=binding.account_revision)

    async def unlinks(self, proved_account_id: str, others: Collection[str]) -> dict[str, str]:
        """Which other accounts of the identity the holder of `proved_account_id` may unlink:
        each by the link that brought it to theirs."""
        return {
            account_id: link.request_id for link in await self._links.that_brought(others)
            if proved_account_id in link.kept for account_id in link.brought & set(others)}

    async def unlink_account(
        self, holder: HolderProof, *, operation_id: str, account: ManagedAccount,
        brought_by: str | None,
    ) -> Outcome:
        """Detach `account`: the holder's own proved one, or one that `brought_by` brought in."""
        try:
            person = await self._bindings.person(holder.person_id)
        except Exception:  # noqa: BLE001 — an unreadable store is unavailable
            person = None
        if person is None:
            return unavailable("identity-unavailable")
        return await self._unlink(
            Unlink(holder.person_id, brought_by), operation_id=operation_id,
            person_id=holder.person_id, person_revision=str(person.revision),
            proved=holder.account, issuer=holder.issuer,
            account=holder.account if brought_by is None else exact_identifier(account),
            account_revision=str(account.revision))

    async def _unlink(
        self, payload: Unlink, *, operation_id: str, person_id: str, person_revision: str,
        proved: Identifier, issuer: str, account: Identifier, account_revision: str,
    ) -> Outcome:
        try:
            authority = await self._publication.authority_revision(person_id)
        except Exception:  # noqa: BLE001 — an unreadable authority is unavailable
            authority = None
        if authority is None:
            return unavailable("authority-unavailable")
        try:
            operation = Operation(
                operation_id=operation_id, kind="unlink_account",
                actor=Actor(ActorKind.HOLDER, person_id=person_id, account=proved,
                            proof_issuer=issuer),
                target=Target(TargetKind.ACCOUNT, account=account), payload=payload,
                observed_revisions={"identity": person_revision, "ownership": account_revision,
                                    "authority": authority})
        except OperationError as error:
            return denied(str(error))
        return await self._registration.apply(operation)

    async def _principal(
        self, authentication: AccountAuthentication
    ) -> AuthenticatedPrincipal | Outcome:
        """Revalidate the retained exact-account binding; session proof is never consent."""
        result = await self._sessions.check(authentication)
        if result.verdict is Verdict.UNAVAILABLE:
            return unavailable("authentication-unavailable")
        if result.principal is None:
            return denied("authentication-refused")
        return result.principal

    async def _read(self, request_id: str) -> PendingLink | Outcome:
        try:
            link = await self._links.get(request_id)
        except Exception:  # noqa: BLE001 — an unreadable store is unavailable
            log.error("link request read unavailable")
            return unavailable("request-unavailable")
        if link is None:
            return denied("unknown-request")
        return link

    @staticmethod
    def _side_of(link: PendingLink, account: Identifier) -> LinkSide | None:
        return next(
            (side for side in LinkSide if link.pair.account(side) == account),
            None)

    async def _view(self, link: PendingLink, side: LinkSide) -> HolderLinkView | Outcome:
        try:
            nonce = await self._links.challenge(link.request_id, side=side)
        except Exception:  # noqa: BLE001 — an unreadable store is unavailable
            return unavailable("challenge-unavailable")
        if nonce is None:
            return unavailable("challenge-unavailable")
        return HolderLinkView(
            request_id=link.request_id, side=side, pair=link.pair,
            surviving_person=link.surviving_person, state=link.state,
            created_at=link.created_at, expires_at=link.expires_at,
            approved=link.approved, nonce=nonce)

    async def _decide(
        self,
        link: PendingLink,
        side: LinkSide,
        kind: str,
        *,
        operation_id: str,
        actor_account: Identifier,
        issuer: str,
        person_id: str,
        proof: ConsentProof,
    ) -> LinkActionResult:
        """Persist one side's decision and centrally publish a fully approved request."""
        if kind == "approve_link" and proof.surface is not ConsentSurface.PORTAL_SECOND_FACTOR:
            try:
                managers = await self._publication.managers(frozenset({link.owners[side]}))
            except Exception:  # noqa: BLE001 — an unreadable record is unavailable
                return LinkActionResult(unavailable("authority-unavailable"), state=link.state)
            if managers:
                return LinkActionResult(denied("second-factor-needed"), state=link.state)
        payload: object = (
            LinkApproval(request_id=link.request_id, side=side, pair=link.pair,
                         surviving_person=link.surviving_person)
            if kind == "approve_link"
            else LinkRefusal(request_id=link.request_id, side=side, pair=link.pair))
        try:
            operation = Operation(
                operation_id=operation_id, kind=kind,
                actor=Actor(ActorKind.HOLDER, person_id=person_id,
                            account=actor_account, proof_issuer=issuer),
                target=Target(TargetKind.ACCOUNT, account=link.pair.receiving),
                payload=payload, observed_revisions=dict(link.revisions))
            changed = await self._links.decide(operation, proof, now=self._clock())
        except (OperationError, LinkStateError) as error:
            return LinkActionResult(
                denied(str(error) or "decision-refused"), state=link.state)
        except Exception:  # noqa: BLE001 — an unreadable store is unavailable
            log.error("link decision store unavailable")
            return LinkActionResult(unavailable("decision-unavailable"),
                                    state=link.state)
        return await self._settled(changed)

    async def _settled(self, link: PendingLink) -> LinkActionResult:
        """What a recorded decision comes to: carried out once both holders have approved."""
        if not link.ready:
            return LinkActionResult(complete("recorded"), state=link.state)
        outcome = await self._publication.commit(link.request_id, now=self._clock())
        try:
            final = await self._links.get(link.request_id)
        except Exception:  # noqa: BLE001 — a state read failure still reports the commit outcome
            final = None
        return LinkActionResult(
            outcome, state=final.state if final is not None else link.state)

    async def _sender_account(
        self, sender: frozenset[Identifier]
    ) -> ManagedAccount | Outcome:
        """Resolve all transport sender aliases to one exact account; conflicts refuse."""
        records = []
        try:
            for ident in sender:
                bound = await self._bindings.record_for(account=ident)
                if bound is not None:
                    records.append(bound)
        except Exception:  # noqa: BLE001 — an unreadable store is unavailable
            return unavailable("sender-unavailable")
        if not records or len({r.account_id for r in records}) != 1:
            return denied("sender-conflict" if records else "sender-unbound")
        return records[0]

    async def _deliver_signal_challenges(self, link: PendingLink) -> None:
        """Deliver exact-account challenges; failed pushes leave private-view retrieval."""
        if self._signal_delivery is None:
            return
        for side in LinkSide:
            account = link.pair.account(side)
            if account.platform != "signal":
                continue
            nonce = await self._links.challenge(link.request_id, side=side)
            if nonce is None:
                continue
            try:
                authority = ActAuthority(None, identity=link.owners[LinkSide.INITIATING])
                with act_event(f"{link.request_id}:{side.value}", authority):
                    await self._signal_delivery.deliver(
                        account=account, text=_challenge_text(link, side, nonce))
            except Exception:  # noqa: BLE001 — a failed push never blocks the pull view
                log.warning(
                    "link challenge delivery failed for request %s side %s",
                    link.request_id, side.value)


def _challenge_text(link: PendingLink, side: LinkSide, nonce: str) -> str:
    """Render the exact pair, survivor, request id and private reply syntax."""
    account = link.pair.account(side)
    other = link.pair.account(
        LinkSide.RECEIVING if side is LinkSide.INITIATING else LinkSide.INITIATING)
    return (
        "Nora account-link request "
        f"{link.request_id}: link {_ident_text(account)} with "
        f"{_ident_text(other)}; the surviving person is "
        f"{link.surviving_person}.\n"
        f"Approve: !!!link approve {link.request_id} {nonce}\n"
        f"Refuse: !!!link refuse {link.request_id} {nonce}\n"
        f"Expires: {link.expires_at.astimezone(UTC).isoformat()}")


def _ident_text(account: Identifier) -> str:
    return f"{account.platform}:{account.kind}:{account.value}"


def _decision_kind(action: str, side: LinkSide) -> str | None:
    """Map a side's verb; only the initiating side can cancel."""
    if action == "approve":
        return "approve_link"
    if action == "cancel" and side is LinkSide.INITIATING:
        return "cancel_link"
    if action == "refuse":
        return "refuse_link" if side is LinkSide.RECEIVING else None
    return None


def _check_outcome(result: CheckResult) -> Outcome:
    if result.verdict is Verdict.DENIED:
        return denied(result.detail or "link-refused")
    return unavailable(result.detail or "link-unavailable")
