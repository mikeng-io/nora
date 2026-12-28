"""A platform's liveness (docs/design/platform/README.md). `live`: identity registered, traffic
runs. `degraded`: its identity is unresolved, or its account is gone. `not_set_up`: it never had one
and its bridge waits for a credential, no fault. `disabled`: off in config. Only `live` hears or
sends."""

from __future__ import annotations

from typing import Literal, get_args

PlatformState = Literal["live", "degraded", "not_set_up", "disabled"]
PLATFORM_STATES: tuple[str, ...] = get_args(PlatformState)
#: Also the word a waiting bridge and its closed adapter give as the reason.
NOT_SET_UP: PlatformState = "not_set_up"
#: Why a platform that was up, and whose bridge now waits for a credential, needs a person.
ACCOUNT_LOST = "account_lost"
#: The same where the record that would say cannot be read: a fault now, and no proof later.
ACCOUNT_UNREAD = "account_unread"
