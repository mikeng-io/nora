"""Account-exact authentication evidence, distinct from service authority and consent."""

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Literal

from nora.domain.identity import Identifier
from nora.domain.managed import Verdict

AuthenticationMethod = Literal["discord_oauth", "telegram_oidc", "signal_code", "whatsapp_code"]


@dataclass(frozen=True)
class SessionBinding:
    person_id: str
    person_revision: str
    account_id: str
    account_revision: str


@dataclass(frozen=True)
class AccountAuthentication:
    """Created only after validating the trusted authentication issuer's assertion."""

    issuer: str
    session_id: str
    account: Identifier
    method: AuthenticationMethod
    proof_issuer: str
    authenticated_at: datetime
    purpose: Literal["sign_in", "session"]
    binding: SessionBinding | None


@dataclass(frozen=True)
class RoomAuthentication:
    """Trusted ingress attests to the sending account and pins the journal to this message. A
    message carries no session or binding, so the writer rechecks identity under lock.
    """

    issuer: str
    message_key: str
    account: Identifier
    authenticated_at: datetime
    purpose: Literal["message"] = "message"

    @property
    def binding(self) -> SessionBinding | None:
        """Always `None` — a room message never carries a binding claim."""
        return None


@dataclass(frozen=True)
class AuthenticatedPrincipal:
    authentication: AccountAuthentication | RoomAuthentication
    binding: SessionBinding
    display_name: str


@dataclass(frozen=True)
class AuthenticationResult:
    verdict: Verdict
    principal: AuthenticatedPrincipal | None = None

    def __post_init__(self) -> None:
        if (self.verdict is Verdict.ALLOWED) != (self.principal is not None):
            raise ValueError("only authenticated results carry a principal")


@dataclass(frozen=True)
class SessionProof:
    """One proof the holder made in a session and when: `second_factor` when it was a
    second factor or a passkey rather than a first way in."""

    completed_at: datetime
    second_factor: bool


@dataclass(frozen=True)
class PersonSession:
    """One session held by an identity, without device details, addresses or tokens."""

    session_id: str
    external_id: str | None
    authenticated_at: datetime
    expires_at: datetime
    methods: tuple[str, ...]
    active: bool = True
    proofs: tuple[SessionProof, ...] = ()

    def __post_init__(self) -> None:
        if not self.session_id.strip():
            raise ValueError("PersonSession.session_id must be non-empty")
        if self.authenticated_at.tzinfo is None or self.authenticated_at.utcoffset() is None:
            raise ValueError("PersonSession.authenticated_at must be timezone-aware")
        if self.expires_at.tzinfo is None or self.expires_at.utcoffset() is None:
            raise ValueError("PersonSession.expires_at must be timezone-aware")


@dataclass(frozen=True)
class Approval:
    """What a person approved, as every token of that approval carries it: the client sign-in,
    the name the client claimed then, how often the person's had all been ended, and the
    `contract.kind` operations it may submit, `None` for all of theirs."""

    sign_in_id: str
    claimed_name: str
    ended: int
    kinds: frozenset[str] | None = None

    def __post_init__(self) -> None:
        if not self.sign_in_id.strip():
            raise ValueError("Approval.sign_in_id must be non-empty")


@dataclass(frozen=True)
class ClientSignIn:
    """One client sign-in as the issuer records it: one person's approval of one client."""

    approval: Approval
    approved_at: datetime


@dataclass(frozen=True)
class IssuedToken:
    """What the issuer says of one live access token of a client sign-in: whose, through
    which client, and for which audiences. Never the token itself."""

    subject: str
    client_id: str
    audience: tuple[str, ...]
    lifetime: timedelta  # from issue to expiry, as the issuer states it
    approval: Approval | None = None  # None: no person approved it through this Nora

    def __post_init__(self) -> None:
        if not self.subject.strip() or not self.client_id.strip():
            raise ValueError("IssuedToken needs a subject and a client")


@dataclass(frozen=True)
class ConsentRequest:
    """A client sign-in waiting for a person's approval: the person the issuer was told is
    signed in, the client asking and what it asks for."""

    request_id: str  # names the client sign-in this becomes once approved
    subject: str
    client_id: str
    client_name: str
    scopes: tuple[str, ...]
    audience: tuple[str, ...]
    grant_types: tuple[str, ...] = ()
    redirect_uris: tuple[str, ...] = ()
    public: bool = False
    own_lifespans: bool = True


@dataclass(frozen=True)
class OpenedSession:
    """One newly opened session and its secret token (excluded from repr)."""

    token: str = field(repr=False)
    session: PersonSession

    def __post_init__(self) -> None:
        if not self.token.strip():
            raise ValueError("OpenedSession.token must be non-empty")
        if any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in self.token):
            raise ValueError("OpenedSession.token must not contain whitespace or control chars")
