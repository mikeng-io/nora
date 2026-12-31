"""The `management` operations `turn_on_feature` and `turn_off_feature`: whoever looks after the
primary unit switches a feature of the web app for everybody (docs/design/web/manage.md)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from nora.app.operator_caller import asker, callers_by
from nora.app.status_api import ByManagement, refused_to_manage
from nora.domain.api import (
    ContractName,
    OperationAnswer,
    OperationOutcome,
    OperationRequest,
    Read,
    ReadOutcome,
    ReadRequest,
    Scope,
    ScopeKind,
)
from nora.infra.sql.features import FeatureChange, FeatureName, SqlFeatures
from nora.web.v1 import OperationKindSpec, OperationRoute
from nora.web.v1.operations import FreshProofCheck

_SOURCE = "management.features"
_SELF = Scope(kind=ScopeKind.SELF)
_ON, _OFF = "turn_on_feature", "turn_off_feature"


class _FeatureOperation(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    id: UUID
    subject: FeatureName


class TurnOnFeatureOperation(_FeatureOperation):
    """Typed request body for `turn_on_feature`: everybody's web app shows it."""

    kind: Literal["turn_on_feature"]


class TurnOffFeatureOperation(_FeatureOperation):
    """Typed request body for `turn_off_feature`: nobody's web app shows it. It hides a page and
    changes nothing of who may read what the page is made of."""

    kind: Literal["turn_off_feature"]


class FeatureOperationItem(BaseModel):
    """One recorded switch of a feature, or the refusal of one whose id is another operation's."""

    id: str
    kind: Literal["turn_on_feature", "turn_off_feature"]
    subject: FeatureName
    outcome: Literal["complete", "rejected"] = "complete"
    reason: Literal["operation_conflict"] | None = None
    recorded_at: datetime | None = None


def _item(change: FeatureChange) -> FeatureOperationItem:
    return FeatureOperationItem.model_validate({
        "id": str(change.id), "kind": _ON if change.turned_on else _OFF,
        "subject": change.feature, "recorded_at": change.changed_at})


def feature_operations_route(
    store: SqlFeatures, *, by_management: ByManagement,
    fresh_proof: FreshProofCheck | None,
) -> OperationRoute:
    """Declare both kinds beside people's on `POST /v1/management/operations`. `by_management`
    says who looks after the primary unit; nobody else has them. Without `fresh_proof` they are
    the operator's."""

    def _answer(
        outcome: OperationOutcome, payload: FeatureOperationItem | None = None,
    ) -> OperationAnswer[FeatureOperationItem]:
        return OperationAnswer(outcome=outcome, payload=payload, observed_at=datetime.now(UTC),
                               source=_SOURCE, scope=_SELF)

    async def _refused_first(
        request: OperationRequest,
    ) -> OperationAnswer[FeatureOperationItem] | None:
        refused = await refused_to_manage(request.caller, by_management)
        return None if refused is None else _answer(refused)

    async def _submit(request: OperationRequest) -> OperationAnswer[FeatureOperationItem]:
        body, person = request.payload, asker(request.caller)
        if not isinstance(body, (TurnOnFeatureOperation, TurnOffFeatureOperation)):
            raise TypeError("unexpected feature payload")
        refused = await refused_to_manage(request.caller, by_management)
        if refused is not None or person is None:
            return _answer(refused or OperationOutcome.DENIED)
        turned_on = body.kind == _ON
        found = await store.change_feature(
            body.id, person_id=person, feature=body.subject, turned_on=turned_on)
        if (found.feature, found.turned_on) != (body.subject, turned_on):
            return _answer(OperationOutcome.REJECTED, FeatureOperationItem(
                id=str(body.id), kind=body.kind, subject=body.subject, outcome="rejected",
                reason="operation_conflict"))
        return _answer(OperationOutcome.COMPLETE, _item(found))

    async def _get(request: ReadRequest) -> Read[FeatureOperationItem]:
        person, found = asker(request.caller), None
        try:
            asked = UUID(request.item_id or "")
        except ValueError:
            asked = None
        if asked is not None and person is not None:
            found = await store.feature_change(asked, person_id=person)
        return Read(outcome=ReadOutcome.NOTHING_FOUND if found is None else ReadOutcome.OK,
                    payload=None if found is None else _item(found),
                    observed_at=datetime.now(UTC), source=_SOURCE, scope=_SELF)

    return OperationRoute(
        contract=ContractName.MANAGEMENT, stable_name="feature_operations",
        callers=callers_by(fresh_proof),
        kinds=tuple(
            OperationKindSpec(
                kind, model, fresh_proof=fresh_proof is not None, refused_first=_refused_first)
            for kind, model in ((_ON, TurnOnFeatureOperation), (_OFF, TurnOffFeatureOperation))),
        result_type=FeatureOperationItem, submit_handler=_submit, get_handler=_get,
        fresh_proof=fresh_proof)
