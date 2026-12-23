"""What one observation's typed body answers, whatever kind of object it describes."""

from __future__ import annotations

from typing import Any, Literal

Operation = Literal[
    "create", "revise", "withdraw", "add", "remove", "clear", "snapshot",
]


class ObservationPayload:
    """The union's base: `validate` enforces the op's field shape,
    `to_dict`/`from_dict` the wire form."""

    kind: str = ""

    def validate(self, operation: Operation) -> None:
        raise NotImplementedError

    def to_dict(self) -> dict[str, Any]:
        raise NotImplementedError

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> ObservationPayload:
        raise NotImplementedError
