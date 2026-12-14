"""Resolve Signal placeholders after assembly to preserve the audit and before prompt escaping to
escape names once. The conversation already names the accounts, so resolving them needs no roster
lookup. Use @someone for unknown identities because the wire name can be a phone number."""

from __future__ import annotations

import dataclasses
import json
import logging
from collections.abc import Set
from typing import Any

from nora.agent.egress import scan_identifiers
from nora.domain.models import TagContext, TranscriptRow
from nora.persons import Persons
from nora.platform.signal.parser import PLACEHOLDER, MentionSpan, mention_spans

log = logging.getLogger("nora.engagement.mentions")

# What an @-mention Nora cannot name renders as. Deliberately a WORD and not a
# symbol: `@?` would teach the model that a token can mean "unknown" and invite
# it to emit one, the same argument `_parent_of` makes about `↳ ?`.
UNKNOWN = "@someone"


class MentionRenderer:
    """Use the adapter's own aliases to identify self mentions: Nora is absent from identity, so her
    own mention would otherwise render as an unknown person."""

    def __init__(
        self, *, persons: Persons | None = None, display_name: str,
        self_ids: Set[str], metrics: Any,
        access: Any = None,
        content_checks: bool = True,
    ) -> None:
        self._content_checks = content_checks
        self._access = access
        self._persons = (persons if persons is not None
                         else access.persons_view())
        self._display_name = display_name
        # The registry's LIVE view, kept — never copied: a platform promoted
        # after startup must reach this renderer (platform-liveness.md).
        self._self_ids = self_ids
        self._metrics = metrics

    async def rehydrate(self, ctx: TagContext) -> TagContext:
        """`ctx` with every mention placeholder replaced, in the message and in
        every transcript row. Returns a new `TagContext`; nothing is mutated."""
        platform = ctx.message.platform
        message = dataclasses.replace(
            ctx.message,
            body=await self._render(ctx.message.body, ctx.message.raw, platform=platform),
        )
        return dataclasses.replace(
            ctx,
            message=message,
            transcript=tuple(
                [await self._row(row, platform) for row in ctx.transcript]
            ),
            lookup_transcript=tuple(
                [await self._row(row, platform) for row in ctx.lookup_transcript]
            ),
        )

    async def _row(self, row: TranscriptRow, platform: str) -> TranscriptRow:
        """Resolve edited and original bodies against their own envelopes because spans differ."""
        if row.edit is None:
            return dataclasses.replace(
                row, body=await self._text(row.body, row.raw_json, row.id, platform),
            )
        return dataclasses.replace(
            row,
            body=await self._text(row.body, row.edit.raw_json, row.id, platform),
            edit=dataclasses.replace(
                row.edit,
                was=await self._text(row.edit.was, row.raw_json, row.id, platform),
            ),
        )

    async def _text(
        self, text: str | None, raw_json: str | None, row_id: int, platform: str,
    ) -> str | None:
        if not text or PLACEHOLDER not in text or not raw_json:
            # The cheap reject, and it covers every one of Nora's own rows:
            # `Deliverer` stores a `raw` of tag bookkeeping, not an envelope.
            return text
        try:
            event = json.loads(raw_json)
        except (TypeError, ValueError):
            log.warning("row %s has unreadable raw_json; leaving its body as stored", row_id)
            return text
        if not isinstance(event, dict):
            return text
        return await self._render(text, event, platform=platform)

    async def _render(self, body: str, event: dict[str, Any], *, platform: str) -> str:
        if not body or PLACEHOLDER not in body:
            return body
        spans = mention_spans(event)
        if not spans:
            return body
        # Replace right to left because expanding a placeholder shifts every later offset.
        out = body
        for span in sorted(spans, key=lambda s: s.start, reverse=True):
            end = span.start + span.length
            if span.start < 0 or end > len(out) or span.length <= 0:
                continue
            if set(out[span.start:end]) != {PLACEHOLDER}:
                # The offsets do not land on a placeholder, so they are not
                # describing this body. Leave the text exactly as stored rather
                # than cutting a hole in somebody's message on a guess.
                log.warning("mention offsets do not land on a placeholder; leaving the body")
                continue
            out = out[:span.start] + await self._handle(span, platform) + out[end:]
        return out

    async def _handle(self, span: MentionSpan, platform: str) -> str:
        if self._self_ids & set(span.ids):
            return f"@{self._display_name}"
        for value in span.ids:
            ref = (
                await self._access.resolve_ref(platform, value)
                if self._access is not None
                else self._persons.resolve(platform, value)
            )
            if ref is None:
                continue
            # Apply identifier screening to prompt names without imposing reply-only restrictions.
            if scan_identifiers(ref.name, content_checks=self._content_checks):
                break
            return f"@{ref.name}"
        self._metrics.inc("nora_unmapped_mentions_total", platform=platform)
        return UNKNOWN
