"""`management` `prices` and the operations `set_price` and `unset_price`: what the models Nora used
cost, for whoever may manage settings (docs/design/web/control-panel.md «What she did and used»).

The door carries a change out itself: no start and no credential depends on a price."""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints

from nora.app.operator_caller import PEOPLE_ALONE, asker, callers_by, who_did
from nora.app.status_api import ByManagement, managed_read, refused_to_manage
from nora.domain.api import (
    CallerKind,
    ContractName,
    OperationAnswer,
    OperationOutcome,
    OperationRequest,
    Page,
    Read,
    ReadOutcome,
    ReadRequest,
    Scope,
    ScopeKind,
)
from nora.domain.managed import OperationConflictError
from nora.domain.usage import told_model
from nora.infra.list_prices import Price
from nora.infra.sql.prices import (
    SET,
    UNSET,
    ModelPrices,
    OwnPrice,
    PriceOperation,
    SqlPrices,
    When,
    plain,
)
from nora.web.v1 import CollectionRoute, OperationKindSpec, OperationRoute, PersonRef
from nora.web.v1.operations import FreshProofCheck

log = logging.getLogger("nora.app.prices_api")

_SOURCE = "management.prices"
_SELF = Scope(kind=ScopeKind.SELF)

#: The names people go by, for those who have one.
PersonNames = Callable[[frozenset[str]], Awaitable[Mapping[str, str]]]


def _model_name(text: str) -> str:
    if not told_model(text) or text != text.strip():
        raise ValueError("a model's name is short and can be printed")
    return text


_Model = Annotated[str, StringConstraints(min_length=1, max_length=128),
                   AfterValidator(_model_name)]
_Amount = Annotated[str, StringConstraints(pattern=r"^[0-9]{1,9}(\.[0-9]{1,12})?$", max_length=22)]
_Currency = Annotated[str, StringConstraints(pattern=r"^[A-Z]{3}$", max_length=3)]


class Rates(BaseModel):
    """What a million tokens cost, as decimal numbers."""

    model_config = ConfigDict(extra="forbid", strict=True)

    currency: _Currency = Field(description="Its three-letter code.")
    input: _Amount
    cached: _Amount = Field(description="Of those of the input that are read from a cache.")
    output: _Amount

    @classmethod
    def of(cls, price: Price) -> Rates:
        # Not checked again: a maker or the host may have named a longer number.
        return cls.model_construct(
            currency=price.currency, input=plain(price.input), cached=plain(price.cached),
            output=plain(price.output))


class OwnPriceItem(BaseModel):
    """One price that was set here."""

    price: Rates
    since: datetime | None = Field(
        description="From when it counts, until the next one. Null: for every recorded call.")
    set_at: datetime | None = Field(description="Null where nobody recorded it.")
    set_by: PersonRef | None = Field(description="Null where it was done at the host.")


class PriceItem(BaseModel):
    """What one model costs."""

    id: str = Field(description="The model by the name `usage` tells it under.")
    price: Rates | None = Field(description="What holds now. Null: it is not priced.")
    list_price: bool | None = Field(
        description="Whether that is its maker's list price, and not one that was set here. Null "
        "where it has none.")
    listed: Rates | None = Field(
        description="Its maker's list price, as this Nora knows it, which holds where none is set.")
    own: list[OwnPriceItem] = Field(
        description="What was set here, the latest first: one can count from later than now.")
    set_as: str = Field(
        description="The name that what is set stands under. Another one than `id` where one model "
        "answered by two names, such as with a date: a change of one is then one of both.")
    revision: str = Field(description="Another one once anything of `own` changed.")


class SetPriceOperation(BaseModel):
    """Typed request body for `set_price`: what a model costs here, whatever its maker lists. All
    of it zero is for a plan that is paid by the month. `revision` is that of the price the asker
    saw; another one now refuses it."""

    model_config = ConfigDict(extra="forbid", strict=True)

    id: UUID
    kind: Literal["set_price"]
    subject: _Model
    price: Rates
    applies: Literal["from_now", "every_call"] = Field(
        description="`from_now`: calls of before keep the price they had, and what was set for "
        "later is taken back. `every_call`: also those recorded before, and it takes the place "
        "of all that was set.")
    revision: str = Field(max_length=64)


class UnsetPriceOperation(BaseModel):
    """Typed request body for `unset_price`: takes back all that was set for a model, for calls of
    before as well, so that its list price holds."""

    model_config = ConfigDict(extra="forbid", strict=True)

    id: UUID
    kind: Literal["unset_price"]
    subject: _Model
    revision: str = Field(max_length=64)


class PriceOperationItem(BaseModel):
    """One recorded change of a price, or why there was none."""

    id: str
    kind: Literal["set_price", "unset_price"]
    subject: str
    outcome: Literal["complete", "rejected"]
    reason: Literal["stale_revision", "no_such_price", "operation_conflict"] | None = Field(
        default=None, description="Why nothing was changed. `stale_revision`: it was changed "
        "since. `no_such_price`: nothing was set that could be taken back.")
    revision: str | None = Field(
        default=None, description="With `stale_revision`, the one now, also when it is sent again. "
        "Null where the operation is read back.")
    recorded_at: datetime | None = None


@dataclass(frozen=True)
class DoorPrices:
    """The prices, and the names of who set them."""

    store: SqlPrices
    names: PersonNames

    async def price_list(self) -> Page[PriceItem]:
        found = await self.store.model_prices()
        people = await who_did((own.by for one in found for own in one.own), self.names)
        return Page(items=tuple(_item(one, people) for one in found), order="id")


def _item(one: ModelPrices, people: Mapping[str | None, PersonRef]) -> PriceItem:
    def ours(own: OwnPrice) -> OwnPriceItem:
        return OwnPriceItem.model_construct(
            price=Rates.of(own.price), since=own.since, set_at=own.at, set_by=people.get(own.by))

    return PriceItem.model_construct(
        id=one.model, price=None if one.now is None else Rates.of(one.now),
        list_price=None if one.now is None else one.listed_holds,
        listed=None if one.listed is None else Rates.of(one.listed),
        own=[ours(own) for own in one.own], set_as=one.set_as, revision=one.revision)


def _operation_id(person: str, id_: UUID) -> str:
    """The person's own id for it, told apart from everybody else's and naming nobody."""
    return "price:" + hashlib.sha256(f"{person}\n{id_}".encode()).hexdigest()


def _became(id_: UUID, done: PriceOperation) -> PriceOperationItem:
    return PriceOperationItem.model_validate({
        "id": str(id_), "kind": done.kind, "subject": done.model,
        "outcome": "complete" if done.refused is None else "rejected", "reason": done.refused,
        "revision": done.revision, "recorded_at": done.at})


def prices_route(
    reads: DoorPrices, *, by_management: ByManagement,
    callers: frozenset[CallerKind] = PEOPLE_ALONE,
) -> CollectionRoute[PriceItem]:
    """Declare the read. `by_management` says who may manage settings; anybody else is answered as
    if there were none."""

    async def _list(request: ReadRequest) -> Read[Page[PriceItem]]:
        return await managed_read(request, _SOURCE, reads.price_list, by_management=by_management,
                                  clock=lambda: datetime.now(UTC), log=log)

    return CollectionRoute(
        contract=ContractName.MANAGEMENT, collection="prices", stable_name="prices",
        summary="List what the models Nora used cost.", item_type=PriceItem,
        callers=callers, list_handler=_list,
        description="Each model that answered in a unit, and each that a price was set for, with "
        "its maker's list price, what was set here and since when; for whoever may manage "
        "settings, and nothing found for anybody else. A model that no unit used, but "
        "a private room or the trial of a key, is not told, and one that is only listed is not "
        "there: a price can be set for either.",
    )


def price_operations_route(
    reads: DoorPrices, *, by_management: ByManagement,
    fresh_proof: FreshProofCheck | None,
) -> OperationRoute:
    """Declare both kinds beside people's on `POST /v1/management/operations`; without
    `fresh_proof` they are the operator's."""

    def _answer(
        outcome: OperationOutcome, payload: PriceOperationItem | None = None,
    ) -> OperationAnswer[PriceOperationItem]:
        return OperationAnswer(outcome=outcome, payload=payload, observed_at=datetime.now(UTC),
                               source=_SOURCE, scope=_SELF)

    async def _refused_first(
        request: OperationRequest,
    ) -> OperationAnswer[PriceOperationItem] | None:
        refused = await refused_to_manage(request.caller, by_management)
        return None if refused is None else _answer(refused)

    async def _submit(request: OperationRequest) -> OperationAnswer[PriceOperationItem]:
        body, person = request.payload, asker(request.caller)
        if not isinstance(body, (SetPriceOperation, UnsetPriceOperation)):
            raise TypeError("unexpected price payload")
        refused = await refused_to_manage(request.caller, by_management)
        if refused is not None or person is None:
            return _answer(refused or OperationOutcome.DENIED)
        price: Price | None = None
        since: When = "now"
        if isinstance(body, SetPriceOperation):
            rates = body.price
            price = Price(body.subject, rates.currency, Decimal(rates.input),
                          Decimal(rates.cached), Decimal(rates.output))
            since = "ever" if body.applies == "every_call" else "now"
        try:
            done = await reads.store.change_price(
                body.subject, price, since=since, seen=body.revision,
                operation_id=_operation_id(person, body.id), actor=person)
        except OperationConflictError:
            return _answer(OperationOutcome.REJECTED, PriceOperationItem(
                id=str(body.id), kind=body.kind, subject=body.subject, outcome="rejected",
                reason="operation_conflict"))
        item = _became(body.id, done)
        return _answer(OperationOutcome(item.outcome), item)

    async def _get(request: ReadRequest) -> Read[PriceOperationItem]:
        person, item = asker(request.caller), None
        try:
            asked = UUID(request.item_id or "")
        except ValueError:
            asked = None
        if asked is not None and person is not None:
            done = await reads.store.price_operation(_operation_id(person, asked))
            item = None if done is None else _became(asked, done)
        return Read(outcome=ReadOutcome.NOTHING_FOUND if item is None else ReadOutcome.OK,
                    payload=item, observed_at=datetime.now(UTC), source=_SOURCE, scope=_SELF)

    kinds: tuple[tuple[str, type[Any]], ...] = (
        (SET, SetPriceOperation), (UNSET, UnsetPriceOperation))
    return OperationRoute(
        contract=ContractName.MANAGEMENT, stable_name="price_operations",
        callers=callers_by(fresh_proof),
        kinds=tuple(OperationKindSpec(
            kind, model, fresh_proof=fresh_proof is not None, refused_first=_refused_first)
            for kind, model in kinds),
        result_type=PriceOperationItem, submit_handler=_submit, get_handler=_get,
        fresh_proof=fresh_proof)
