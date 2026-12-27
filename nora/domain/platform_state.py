"""A platform's liveness (docs/design/platform/README.md). `live`: identity registered, traffic runs.
`degraded`: its identity is unresolved. `not_set_up`: its bridge waits for a credential, no fault.
`disabled`: off in config. Only `live` hears or sends."""

from __future__ import annotations

from typing import Literal, get_args

PlatformState = Literal["live", "degraded", "not_set_up", "disabled"]
PLATFORM_STATES: tuple[str, ...] = get_args(PlatformState)
#: Also the word a waiting bridge and its closed adapter give as the reason.
NOT_SET_UP: PlatformState = "not_set_up"
