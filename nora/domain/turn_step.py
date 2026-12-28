"""The steps a running turn may say it is at (docs/design/web/chat.md «While she works»)."""

from __future__ import annotations

from typing import Literal

#: She reads what is before her, looks something up, says a message in another room, or puts one
#: into words.
TurnStep = Literal["reading", "looking", "drafting", "writing"]

#: What a turn waits for while nobody has given her a model: it runs once she has one.
NO_MODEL = "no_model"
