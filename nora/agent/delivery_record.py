"""The record step of a guarded delivery, after every guard has passed. On a platform the line is
recorded pending, sent through its transport as the reply's act, and its outcome recorded. In a
portal room the line itself is the delivery: written once as sent, with its act, handed to no
transport and never left pending (docs/design/web/chat.md «One conversation»)."""

from __future__ import annotations

import dataclasses
from typing import TYPE_CHECKING

from ..domain.actions import ActionOwner
from ..domain.audience import ONE_TIME_CODE
from ..domain.models import DeliveryStatus, NormalizedMessage
from ..domain.ports import OutboundAttachment, OutboundQuote, SendResult
from ..memory import ActRefused
from .outbound import Outbound

if TYPE_CHECKING:
    from .guards import Deliverer

#: The line recorded, the transport's answer, and why the act refused it, if it did.
Recorded = tuple[int, SendResult, str | None]


async def send_recorded(
    d: Deliverer, row: NormalizedMessage, outbound: Outbound, *,
    attachments: tuple[OutboundAttachment, ...], quote: OutboundQuote | None, fulfils: bool,
) -> Recorded | None:
    """Record first, then send. None when the line could not be recorded: nothing was sent."""
    try:                                                   # record-first
        row_id = await d._store.append(
            message=row, is_nora=True, delivery_status=DeliveryStatus.PENDING,
        )
    except Exception as error:  # noqa: BLE001 — logged by _log_failure
        _audit_failed(d, error)
        return None

    # Bind bridge sends only after the pending audit row exists because it authorizes live
    # invocation. Never replace an existing work or challenge owner.
    adapter = d._adapter
    bind_owner = getattr(adapter, "bind_owner", None)
    if bind_owner is not None and getattr(adapter, "action_owner", None) is None:
        adapter = bind_owner(ActionOwner(kind="live_invocation", id=str(row_id)))
    d.send_unresolved += 1
    act_refusal = None
    try:
        async def send() -> SendResult:
            return await adapter.send(
                target=d._target, text=outbound.text,
                mentions=outbound.mentions, styles=outbound.styles,
                preview=outbound.preview, attachments=attachments, quote=quote,
            )

        if d._delivery_acts is None:
            result = await send()
        else:
            otp = d._audience == ONE_TIME_CODE
            result = (await d._delivery_acts.run(
                "platform.otp" if otp else "platform.reply",
                d._target, d._tag_id.removeprefix("otp-") if otp else d._tag_id,
                d._attempts - 1, send, from_pass=not otp, fulfils=fulfils and not otp,
                author=d._target.conversation_id if otp else None,
            )) or SendResult(ok=False)
    except ActRefused as refusal:
        act_refusal = str(refusal)
        result = SendResult(ok=False)
    except Exception as error:  # noqa: BLE001 — logged by _log_failure
        d._log_failure("send raised", error)
        result = SendResult(ok=False)

    try:
        await d._store.set_delivery_outcome(
            row_id=row_id,
            status=(DeliveryStatus.SENT if result.ok else DeliveryStatus.UNCERTAIN
                    if getattr(result, "uncertain", False) else DeliveryStatus.FAILED),
            ts=result.timestamp,          # the platform's stamp, not ours
            # Save a handle for edits, reactions and quotes only on confirmed sends because
            # failures and uncertain sends cannot establish an ID.
            platform_message_id=result.platform_message_id if result.ok else None,
            platform_message_ids=tuple(result.platform_message_ids) if result.ok else None,
        )
    except Exception as error:  # noqa: BLE001 — logged by _log_failure
        d._log_failure("delivery_status update failed", error)
    d.send_unresolved -= 1
    return row_id, result, act_refusal


async def record_portal_line(
    d: Deliverer, row: NormalizedMessage, outbound: Outbound, *,
    attachments: tuple[OutboundAttachment, ...], quote: OutboundQuote | None, fulfils: bool,
) -> Recorded | None:
    """Write her line once, as sent, under `turn:<work id>:<n>`, the act naming it by that handle
    so a reclaimed turn can settle it. The portal carries no media, and a line no durable turn
    owns has no handle: neither writes anything."""
    owner = getattr(d._adapter, "action_owner", None)
    if attachments or owner is None or owner.kind != "work":
        return -1, SendResult(ok=False), None
    handle = f"turn:{owner.id.removeprefix('w-')}:{d._attempts - 1}"
    line = dataclasses.replace(row, message_id=handle)
    recorded: list[int] = []

    async def record() -> SendResult:
        recorded.append(await d._store.append(
            message=line, is_nora=True, delivery_status=DeliveryStatus.SENT))
        return SendResult(ok=True, timestamp=line.timestamp, platform_message_id=handle)

    try:
        result = await record() if d._delivery_acts is None else (await d._delivery_acts.run(
            "platform.reply", d._target, d._tag_id, d._attempts - 1, record,
            fulfils=fulfils, identity_key=handle,
        )) or SendResult(ok=False)
    except ActRefused as refusal:
        return -1, SendResult(ok=False), str(refusal)
    except Exception as error:  # noqa: BLE001 — logged by _log_failure
        _audit_failed(d, error)
        return None
    return (recorded[0] if recorded else -1), result, None


def _audit_failed(d: Deliverer, error: Exception) -> None:
    d._log_failure("audit_write_failed; staying silent", error)
    d._metrics.inc(
        "nora_silent_failures_total", reason="audit_write_failed",
        platform=d._target.platform, audience=d._audience,
    )
    d._last_outcome = "audit_write_failed"
