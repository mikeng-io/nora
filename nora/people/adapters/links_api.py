"""Route declaration for the `management` `links` collection: the caller's own open link
requests, each visible to the holders of its two accounts and to nobody else."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Annotated, Literal

from pydantic import BaseModel, Field

from nora.domain.api import (
    CallerKind,
    ContractName,
    Page,
    Read,
    ReadOutcome,
    ReadRequest,
    Scope,
    ScopeKind,
)
from nora.people.app.portal_links import PortalLinks
from nora.people.domain.links import LinkRole, OwnLink, OwnLinkSide
from nora.web.v1 import CollectionRoute

_SELF_SCOPE = Scope(kind=ScopeKind.SELF)
_SOURCE = "people.links"


class LinkSideItem(BaseModel):
    """One account of a link request, whoever's it is: no identifier."""

    platform: str
    label: Annotated[str | None, Field(description=(
        "The account's label; for a phone without one, its last four digits."))] = None
    yours: bool
    approved: bool


class LinkEffectItem(BaseModel):
    """What the link does once both sides have approved, as each side is told it."""

    survivor: Annotated[LinkRole, Field(description=(
        "The side whose identity stays. The other's accounts move to it, and history keeps "
        "its authors."))]
    joins_access: Annotated[bool, Field(
        description="One identity holds whatever either may do; a denial of either stays.")] = True
    joins_private_conversation: Annotated[bool, Field(description=(
        "One private conversation with Nora, which every account of both can ask about."))] = True
    ends_other_sign_ins: Annotated[bool, Field(description=(
        "The sessions, passkeys and second factors of the identity that does not stay "
        "end."))] = True


class LinkItem(BaseModel):
    """One open link request. `asked` is the account the code was made for, `brought` the one
    that brought it. An operation on the request names the `revision` it was decided on."""

    id: str
    revision: str
    state: Annotated[Literal["open", "finishing"], Field(description=(
        "`finishing`: both approved and the link is being carried out; nothing is left to "
        "decide."))]
    asked: LinkSideItem
    brought: LinkSideItem
    effect: LinkEffectItem
    survivors: Annotated[tuple[LinkRole, ...], Field(description=(
        "The sides this session may name in `choose_survivor`: one where only that one may "
        "stay, none where it may not choose."))]
    opened_at: datetime
    until: Annotated[datetime, Field(
        description="An open request lapses then, and its approvals with it.")]


def _side(side: OwnLinkSide) -> LinkSideItem:
    return LinkSideItem(
        platform=side.account.platform, label=side.account.label,
        yours=side.yours, approved=side.approved)


def _item(link: OwnLink) -> LinkItem:
    return LinkItem(
        id=link.id, revision=link.revision, state="finishing" if link.finishing else "open",
        asked=_side(link.asked), brought=_side(link.brought),
        effect=LinkEffectItem(survivor=link.survivor), survivors=link.survivors,
        opened_at=link.opened_at, until=link.until)


def _now_utc() -> datetime:
    return datetime.now(UTC)


def links_route(
    *, links: PortalLinks, clock: Callable[[], datetime] = _now_utc,
) -> CollectionRoute[LinkItem]:
    """Declare the `management` `links` collection and one-item read route for a person."""

    async def _list(request: ReadRequest) -> Read[Page[LinkItem]]:
        observed_at = clock()
        found = await links.open_links(request.caller)
        if found is None:
            return Read(
                outcome=ReadOutcome.UNAVAILABLE, payload=None, observed_at=observed_at,
                source=_SOURCE, scope=_SELF_SCOPE, failed_sources=(_SOURCE,), complete=False)
        return Read(
            outcome=ReadOutcome.OK,
            payload=Page(items=tuple(_item(link) for link in found), order="opened_at,id",
                         next_cursor=None, complete=True),
            observed_at=observed_at, source=_SOURCE, scope=_SELF_SCOPE)

    async def _get(request: ReadRequest) -> Read[LinkItem]:
        observed_at = clock()
        found = await links.open_links(request.caller)
        if found is None:
            return Read(
                outcome=ReadOutcome.UNAVAILABLE, payload=None, observed_at=observed_at,
                source=_SOURCE, scope=_SELF_SCOPE, failed_sources=(_SOURCE,), complete=False)
        matched = next((link for link in found if link.id == request.item_id), None)
        return Read(
            outcome=ReadOutcome.NOTHING_FOUND if matched is None else ReadOutcome.OK,
            payload=None if matched is None else _item(matched),
            observed_at=observed_at, source=_SOURCE, scope=_SELF_SCOPE)

    return CollectionRoute(
        contract=ContractName.MANAGEMENT, collection="links", stable_name="links",
        item_type=LinkItem, callers=frozenset({CallerKind.PERSON}),
        list_handler=_list, item_handler=_get)
