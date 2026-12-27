"""How a credential is tried at its service before it counts (docs/design/system/connections.md):
by the call Nora makes there anyway, in its smallest form. Nothing of an answer is logged or
raised, for a service may quote the key in it."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from nora.domain.connections import OutsideAccount
from nora.domain.credentials import SecretValue

if TYPE_CHECKING:
    from nora.config import Config

TrialEnd = Literal["works", "turned_away", "no_answer", "failed"]


@dataclass(frozen=True)
class Tried:
    """`account` where the service says whose it is."""

    end: TrialEnd
    account: OutsideAccount | None = None


Trial = Callable[[SecretValue], Awaitable[Tried]]


def trials(cfg: Config) -> Mapping[str, Trial]:
    """How each service that can be connected here is asked."""
    return {}
