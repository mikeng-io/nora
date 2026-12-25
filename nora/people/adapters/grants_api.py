"""The `management` operations «grant» and «retract» as they cross: writing one statement, or
taking back what was written, for one subject on one resource."""

from __future__ import annotations

from typing import Annotated, Literal
from uuid import UUID

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from nora.domain.access_contract import ANYONE, MANAGEMENT_ACTIONS, Action, Effect, Identity
from nora.people.adapters.management_reach_api import _ActionName, _EffectName, _Id
from nora.people.app.grant_operations import GRANT, RETRACT, StatementAsked


def _trimmed(value: str) -> str:
    if value != value.strip():
        raise ValueError("an id has no blank at its ends")
    return value


_Named = Annotated[_Id, AfterValidator(_trimmed)]


class _StatementOperation(BaseModel):
    """What both operations name; the actor is always whoever is signed in."""

    model_config = ConfigDict(extra="forbid", strict=True)

    id: UUID
    effect: _EffectName
    subject: Annotated[_Named, Field(description="An identity id, or `anyone`.")]
    actions: Annotated[list[_ActionName], Field(min_length=1, max_length=3, description=(
        "All of speak, view and direct, or all management actions, which need `delegate`."))]
    resource: Annotated[_Named, Field(description="A resource id, as `resources` gives it.")]
    revision: Annotated[str, Field(min_length=1, max_length=64, description=(
        "The `revision` that this subject's statements on this resource showed, or `nothing` "
        "where none was shown. Another one there now refuses the change as `stale_revision`."))]

    @model_validator(mode="after")
    def _one_class(self) -> _StatementOperation:
        management = {Action(name) in MANAGEMENT_ACTIONS for name in self.actions}
        if len(management) != 1:
            raise ValueError("access and management actions are written apart")
        return self


class GrantOperation(_StatementOperation):
    """Writes a statement that allows or denies. Only a subject with a passkey or a second
    factor is given a management action."""

    kind: Literal["grant"]
    their_proofs: Annotated[list[Annotated[str, Field(min_length=1, max_length=256)]] | None,
                            Field(max_length=100, description=(
        "For a subject's first management action: which of the `proofs` that "
        "`subject_proofs_unconfirmed` named they told the caller are theirs. Every other one "
        "is removed first, and the subject is signed out everywhere."))] = None


class RetractOperation(_StatementOperation):
    """Takes back what somebody wrote. What a member list holds stays, and `still` names each
    asked action that something allows even so, not what or where. `confirmed` says again that
    the caller gives up their own last management action there."""

    kind: Literal["retract"]
    confirmed: bool = False


GRANT_MODELS: tuple[tuple[str, type[BaseModel]], ...] = (
    (GRANT, GrantOperation), (RETRACT, RetractOperation),
)


def statement_asked(body: GrantOperation | RetractOperation) -> StatementAsked:
    """The typed request behind one body."""
    return StatementAsked(
        id=body.id, kind=body.kind, effect=Effect(body.effect),
        subject=ANYONE if body.subject == "anyone" else Identity(body.subject),
        actions=frozenset(Action(name) for name in body.actions), resource=body.resource,
        revision=body.revision,
        confirmed=body.confirmed if isinstance(body, RetractOperation) else False,
        their_proofs=(frozenset(body.their_proofs) if isinstance(body, GrantOperation)
                      and body.their_proofs is not None else None),
    )
