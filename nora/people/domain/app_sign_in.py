"""What an app's sign-in inside Discord needs: who a signed note speaks of, and a walk through the
issuer as the browser would make it (docs/design/web/sign-in.md, «Inside Discord»)."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from datetime import datetime
from typing import Protocol

from nora.domain.authentication import App, AppRequest, SignedNote
from nora.domain.identity import Identifier
from nora.domain.managed import Outcome

#: The account a note proves for an app at a time, or None for a note that proves nothing then.
NoteReader = Callable[[SignedNote, App, datetime], Identifier | None]


class IssuerWalk(Protocol):
    """One app's request at the issuer's public side, step by step. Each step answers with what the
    issuer says there, or unavailable where it leads anywhere else than it must."""

    async def begin(self, asked: AppRequest) -> tuple[Outcome, str | None]:
        """Make the request; the challenge that asks who is signed in."""
        ...

    async def to_consent(self, url: str) -> tuple[Outcome, str | None]:
        """Go on where the answer to the first led; the challenge that asks for consent."""
        ...

    async def to_app(self, url: str) -> tuple[Outcome, str | None]:
        """Go on where the consent led; the code for the app."""
        ...


#: Opens one app's walk, which shares nothing with another.
OpenWalk = Callable[[App], AbstractAsyncContextManager[IssuerWalk]]
