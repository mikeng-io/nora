"""Linking and unlinking a signed-in person's own accounts through Nora's API."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal
from uuid import UUID

from nora.domain.api import Caller, OperationAnswer
from nora.people.app.session_operations import ManagementOperation
from nora.people.domain.links import LinkRole, OwnLink

CREATE_LINK_CODE = "create_link_code"
BRING_LINK_CODE = "bring_link_code"
APPROVE_LINK = "approve_link"
REFUSE_LINK = "refuse_link"
CHOOSE_LINK_SURVIVOR = "choose_link_survivor"
UNLINK_ACCOUNT = "unlink_account"
LINK_KINDS = frozenset({CREATE_LINK_CODE, BRING_LINK_CODE, APPROVE_LINK, REFUSE_LINK,
                        CHOOSE_LINK_SURVIVOR, UNLINK_ACCOUNT})

#: What the asking session may do with one of the person's accounts, given fresh proof.
AccountAct = Literal["link", "unlink"]


@dataclass(frozen=True)
class LinkCommand:
    """One link operation as the caller sent it."""

    kind: str
    subject: str
    code: str = field(default="", repr=False)
    revision: str = ""
    survivor: LinkRole | None = None


class PortalLinks:
    """A signed-in person's own link requests, and the operations on them."""

    async def open_links(self, caller: Caller) -> tuple[OwnLink, ...] | None:
        raise NotImplementedError

    async def account_acts(self, caller: Caller) -> dict[str, tuple[AccountAct, ...]] | None:
        raise NotImplementedError

    async def submit(
        self, caller: Caller, *, operation_id: UUID, command: LinkCommand,
    ) -> OperationAnswer[ManagementOperation]:
        raise NotImplementedError
