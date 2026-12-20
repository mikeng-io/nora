"""Route declarations for Nora's v1 API."""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Generic, TypeVar

from pydantic import BaseModel

from nora.domain.api import CallerKind, ContractName, Page, Read, ReadRequest

ItemT = TypeVar("ItemT", bound=BaseModel)

CONTRACT_PATH = "/v1/contract"

_COLLECTION_RE = re.compile(r"^[a-z][a-z0-9_-]*$")
_STABLE_NAME_RE = re.compile(r"^[a-z][a-z0-9_.-]*$")

ListHandler = Callable[[ReadRequest], Awaitable[Read[Page[ItemT]]]]
ItemHandler = Callable[[ReadRequest], Awaitable[Read[ItemT]]]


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
