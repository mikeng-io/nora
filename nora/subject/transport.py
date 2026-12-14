"""Sandbox listeners, disabled adapters and unreachable bridge handles would misrepresent live
presence. Historical health is unrecorded, so hold deployed networks up uniformly and count
explicit alternatives separately. Override only the presence reader so sends still follow the
actual registry."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from nora.domain.ports import AdapterHealth

#: `nora.domain.self_presence.TransportState`, spelled out rather than
#: imported so a subject composed from a build without `<presence>` (the
#: "before" arm of a presence measurement) can still load this module.
TRANSPORT_STATES = frozenset({
    "up", "reconnecting", "needs_a_person", "not_running", "unknown",
})


class _UncheckedError(RuntimeError):
    """Raise for unknown health so the reader reports it could not check."""


@dataclass(frozen=True, slots=True)
class HeldTransport:
    """One network's connection, as the sandbox holds it. Answers `health()`
    the way a running adapter in that state would."""

    platform: str
    state: str

    async def health(self) -> AdapterHealth:
        if self.state == "unknown":
            raise _UncheckedError(f"{self.platform}: held as unchecked")
        return AdapterHealth(
            platform=self.platform,
            connected=self.state == "up",
            degraded=self.state == "needs_a_person",
        )


def held_states(
    networks: Iterable[str], varied: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Every network the deployment runs, `up`, with `varied` over it.

    Refuses a state outside `TRANSPORT_STATES`: a typo'd state would render
    nothing the case meant, and read as a clean measurement of it.
    """
    states = dict.fromkeys(networks, "up")
    for network, state in (varied or {}).items():
        if state not in TRANSPORT_STATES:
            raise ValueError(
                f"transport state {state!r} for {network!r} is not one of "
                f"{sorted(TRANSPORT_STATES)}"
            )
        states[network] = state
    return states
