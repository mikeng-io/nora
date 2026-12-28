"""The public door over the real link service, with people who signed in with an account.

The stores are the shared fakes or Postgres; Kratos is the shared fakes, joined so that ending
an identity's sessions in one ends them in the other, as they are one service.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

from nora.app.api import build_public_door, public_operations, public_routes
from nora.domain.access_contract import (
    Action,
    Effect,
    Identity,
    ResourceAddress,
    ResourceKind,
    Statement,
    authored,
)
from nora.domain.authentication import AccountAuthentication, PersonSession, SessionProof
from nora.domain.identity import Identifier
from nora.domain.managed import (
    AccountState,
    ManagedAccount,
    ManagedPerson,
    Outcome,
    OutcomeStatus,
    PersonLifecycle,
    Verdict,
)
from nora.domain.management import Scope, ScopeKind
from nora.infra.sql.managed_identity import SqlBindingStore
from nora.memory import talked_privately
from nora.obs.metrics import Metrics
from nora.people import AccountSessions, PortalLinks
from nora.people.app.first_account import FirstAccountChecks
from nora.people.app.holder_link import HolderLinkService
from nora.people.app.managed import ManagedServices
from nora.testing.grant_store import FakeGrantStore
from nora.testing.managed import (
    FakeBindingStore,
    FakeIdentityRegistry,
    FakeLinkRequests,
    FakeTopologySource,
)
from nora.testing.proof_authority import FakeProofAuthority
from nora.testing.session_authority import FakeSessionAuthority
from nora.testing.statement_record import FakeStatementRecord

OPERATIONS = "/v1/management/operations"
LINKS = "/v1/management/links"
ACCOUNTS = "/v1/management/accounts"
UNIT = Scope(ScopeKind.UNIT, "synthetic-unit")
_METHOD: dict[str, Any] = {"signal": "signal_code", "whatsapp": "whatsapp_code",
                           "discord": "discord_oauth", "telegram": "telegram_oidc"}


class _Kratos(FakeIdentityRegistry):
    def __init__(self, sessions: FakeSessionAuthority) -> None:
        super().__init__()
        self._held = sessions

    async def drop_sessions(self, *, external_id: str) -> Outcome:
        dropped = await super().drop_sessions(external_id=external_id)
        if dropped.status is OutcomeStatus.COMPLETE:
            for session in list(self._held.by_token.values()):
                if session.external_id == external_id:
                    self._held.end(session.session_id)
        return dropped


class LinkWorld:
    """People, their accounts and sessions, and the door they call."""

    def __init__(
        self, bindings: Any = None, links: Any = None, *, code_key: bytes = b"synthetic",
    ) -> None:
        self.bindings = bindings if bindings is not None else FakeBindingStore()
        self.links = links if links is not None else FakeLinkRequests()
        self.statements = FakeStatementRecord()
        self.sessions = FakeSessionAuthority()
        self.registry = _Kratos(self.sessions)
        self.metrics = Metrics()
        self.ahead = timedelta(0)
        self.services = ManagedServices(
            self.bindings, self.statements, FakeGrantStore(),
            FakeTopologySource(rooms={}, units={UNIT.id}),
            self.registry, self.links, proofs=FakeProofAuthority())
        #: Who turned recognition or the reading of their social accounts off.
        self.said_no: set[str] = set()
        self.talked: set[str] = set()
        self.found_at: dict[str, str | None] | None = {
            "signal": "+15550199999", "telegram": "nora_test_bot"}

        async def said_no(person_id: str) -> bool:
            return person_id in self.said_no

        self.holder = HolderLinkService(
            self.bindings, self.registry, self.links, self.services.publication,
            self.services.registration, clock=self.now, code_key=code_key,
            first_accounts=FirstAccountChecks(self.statements, said_no, self._talked))
        self.portal = PortalLinks(
            bindings=self.bindings, sessions=self.sessions, links=self.links,
            publication=self.services.publication, service=self.holder, clock=self.now,
            reach=["signal", "telegram"], sleep=self._she_looks)
        self._registered = datetime(2026, 1, 1, tzinfo=UTC)
        self.client: Any = None

    async def _she_looks(self, _seconds: float) -> None:
        """The running Nora takes her turn while the door waits; None where she is away."""
        if self.found_at is not None and self.holder.first is not None:
            await self.holder.first.say_where(self._found_at)

    async def _found_at(self) -> dict[str, str | None]:
        assert self.found_at is not None
        return self.found_at

    async def _talked(self, chat: Any, holder: Any, own: Any) -> bool:
        # The fakes keep no transcript: a test of theirs says who talked with Nora in private.
        if isinstance(self.bindings, SqlBindingStore):
            return await talked_privately(self.bindings._engine, chat, holder, own)
        return bool(self.talked & set(holder) - set(own))

    def now(self) -> datetime:
        return datetime.now(UTC) + self.ahead

    async def open(self, aiohttp_client: Any) -> LinkWorld:
        self.client = await aiohttp_client(build_public_door(
            routes=public_routes(
                bindings=self.bindings, sessions=self.sessions, links=self.portal),
            operations=public_operations(
                bindings=self.bindings, sessions=self.sessions, statements=self.statements,
                fresh_proof_seconds=300, links=self.portal),
            metrics=self.metrics, bindings=self.bindings, sessions=self.sessions,
            portal_origin="https://portal.example"))
        return self

    async def account(
        self, person: str, *identifiers: Identifier, label: str | None = None,
    ) -> str:
        """Bind an account to `person`, registered now if they are new: later than everyone
        before them."""
        account_id = str(uuid4())
        self._registered += timedelta(days=1)
        written = await self.bindings.register(
            person=ManagedPerson(person, PersonLifecycle.ACTIVE, display_name=person,
                                 registered_at=self._registered),
            account=ManagedAccount(account_id, person, identifiers[0].platform,
                                   frozenset(identifiers), AccountState.BOUND, label=label))
        assert written.status is OutcomeStatus.COMPLETE
        await self.registry.ensure_identity(external_id=person, traits={})
        return account_id

    async def sign_in(
        self, person: str, identifier: Identifier | None, *, passkey: bool = False,
        ago: timedelta = timedelta(0),
    ) -> str:
        """A session of `person`, opened with the account `identifier` names, or by passkey."""
        token, session_id = f"token-{uuid4()}", f"sess-{uuid4()}"
        at = datetime.now(UTC) - ago - timedelta(seconds=1)
        self.sessions.mint(token, PersonSession(
            session_id, person, at, at + timedelta(hours=24),
            ("passkey",) if passkey else ("code",),
            proofs=(SessionProof(at, second_factor=passkey),)))
        if passkey:
            self.sessions.strong[person] = frozenset({"passkey"})
        if identifier is not None:
            recorded = await AccountSessions(self.bindings, self.registry).check(
                AccountAuthentication(
                    issuer="kratos", session_id=session_id, account=identifier,
                    method=_METHOD[identifier.platform], proof_issuer="synthetic",
                    authenticated_at=at, purpose="sign_in", binding=None))
            assert recorded.verdict is Verdict.ALLOWED
        return token

    async def manage(self, person: str) -> None:
        """Let `person` hold a management action."""
        await self.statements.change(
            add=[Statement(Identity(person), Action.MANAGE_GRANTS,
                           ResourceAddress(ResourceKind.UNIT, UNIT.id), Effect.ALLOW,
                           authored())],
            operation_id=f"seed-{uuid4()}")

    async def do(
        self, token: str, kind: str, subject: str | None = None, *, op_id: str | None = None,
        **said: Any,
    ) -> dict[str, Any]:
        """One operation's answer: its payload, or its outcome alone where there is none."""
        about = {} if subject is None else {"subject": subject}
        response = await self.client.post(
            OPERATIONS, headers={"Authorization": f"Bearer {token}"},
            json={"id": op_id or str(uuid4()), "kind": kind, **about, **said})
        body = await response.json()
        return body.get("payload") or body

    async def read(self, token: str, path: str) -> dict[str, Any]:
        response = await self.client.get(path, headers={"Authorization": f"Bearer {token}"})
        return await response.json()

    async def open_link(self, token: str) -> dict[str, Any]:
        """The one open request the holder sees."""
        [item] = (await self.read(token, LINKS))["payload"]["items"]
        return item

    async def approve(self, token: str) -> dict[str, Any]:
        link = await self.open_link(token)
        return await self.do(token, "approve_link", link["id"], revision=link["revision"])

    async def bring(
        self, asking: str, asked: str, bringing: str, brought: str,
    ) -> dict[str, Any]:
        """Make a code for account `asked` and bring it from `brought`."""
        code = (await self.do(asking, "link_code", asked))["code"]
        assert code is not None
        return await self.do(bringing, "link", brought, code=code)

    async def holder_of(self, identifier: Identifier) -> str | None:
        account = await self.bindings.record_for(account=identifier)
        return None if account is None else account.person_id
