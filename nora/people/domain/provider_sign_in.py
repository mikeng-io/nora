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
)
from nora.domain.managed import Outcome

#: Only a platform whose sign-in names an account by the identifier a binding holds. Telegram's
#: names it by a `sub` that is not its user id, and Kratos v26.2.0 reads nothing else.
Provider = Literal["discord"]
PROVIDER_METHODS: Mapping[str, AuthenticationMethod] = MappingProxyType(
    {"discord": "discord_oauth"})

class ProviderAuthority(Protocol):
    """Who speaks with the provider and holds which account signs in whom. A refusal is denied;
    an answer that cannot be had, the provider's included, is unavailable."""

    async def begin(self, provider: str) -> tuple[Outcome, ProviderFlow | None]:
        """A sign-in at `provider`; it names nobody."""
        ...

    async def finish(
        self, provider: str, *, flow_id: str, exchange_code: str, code: str, state: str,
    ) -> tuple[Outcome, str | None]:
        """The token of a new session for whoever holds the account the provider confirmed."""
        ...

    async def accounts_of(self, person_id: str) -> tuple[Outcome, HeldAccounts | None]:
        """The provider accounts that sign this person in."""
        ...

    async def all_accounts(self) -> tuple[Outcome, Mapping[str, ProviderAccounts] | None]:
        """Everybody's, by person; whoever has none is left out."""
        ...

    async def set_accounts(self, person_id: str, accounts: ProviderAccounts) -> Outcome:
        """Make `accounts` the only ones that sign this person in; nothing else of theirs moves."""
        ...
