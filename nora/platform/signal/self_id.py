"""Read aliases in one read-only RPC batch because single-account signal-cli 0.14.7 lacks
listAccounts and an accounts endpoint. Keep ACI and PNI distinct. Count enrichment failures and
publish the remaining alias count even if only the primary survives."""

from __future__ import annotations

import logging
from typing import Any, Protocol

import aiohttp

from ...domain.identity import Identifier

log = logging.getLogger("nora.signal.self_id")

DEGRADED_METRIC = "nora_identity_enrichment_degraded_total"
ALIASES_METRIC = "nora_identity_aliases"

_CONTACTS_ID = "nora-self-contacts"
_STATUS_ID = "nora-self-status"

# Map contact fields to matchable identifiers. Exclude usernames because Identifier rejects that
# kind.
_CONTACT_FIELDS: tuple[tuple[str, str], ...] = (
    ("number", "phone"),
    ("uuid", "uuid"),
)


class MetricsSink(Protocol):
    """Use a structural metrics interface to preserve platform layering. Required, never
    defaulted, so a missing sink is a TypeError, not an uncounted degradation."""

    def inc(self, name: str, value: float = 1.0, **labels: object) -> None: ...
    def gauge(self, name: str, value: float, **labels: object) -> None: ...


async def _rpc_batch(
    base_url: str,
    primary: str,
    timeout: float,  # noqa: ASYNC109 -- caller budget; asyncio.timeout is Phase 6
) -> list[Any]:
    """Batch both identity sources into one request."""
    payload = [
        {
            "jsonrpc": "2.0",
            "id": _CONTACTS_ID,
            "method": "listContacts",
            "params": {"recipient": primary},
        },
        {
            "jsonrpc": "2.0",
            "id": _STATUS_ID,
            "method": "getUserStatus",
            "params": {"recipient": [primary]},
        },
    ]
    url = f"{base_url.rstrip('/')}/api/v1/rpc"
    async with aiohttp.ClientSession(
        timeout=aiohttp.ClientTimeout(total=timeout)
    ) as session, session.post(url, json=payload) as resp:
        resp.raise_for_status()
        body = await resp.json()
    # A daemon is free to answer a batch with a single object (e.g. one
    # top-level error); normalise so the caller has one shape to read.
    return body if isinstance(body, list) else [body]


def _results(body: list[Any]) -> dict[str, Any]:
    """Drop error entries because JSON-RPC errors lack a result field."""
    return {
        str(entry.get("id")): entry["result"]
        for entry in body
        if isinstance(entry, dict) and "result" in entry
    }


def _self_row(result: Any, primary: str) -> dict[str, Any] | None:
    """Match either number or UUID because either can identify the configured account."""
    if not isinstance(result, list):
        return None
    for row in result:
        if isinstance(row, dict) and primary in (row.get("number"), row.get("uuid")):
            return row
    return None


def _phone_number_identity(result: Any, primary: str) -> str | None:
    """Read the PNI separately from the contact's ACI."""
    if not isinstance(result, list):
        return None
    for row in result:
        if not isinstance(row, dict):
            continue
        if primary not in (row.get("recipient"), row.get("number")):
            continue
        value = row.get("uuid")
        return value if isinstance(value, str) and value else None
    return None


async def derive_identifiers(
    base_url: str,
    primary: str,
    *,
    metrics: MetricsSink,
    platform: str = "signal",
    timeout: float = 5.0,  # noqa: ASYNC109 -- caller budget; asyncio.timeout is Phase 6
) -> frozenset[Identifier]:
    """Keep the known primary and report degraded enrichment without blocking startup. Never
    raises; the alias gauge is published on every path."""
    identifiers: set[Identifier] = set()

    def _degraded(reason: str) -> None:
        metrics.inc(DEGRADED_METRIC, platform=platform, reason=reason)

    def _publish() -> frozenset[Identifier]:
        values = {i.value for i in identifiers} | {primary}
        metrics.gauge(ALIASES_METRIC, float(len(values)), platform=platform)
        return frozenset(identifiers)

    try:
        body = await _rpc_batch(base_url, primary, timeout)
    except Exception as exc:  # noqa: BLE001 -- enrichment is never fatal; it is counted instead
        log.warning(
            "could not derive Nora's own id forms from the signal-cli daemon "
            "at %s: %s — R-12 falls back to equality against %s",
            base_url, exc, primary,
        )
        _degraded("unreachable")
        return _publish()

    results = _results(body)

    row = _self_row(results.get(_CONTACTS_ID), primary)
    if row is None:
        log.warning("listContacts returned no row for Nora's own account %s", primary)
        _degraded("no_self_contact_row")
    else:
        for field_name, kind in _CONTACT_FIELDS:
            value = row.get(field_name)
            if isinstance(value, str) and value:
                identifiers.add(Identifier(platform, kind, value))

    pni = _phone_number_identity(results.get(_STATUS_ID), primary)
    if pni is None:
        log.warning("getUserStatus returned no phone-number identity for %s", primary)
        _degraded("no_phone_number_identity")
    else:
        # Retain both UUID forms because the PNI and ACI are distinct matchable identities.
        identifiers.add(Identifier(platform, "uuid", pni))

    return _publish()
