"""The operator at the host as a caller of `management` on the private door: whose operations theirs
are, what they hold there, and how an answer names them (docs/design/api/callers.md)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable, Mapping
from typing import Any

from nora.domain.api import Caller, CallerKind
from nora.domain.managed import OPERATOR_ACTOR, Outcome, complete
from nora.web.v1 import PersonRef
from nora.web.v1.operations import FreshProofCheck

PEOPLE_ALONE = frozenset({CallerKind.PERSON})
OPERATOR_ALONE = frozenset({CallerKind.OPERATOR})


def callers_by(fresh_proof: FreshProofCheck | None) -> frozenset[CallerKind]:
    """Who may ask for a change: people where a fresh proof is asked for, and without that check
    the operator alone, so that no door can offer people a change that asks them for none."""
    return OPERATOR_ALONE if fresh_proof is None else PEOPLE_ALONE


def asker(caller: Caller) -> str | None:
    """Whom an operation of `caller` is recorded for; None for a service, which asks for none."""
    return OPERATOR_ACTOR if caller.kind is CallerKind.OPERATOR else caller.person_id


def operator_holds(held: Any) -> Callable[..., Awaitable[tuple[Outcome, Any]]]:
    """In the place of `read_by_management` on the private door: the operator holds `held`, and
    nobody else anything. Their credential is no statement that could be taken back meanwhile."""

    async def _asked(
        caller: Caller, read: Callable[[Any], Awaitable[Any]],
    ) -> tuple[Outcome, Any]:
        return complete(), await read(held if caller.kind is CallerKind.OPERATOR else None)

    return _asked


async def who_did(
    ids: Iterable[str | None],
    names: Callable[[frozenset[str]], Awaitable[Mapping[str, str]]],
) -> dict[str | None, PersonRef]:
    """Each person among `ids`. The operator is not there: what they did was done at the host, and
    an answer tells that by naming nobody."""
    asked = frozenset(one for one in ids if one is not None and one != OPERATOR_ACTOR)
    known = await names(asked)
    return {one: PersonRef(id=one, name=known.get(one)) for one in asked}
