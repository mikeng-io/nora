"""What an instance is connected to outside (docs/design/system/connections.md): the services the
release knows, how a connection stands and what can be done with one."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Literal, get_args

ServiceUse = Literal["chat", "models", "search", "maps", "positions"]
#: How it is made: something is pasted, a phone scans a code, somebody signs in at the provider, or
#: it is done at the host.
Way = Literal["paste", "scan", "sign_in", "host"]
Standing = Literal["not_set_up", "waiting", "connecting", "connected", "not_working", "needs_you",
                   "paused", "unwatched", "unknown"]
Offer = Literal["connect", "replace", "pause", "resume", "disconnect", "relink"]

GIVE, ACCEPT, LEAVE = "give_credential", "accept_account", "leave_connecting"
PAUSE, RESUME, END = "pause_connection", "resume_connection", "disconnect"
CONNECTION_KINDS = (GIVE, ACCEPT, LEAVE, PAUSE, RESUME, END)

#: Where one that is being made has come to.
TryState = Literal["asked", "trying", "answered"]
#: Why nothing was changed. `turned_away`: the service does not take it. `waiting`: another one is
#: being tried. `lapsed`: nobody went on. `not_allowed`: a first account takes every management
#: action. `at_host`: the host's file holds it. `not_offered`: this Nora can't do it there.
ConnectionRefusal = Literal[
    "turned_away", "other_account", "no_answer", "waiting", "lapsed", "left", "failed",
    "stale_revision", "not_allowed", "at_host", "not_connected", "not_offered",
    "no_such_attempt"]
CONNECTION_REFUSALS: tuple[ConnectionRefusal, ...] = get_args(ConnectionRefusal)

#: The key as it is, or what tells the one that holds at the moment of a call.
OutsideKey = str | Callable[[], Awaitable[str]]


def model_service(provider: str) -> str:
    """The service of a model provider, by its name in the settings; empty for the plain one."""
    return f"models.{provider}" if provider else "models"


class NoOutsideKeyError(Exception):
    """The service has no key at the moment: none was given, or it is paused."""


async def key_now(key: OutsideKey) -> str:
    """The key to use for this one call. Raises `NoOutsideKeyError` while there is none."""
    return key if isinstance(key, str) else await key()


@dataclass(frozen=True)
class KnownService:
    """One outside service. `asks` are the names its credentials are kept under; `part` is the
    health part that tells of it. `connects`: this Nora can use what is given for it here.
    `relinks`: a phone is linked here, her first one or the one she had before."""

    id: str
    use: ServiceUse
    name: str
    way: Way
    asks: tuple[str, ...] = ()
    part: str | None = None
    #: The variables of the host that hold its key.
    host_keys: tuple[str, ...] = ()
    #: Whether the settings have her use it now.
    enabled: bool = False
    connects: bool = False
    relinks: bool = False

    @property
    def names_account(self) -> bool:
        """Whether it says whose account a credential is, which then stays the one it was."""
        return self.use == "chat"


@dataclass(frozen=True)
class OutsideAccount:
    """Whose account it is by the service's own unchanging id, and what people know it by."""

    key: str
    name: str | None
