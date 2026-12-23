"""The steps a running turn may say it is at (docs/design/web/chat.md «While she works»)."""

from __future__ import annotations

from typing import Literal

#: She reads what is before her, looks something up, writes words for another room, or her answer.
TurnStep = Literal["reading", "looking", "drafting", "writing"]
