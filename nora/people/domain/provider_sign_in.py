"""Signing in at a platform's own sign-in page, and the port that carries it out (Ory Kratos)."""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import Literal, Protocol

from nora.domain.authentication import (
    AuthenticationMethod,
    HeldAccounts,
    ProviderAccounts,
    ProviderFlow,
    ProviderIdentity,
    SessionCodes,
)
from nora.domain.identity import Identifier
from nora.domain.managed import Outcome

#: Only a platform whose sign-in names an account by the identifier a binding holds.
Provider = Literal["discord", "telegram"]
#: Those at which Kratos signs people in. Telegram's `sub` is not its user id, and Kratos v26.2.0
#: reads nothing else, so Nora asks Telegram herself.
PROVIDER_METHODS: Mapping[str, AuthenticationMethod] = MappingProxyType(
    {"discord": "discord_oauth"})

#: The one page of the portal that every platform sends a browser back to. The path is Kratos's own.
CALLBACK_PATH = "/self-service/methods/oidc/callback"


class AccountProvider(Protocol):
    """A platform whose own sign-in tells Nora which account somebody holds."""

    #: Whom the platform's word is from, as a session's record names it.
    issuer: str

    def page(self, *, state: str, nonce: str, challenge: str) -> str:
        """The platform's page to send a browser to; it comes back to the portal alone."""
        ...

    async def account(
        self, *, code: str, verifier: str, nonce: str,
    ) -> tuple[Outcome, Identifier | None]:
        """Whose account `code` is for. Denied for an answer that does not fit, unavailable where
        the platform or its keys do not answer."""
        ...


class ProviderAuthority(Protocol):
    """Who speaks with the provider and holds which account signs in whom. A refusal is denied;
    an answer that cannot be had, the provider's included, is unavailable."""

    async def begin(self, provider: str) -> tuple[Outcome, ProviderFlow | None]:
        """A sign-in at `provider`, naming nobody; `PROVIDER_NOT_CONFIGURED` when it has none."""
        ...

    async def answer(self, *, flow_id: str, code: str, state: str) -> tuple[Outcome, str | None]:
        """Open a session for whoever holds the account the provider confirmed; the half of its
        `SessionCodes` that the ceremony did not have."""
        ...

    async def session_token(self, codes: SessionCodes) -> tuple[Outcome, str | None]:
        """The opened session's token, as often as it is asked for."""
        ...

    async def accounts_of(self, person_id: str) -> tuple[Outcome, HeldAccounts | None]:
        """The provider accounts that sign this person in."""
        ...

    async def all_accounts(self) -> tuple[Outcome, Mapping[str, ProviderIdentity] | None]:
        """Everybody's, by person; whoever has none is there with none."""
        ...

    async def replace_accounts(
        self, identity_id: str, *, person_id: str, accounts: ProviderAccounts,
    ) -> Outcome:
        """Make `accounts` the only ones that sign this person in; nothing else of theirs moves.
        Denied as `HELD_BY_ANOTHER` when one signs somebody else in."""
        ...

    async def remove_stranger(self, provider: str, account: str) -> Outcome:
        """Remove the identity that holds this account if it is nobody's Nora admitted; denied
        when it is somebody's."""
        ...
