"""Route declarations for Nora's v1 API."""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Generic, Literal, TypeVar

from pydantic import BaseModel

from nora.domain.api import (
    CallerKind,
    ContractName,
    Page,
    Read,
    ReadRequest,
    SignInStepName,
)

ItemT = TypeVar("ItemT", bound=BaseModel)
ReqT = TypeVar("ReqT", bound=BaseModel)
RespT = TypeVar("RespT", bound=BaseModel)

CONTRACT_PATH = "/v1/contract"

_COLLECTION_RE = re.compile(r"^[a-z][a-z0-9_-]*$")
_STABLE_NAME_RE = re.compile(r"^[a-z][a-z0-9_.-]*$")

ListHandler = Callable[[ReadRequest], Awaitable[Read[Page[ItemT]]]]
ItemHandler = Callable[[ReadRequest], Awaitable[Read[ItemT]]]


@dataclass(frozen=True)
class SignInStepResult:
    """Typed outcome of one unauthenticated sign-in step handler."""

    status: Literal[200, 202, 401, 503]
    payload: BaseModel | None = None
    session_token: str | None = field(default=None, repr=False)
    session_expires_at: datetime | None = None

    def __post_init__(self) -> None:
        if self.status in (200, 202):
            if self.payload is None:
                raise ValueError(f"status {self.status} requires a response payload")
        else:
            if self.payload is not None:
                raise ValueError(f"status {self.status} must not carry a response payload")
            if self.session_token is not None or self.session_expires_at is not None:
                raise ValueError(f"status {self.status} must not set a session cookie")
        if (self.session_token is None) != (self.session_expires_at is None):
            raise ValueError("session_token and session_expires_at must be set together")
        if self.session_expires_at is not None and (
            self.session_expires_at.tzinfo is None
            or self.session_expires_at.utcoffset() is None
        ):
            raise ValueError("session_expires_at must be timezone-aware")


SignInHandler = Callable[[ReqT], Awaitable[SignInStepResult]]


@dataclass(frozen=True)
class SignInStep(Generic[ReqT, RespT]):
    """One declared unauthenticated sign-in step, apart from the contracts."""

    step: SignInStepName
    request_type: type[ReqT]
    response_type: type[RespT]
    success_status: Literal[200, 202]
    handler: SignInHandler[ReqT]
    sets_session_cookie: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.step, SignInStepName):
            raise ValueError(f"unknown sign-in step: {self.step!r}")
        if not (isinstance(self.request_type, type) and issubclass(self.request_type, BaseModel)):
            raise TypeError("SignInStep.request_type must be a Pydantic BaseModel subclass")
        if not (isinstance(self.response_type, type) and issubclass(self.response_type, BaseModel)):
            raise TypeError("SignInStep.response_type must be a Pydantic BaseModel subclass")
        if self.success_status not in (200, 202):
            raise ValueError(f"unsupported sign-in success status: {self.success_status!r}")
        if not callable(self.handler):
            raise TypeError("SignInStep.handler must be callable")

    @property
    def path(self) -> str:
        """Canonical sign-in step path."""
        return f"/v1/sign-in/{self.step.value}"


@dataclass(frozen=True)
class CollectionRoute(Generic[ItemT]):
    """One declared collection route; paths and OpenAPI entries derive from this alone."""

    contract: ContractName
    collection: str
    stable_name: str
    item_type: type[ItemT]
    callers: frozenset[CallerKind]
    list_handler: ListHandler[ItemT]
    item_handler: ItemHandler[ItemT] | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.contract, ContractName):
            raise ValueError(f"unknown contract: {self.contract!r}")
        if not _COLLECTION_RE.fullmatch(self.collection):
            raise ValueError(f"invalid collection name: {self.collection!r}")
        if not _STABLE_NAME_RE.fullmatch(self.stable_name):
            raise ValueError(f"invalid stable name: {self.stable_name!r}")
        if not (isinstance(self.item_type, type) and issubclass(self.item_type, BaseModel)):
            raise TypeError("CollectionRoute.item_type must be a Pydantic BaseModel subclass")
        if not isinstance(self.callers, frozenset) or any(
            not isinstance(caller, CallerKind) for caller in self.callers
        ):
            raise TypeError("CollectionRoute.callers must be a frozenset of CallerKind")
        if not callable(self.list_handler):
            raise TypeError("CollectionRoute.list_handler must be callable")
        if self.item_handler is not None and not callable(self.item_handler):
            raise TypeError("CollectionRoute.item_handler must be callable when set")

    @property
    def list_path(self) -> str:
        """Canonical collection path built from contract and collection."""
        return f"/v1/{self.contract.value}/{self.collection}"

    @property
    def item_path(self) -> str | None:
        """Canonical one-item path template, or None when no one-item handler exists."""
        if self.item_handler is None:
            return None
        return f"/v1/{self.contract.value}/{self.collection}/{{id}}"
