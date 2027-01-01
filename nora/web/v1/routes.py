"""Route declarations for Nora's v1 API."""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Generic, Literal, TypeVar

from pydantic import BaseModel

from nora.domain.api import (
    LARGEST_PAGE_LIMIT,
    MAX_PAGE_LIMIT,
    Caller,
    CallerKind,
    ContractName,
    MissingProof,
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
STABLE_NAME_RE = re.compile(r"^[a-z][a-z0-9_.-]*$")
_PARAM_RE = re.compile(r"^[a-z][a-z0-9_]*$")
_PAGING_FIELDS = frozenset({"cursor", "limit"})
_SENTENCE_RE = re.compile(r"[A-Z][^.\n]{8,118}\.")

RecordRead = Callable[[str, str, str], None]
TraceId = Callable[[], str | None]
ListHandler = Callable[[ReadRequest], Awaitable[Read[Page[ItemT]]]]
ItemHandler = Callable[[ReadRequest], Awaitable[Read[ItemT]]]


def _validate_model_type(value: Any, *, field_name: str) -> None:
    if not (isinstance(value, type) and issubclass(value, BaseModel)):
        raise TypeError(f"{field_name} must be a Pydantic BaseModel subclass")


def check_summary(summary: str, *, of: str) -> None:
    """Refuse a route that does not say in one plain sentence what it gives or does."""
    if not isinstance(summary, str) or not _SENTENCE_RE.fullmatch(summary):
        raise ValueError(f"{of} needs a summary: one sentence of at most 120 characters")


def _one_of(collection: str, item_name: str | None) -> str:
    """What one item is called: the collection's own word without its plural, unless named."""
    return item_name or collection.replace("-", " ").removesuffix("s")


def _check_reserved_fields(
    model: type[BaseModel], *, reserved: frozenset[str], context: str,
) -> None:
    overlap = reserved & set(model.model_fields)
    if overlap:
        names = ", ".join(sorted(overlap))
        raise ValueError(f"{context} must not declare reserved field(s): {names}")


@dataclass(frozen=True)
class SignInStepResult:
    """Typed outcome of one sign-in step handler. Refused is 401 before anyone is signed in, and
    403 to another site's server or after, where `needs` says which fresh proof is missing. A step
    with `one_first` is 403 for what was shown alone, and 409 where somebody else was first."""

    status: Literal[200, 202, 401, 403, 409, 503]
    payload: BaseModel | None = None
    session_token: str | None = field(default=None, repr=False)
    session_expires_at: datetime | None = None
    needs: MissingProof | None = None

    def __post_init__(self) -> None:
        if self.needs is not None and self.status != 403:
            raise ValueError("only a refusal needs fresh proof")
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
SessionStepHandler = Callable[[ReqT, Caller], Awaitable[SignInStepResult]]


@dataclass(frozen=True)
class SignInStep(Generic[ReqT, RespT]):
    """One declared sign-in step, apart from the contracts. It runs before anyone is known,
    unless it `needs_session`: then the browser's session names its caller."""

    step: SignInStepName
    request_type: type[ReqT]
    response_type: type[RespT]
    success_status: Literal[200, 202]
    handler: SignInHandler[ReqT] | SessionStepHandler[ReqT]
    sets_session_cookie: bool = False
    needs_session: bool = False
    #: Asked by another site's own server, so a request that names an origin is refused.
    from_server: bool = False
    #: Of two people at once it lets one in, and tells the other so.
    one_first: bool = False
    #: What the step does, in one sentence of the contract document.
    summary: str = field(kw_only=True)

    def __post_init__(self) -> None:
        check_summary(self.summary, of=f"sign-in step {self.step!r}")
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
        if self.from_server and (self.needs_session or self.sets_session_cookie):
            raise ValueError("a server has no browser's session")

    @property
    def path(self) -> str:
        """Canonical sign-in step path."""
        return f"/v1/sign-in/{self.step.value}"


@dataclass(frozen=True)
class SubCollectionRoute(Generic[ItemT]):
    """One sub-collection below a collection item (`.../{id}/{sub}` and `.../{sub}/{n}`)."""

    name: str
    stable_name: str
    item_type: type[ItemT]
    list_handler: ListHandler[ItemT]
    item_handler: ItemHandler[Any] | None = None
    detail_type: type[BaseModel] | None = None
    query_type: type[BaseModel] | None = None
    paged: bool = False
    item_param: str = "sub_id"
    #: Whether its pages say which time they speak for (`Page.covers`).
    covers: bool = False
    #: What one of them is called, where it is not `name` without its plural.
    item_name: str | None = None
    #: Who may read it; its collection's callers without this, and never an MCP client then.
    callers: frozenset[CallerKind] | None = None

    def __post_init__(self) -> None:
        if not _COLLECTION_RE.fullmatch(self.name):
            raise ValueError(f"invalid sub-collection name: {self.name!r}")
        if not STABLE_NAME_RE.fullmatch(self.stable_name):
            raise ValueError(f"invalid stable name: {self.stable_name!r}")
        if not _PARAM_RE.fullmatch(self.item_param) or self.item_param == "id":
            raise ValueError(f"invalid sub-collection item_param: {self.item_param!r}")
        _validate_model_type(self.item_type, field_name="SubCollectionRoute.item_type")
        if self.detail_type is not None:
            _validate_model_type(self.detail_type, field_name="SubCollectionRoute.detail_type")
        if self.query_type is not None:
            _validate_model_type(self.query_type, field_name="SubCollectionRoute.query_type")
            if self.paged:
                _check_reserved_fields(
                    self.query_type,
                    reserved=_PAGING_FIELDS,
                    context="SubCollectionRoute.query_type",
                )
        if not callable(self.list_handler):
            raise TypeError("SubCollectionRoute.list_handler must be callable")
        if self.item_handler is not None and not callable(self.item_handler):
            raise TypeError("SubCollectionRoute.item_handler must be callable when set")

    @property
    def effective_detail_type(self) -> type[BaseModel]:
        """Pydantic model used to validate and describe one sub-collection item."""
        return self.detail_type if self.detail_type is not None else self.item_type

    @property
    def one(self) -> str:
        """What one item is called in a sentence."""
        return _one_of(self.name, self.item_name)


@dataclass(frozen=True)
class CollectionRoute(Generic[ItemT]):
    """One declared collection route; paths and OpenAPI entries derive from this alone."""

    contract: ContractName
    collection: str
    stable_name: str
    item_type: type[ItemT]
    callers: frozenset[CallerKind]
    #: None for a collection that is only asked for by a query, such as one whose filter is a
    #: platform's own word, which no path may hold.
    list_handler: ListHandler[ItemT] | None = None
    item_handler: ItemHandler[Any] | None = None
    detail_type: type[BaseModel] | None = None
    query_type: type[BaseModel] | None = None
    paged: bool = False
    query_body_type: type[BaseModel] | None = None
    query_handler: ListHandler[Any] | None = None
    #: What a query gives, where that says more of an item than a list does. Its pages then name the
    #: bounds they stopped at (`Page.limits`).
    found_type: type[BaseModel] | None = None
    sub_collection: SubCollectionRoute[Any] | None = None
    #: The largest page a caller may ask of this collection: 50 unless the route says more.
    max_limit: int = MAX_PAGE_LIMIT
    #: What a caller should know to read the list, said in the contract document.
    description: str | None = None
    #: What the list gives, in one sentence of the contract document. What is said of one item, a
    #: query and a sub-collection follows from the names.
    summary: str = field(kw_only=True)
    #: What one of them is called, where it is not `collection` without its plural.
    item_name: str | None = None

    def __post_init__(self) -> None:
        check_summary(self.summary, of=f"route {self.stable_name!r}")
        if isinstance(self.max_limit, bool) or not isinstance(self.max_limit, int) or not (
            MAX_PAGE_LIMIT <= self.max_limit <= LARGEST_PAGE_LIMIT
        ):
            raise ValueError(f"invalid max_limit: {self.max_limit!r}")
        if not isinstance(self.contract, ContractName):
            raise ValueError(f"unknown contract: {self.contract!r}")
        if not _COLLECTION_RE.fullmatch(self.collection):
            raise ValueError(f"invalid collection name: {self.collection!r}")
        if not STABLE_NAME_RE.fullmatch(self.stable_name):
            raise ValueError(f"invalid stable name: {self.stable_name!r}")
        _validate_model_type(self.item_type, field_name="CollectionRoute.item_type")
        if self.detail_type is not None:
            _validate_model_type(self.detail_type, field_name="CollectionRoute.detail_type")
        if self.query_type is not None:
            _validate_model_type(self.query_type, field_name="CollectionRoute.query_type")
            if self.paged:
                _check_reserved_fields(
                    self.query_type,
                    reserved=_PAGING_FIELDS,
                    context="CollectionRoute.query_type",
                )
        if (self.query_body_type is None) != (self.query_handler is None):
            raise ValueError("query_body_type and query_handler must be set together")
        if self.query_body_type is not None:
            _validate_model_type(
                self.query_body_type, field_name="CollectionRoute.query_body_type",
            )
            reserved = (
                frozenset({"collection"}) | _PAGING_FIELDS
                if self.paged
                else frozenset({"collection"})
            )
            _check_reserved_fields(
                self.query_body_type,
                reserved=reserved,
                context="CollectionRoute.query_body_type",
            )
        if self.found_type is not None:
            _validate_model_type(self.found_type, field_name="CollectionRoute.found_type")
            if self.query_handler is None:
                raise ValueError("CollectionRoute.found_type requires query_handler")
        if self.query_handler is not None and not callable(self.query_handler):
            raise TypeError("CollectionRoute.query_handler must be callable when set")
        if not isinstance(self.callers, frozenset) or any(
            not isinstance(caller, CallerKind) for caller in self.callers
        ):
            raise TypeError("CollectionRoute.callers must be a frozenset of CallerKind")
        if self.list_handler is None:
            if self.query_handler is None or self.query_type is not None:
                raise ValueError("a CollectionRoute without a list_handler is a query's alone")
        elif not callable(self.list_handler):
            raise TypeError("CollectionRoute.list_handler must be callable")
        if self.item_handler is not None and not callable(self.item_handler):
            raise TypeError("CollectionRoute.item_handler must be callable when set")
        if self.sub_collection is not None:
            if not isinstance(self.sub_collection, SubCollectionRoute):
                raise TypeError("CollectionRoute.sub_collection must be a SubCollectionRoute")
            if self.item_handler is None:
                raise ValueError("CollectionRoute.sub_collection requires item_handler")

    @property
    def effective_detail_type(self) -> type[BaseModel]:
        """Pydantic model used to validate and describe one item."""
        return self.detail_type if self.detail_type is not None else self.item_type

    @property
    def one(self) -> str:
        """What one item is called in a sentence."""
        return _one_of(self.collection, self.item_name)

    @property
    def sub_callers(self) -> frozenset[CallerKind]:
        """Who may read what lies below an item. To an MCP client it is closed unless it says so."""
        sub = self.sub_collection
        own = None if sub is None else sub.callers
        return self.callers - {CallerKind.MCP} if own is None else own & self.callers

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

    @property
    def query_path(self) -> str | None:
        """Canonical `POST /v1/{contract}/queries` path when this collection supports queries."""
        if self.query_handler is None:
            return None
        return f"/v1/{self.contract.value}/queries"

    @property
    def sub_list_path(self) -> str | None:
        """Canonical sub-collection list path template, or None when absent."""
        if self.sub_collection is None:
            return None
        return f"/v1/{self.contract.value}/{self.collection}/{{id}}/{self.sub_collection.name}"

    @property
    def sub_item_path(self) -> str | None:
        """Canonical sub-collection one-item path template, or None when absent."""
        if self.sub_collection is None or self.sub_collection.item_handler is None:
            return None
        return (
            f"/v1/{self.contract.value}/{self.collection}/{{id}}/"
            f"{self.sub_collection.name}/{{{self.sub_collection.item_param}}}"
        )
