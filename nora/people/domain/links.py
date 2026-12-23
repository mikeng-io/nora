"""What a person carries and sees of a link: the code, the two sides and the effect.

A code only brings two accounts together and approves nothing. It is made from a key and the
operation that asked, and kept as a hash, so what Nora stores cannot be brought.
"""

from __future__ import annotations

import hashlib
import hmac
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from nora.domain.identity import Identifier
from nora.domain.managed import ManagedAccount
from nora.domain.management import LinkSide

#: The side a code was made for, and the side that brought it.
LinkRole = Literal["asked", "brought"]
SIDE_OF: dict[LinkRole, LinkSide] = {"asked": LinkSide.RECEIVING, "brought": LinkSide.INITIATING}
ROLE_OF: dict[LinkSide, LinkRole] = {side: role for role, side in SIDE_OF.items()}

#: Crockford's alphabet: no I, L, O or U, so a code read aloud or typed has one reading.
_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
_MISREAD = str.maketrans({"O": "0", "I": "1", "L": "1", "-": None, " ": None})
#: 60 bits in a code that lives for minutes: it cannot be guessed, so nothing counts tries.
_CODE_LENGTH = 12


def code_for(key: bytes, asked_by: str) -> str:
    """The link code of the operation `asked_by`, as a person reads it: `7K2M-9QXD-4TBH`. The
    same for the same operation, and to whoever lacks the key as good as drawn at random."""
    drawn = hmac.digest(key, f"link-code:{asked_by}".encode(), hashlib.sha256)
    raw = "".join(_ALPHABET[byte % len(_ALPHABET)] for byte in drawn[:_CODE_LENGTH])
    return "-".join(raw[at:at + 4] for at in range(0, _CODE_LENGTH, 4))


def code_digest(code: str) -> str:
    """What a code is stored and looked up by, however its letters were typed."""
    return hashlib.sha256(code.upper().translate(_MISREAD).encode()).hexdigest()


def exact_identifier(account: ManagedAccount) -> Identifier:
    """The one identifier a link names `account` by: its permanent one before a phone number,
    which its platform may give to somebody else later."""
    return min(account.identifiers, key=lambda i: (i.kind == "phone", i.kind, i.value))


@dataclass(frozen=True)
class ShownAccount:
    """An account as either holder is shown it: its label or, for a phone without one, its
    last four digits. Never an identifier."""

    platform: str
    label: str | None


def shown_account(
    platform: str, label: str | None, identifiers: Iterable[Identifier],
) -> ShownAccount:
    """A label that holds an identifier is not shown."""
    held = tuple(identifiers)
    if label and not any(i.value in label for i in held):
        return ShownAccount(platform, label)
    phone = next((i.value for i in held if i.kind == "phone" and len(i.value) > 6), None)
    return ShownAccount(platform, None if phone is None else f"…{phone[-4:]}")


@dataclass(frozen=True)
class OwnLinkSide:
    """One side of an open request: the account, whether it is the viewer's, and whether its
    holder has approved."""

    account: ShownAccount
    yours: bool
    approved: bool


@dataclass(frozen=True)
class OwnLink:
    """One open link request as a holder of either side sees it."""

    id: str
    revision: str
    asked: OwnLinkSide
    brought: OwnLinkSide
    survivor: LinkRole
    #: The sides this viewer's session may name as the survivor.
    survivors: tuple[LinkRole, ...]
    #: Both approved, and the link is being carried out.
    finishing: bool
    opened_at: datetime
    until: datetime
