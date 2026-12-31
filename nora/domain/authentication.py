"""Account-exact authentication evidence, distinct from service authority and consent."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any, Literal

from nora.domain.identity import Identifier
from nora.domain.managed import Verdict

AuthenticationMethod = Literal["discord_oauth", "telegram_oidc", "signal_code", "whatsapp_code"]
ProofKind = Literal["passkey", "second_factor"]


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


class ClientClass(StrEnum):
    """Closed set of what a client sign-in is for, told by the OAuth grant it was approved through
    and never by what the client says of itself."""

    COMMAND_LINE = "command_line"
    MCP = "mcp"


@dataclass(frozen=True)
class Approval:
    """What a person approved, as every token of it says: the client sign-in, the name claimed
    then, how often the person's had all been ended, its class, and the `contract.kind`s it may
    submit, `None` for all of theirs, which an MCP client never has."""

    sign_in_id: str
    claimed_name: str
    ended: int
    client_class: ClientClass
    kinds: frozenset[str] | None = None

    def __post_init__(self) -> None:
        if not self.sign_in_id.strip():
            raise ValueError("Approval.sign_in_id must be non-empty")
        if not isinstance(self.client_class, ClientClass):
            raise ValueError(f"unknown client class: {self.client_class!r}")
        if self.client_class is ClientClass.MCP and self.kinds is None:
            raise ValueError("an MCP client's Approval names its operation kinds")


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
    own_lifespans: bool = True  # any but the one below
    token_lifetime: timedelta | None = None  # the client's own for a code's access token
    response_types: tuple[str, ...] = ()
    pairwise: bool = False  # told a number made for the client alone, never the person's id
    sent_back_to: str | None = None  # the one address this request itself names
    proof_key: bool = False  # the request is bound to who made it, by PKCE's S256
    begun_by: Literal["device", "code"] | None = None  # by the issuer's address it came to
    # Whether this request says anything of an address to be sent back to, or may hide one.
    names_return: bool = False
    resources: tuple[str, ...] = ()  # the servers it names, as RFC 8707 has it
    registered_for: tuple[str, ...] = ()  # the audiences the client's own registration holds


@dataclass(frozen=True)
class DiscordApplication:
    """The Discord application that shows an app, and the Ed25519 key it signs its notes with."""

    application_id: str
    public_key: bytes


@dataclass(frozen=True)
class App:
    """An app the installation names: it learns from the issuer who somebody is, and no more."""

    client_id: str
    name: str
    url: str
    redirect_url: str
    #: How long the app lets somebody stay, which is how long its token lives.
    stay: timedelta = timedelta(hours=1)
    #: As which application Discord shows it; None where it does not.
    discord: DiscordApplication | None = None


@dataclass(frozen=True)
class AppRequest:
    """What an app asks the issuer to sign somebody in with, as far as it is its own to say."""

    client_id: str
    redirect_url: str
    nonce: str = field(repr=False)
    code_challenge: str = field(repr=False)  # by PKCE's S256


@dataclass(frozen=True)
class SignedNote:
    """What Discord says of who sent an app a request, as the app passed it on: unchecked."""

    payload: str = field(repr=False)
    signature: str = field(repr=False)
    timestamp: str = field(repr=False)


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


#: Accounts as (provider, the account's permanent identifier there).
ProviderAccounts = frozenset[tuple[str, str]]


#: The details that name what does not pass by itself: a provider the authority does not have,
#: and an account that already signs somebody else in.
PROVIDER_NOT_CONFIGURED = "provider-not-configured"
HELD_BY_ANOTHER = "held-by-another"


@dataclass(frozen=True)
class ProviderFlow:
    """One sign-in waiting at the provider. `exchange_code` stays with the browser that began."""

    flow_id: str = field(repr=False)
    exchange_code: str = field(repr=False)
    url: str = field(repr=False)


@dataclass(frozen=True)
class HeldAccounts:
    """The provider accounts that sign one person in, and when they last changed."""

    accounts: ProviderAccounts
    changed_at: datetime | None


@dataclass(frozen=True)
class ProviderIdentity:
    """Where one person's provider accounts are kept, and which ones are."""

    identity_id: str
    accounts: ProviderAccounts


@dataclass(frozen=True)
class SessionCodes:
    """The two halves that together are worth one session's token."""

    exchange_code: str = field(repr=False)
    return_code: str = field(repr=False)


@dataclass(frozen=True)
class HeldProof:
    """One strong proof a person has set up. `label` is their own word for it, else what holds
    it where its maker says; `account` is the one it was added through, None when unknown.
    `holder` is the identity that has it."""

    id: str
    kind: ProofKind
    label: str | None
    added_at: datetime
    account: str | None = None
    holder: str = ""


@dataclass(frozen=True)
class ProofCeremony:
    """One ceremony waiting for the person's device: WebAuthn's options for a passkey, or the
    secret to put into an app for a second factor."""

    id: str = field(repr=False)
    options: Mapping[str, Any] | None = field(default=None, repr=False)
    secret: str | None = field(default=None, repr=False)
    qr: str | None = field(default=None, repr=False)
