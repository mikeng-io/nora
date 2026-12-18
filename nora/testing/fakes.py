"""In-memory doubles for the ports. Bound by `tests/contract/`."""

from __future__ import annotations

import asyncio
import fnmatch
import hashlib
import itertools
import json
import re
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from nora.domain.browser_tasks import BrowserTab
from nora.domain.compute import (
    ComputeJob,
    ComputeJobState,
    ensure_utc_job,
    normalise_compute_job,
)
from nora.domain.computer import (
    BrowseOutcome,
    BytesResult,
    FileEntry,
    FileResult,
    ListResult,
    OpResult,
    RunResult,
    SandboxStatus,
    ScopeProcess,
    StateFile,
    StateResult,
    TmuxSession,
)
from nora.domain.computer_events import ComputerEvent, normalise_computer_event
from nora.domain.computer_exports import (
    SHARED_DESTINATIONS,
    ComputerExport,
    SharedPage,
    normalise_export,
)
from nora.domain.computer_sessions import (
    EXPIRED,
    OPEN,
    ComputerSession,
    ensure_utc_event,
    normalise_session,
)
from nora.domain.computer_tasks import TERMINAL, ComputerTask
from nora.domain.computer_vms import ScopedEndpoint
from nora.domain.documents import (
    DocumentAuthority,
    DocumentExistsError,
    DocumentState,
    DocumentSummary,
    ListedState,
    RevisionIn,
    RevisionOutcome,
    RevisionRecord,
    RoomKey,
    StoredDocument,
    StoredRevision,
    VisiblePage,
    is_handle,
    normalize_query,
)
from nora.domain.external_files import external_files_json
from nora.domain.latch import DegradeLatch
from nora.domain.media import (
    MediaBlob,
    MediaBytes,
    MediaObject,
    MediaRef,
    TranscriptKind,
    VideoReadingKey,
    media_json,
    transcript_matches_kind,
)
from nora.domain.models import (
    ConversationTarget,
    DeliveryStatus,
    EditedMessage,
    EditTarget,
    NormalizedMessage,
    ReactionRow,
    RowEdit,
    TranscriptRow,
    UnattributedRow,
    mentions_json,
    parse_mentions_json,
)
from nora.domain.observations import fold_target_reactions, to_row_reactions
from nora.domain.ports import (
    AdapterHealth,
    BlobDeletion,
    JobResult,
    JobStatus,
    LaunchRequest,
    LinkPreview,
    MediaDescription,
    MediaLookup,
    Mention,
    OutboundAttachment,
    PlaceArea,
    PlatformIdentity,
    ReactionResult,
    RoomActivity,
    Roster,
    SendResult,
    SttResult,
    TextStyle,
    UsernameLookup,
)
from nora.domain.presence import haversine_distance_m
from nora.domain.tool_call_log import ToolCallLogEntry, normalise_tool_call_log_entry
from nora.domain.utf16 import utf16_len


def transcript_rows(
    bodies: Sequence[str],
    *,
    sender_id: str,
    sender_name: str,
    person_id: str | None,
    ts_base: int,
    ts_step: int = 60_000,
    id_start: int = 1000,
    is_nora: bool = False,
) -> tuple[TranscriptRow, ...]:
    """Supply oldest-first sent rows at ts_step intervals because evals cannot import TranscriptRow.
    Mark prior self speech with is_nora since the name Nora alone denotes an ordinary member."""
    return tuple(
        TranscriptRow(
            id=id_start + i, sender_id=sender_id, sender_name=sender_name,
            ts=ts_base + i * ts_step, body=body, is_nora=is_nora,
            delivery_status=DeliveryStatus.SENT,
            raw_json=None, quoted_ts=None, media_json=None,
            person_id=person_id,
        )
        for i, body in enumerate(bodies)
    )


class FakeRecordStore:
    """Inject audit failures on the store itself because patching an imported function cannot affect
    an injected collaborator."""

    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []
        # `message_edit`, as dicts: {"id", "message_id", "ts", "body",
        # "raw_json", "mentions_json"}.
        self.edits: list[dict[str, Any]] = []
        # `message_reaction` and `message_delete`, as dicts, mirroring the
        # columns `SqlRecordStore.append_reaction`/`append_delete` write.
        self.reactions: list[dict[str, Any]] = []
        self.deletes: list[dict[str, Any]] = []
        # Row ids `hide_message` hid.
        self.hidden_ids: set[int] = set()
        self.fail_on_nora = False
        self.fail_on_recent = False
        self.closed = False
        # Share one commit counter with observations to reproduce durable reaction ordering under
        # the ingest lock.
        self._clock = itertools.count(1)
        # The typed side the union annotation reads — set when a
        # `FakeObservationStore` is wired in; None keeps the annotation
        # legacy-only, which is exactly what an unobserved room records.
        self.observations: Any = None

    async def append(
        self,
        *,
        message: NormalizedMessage,
        is_nora: bool = False,
        delivery_status: DeliveryStatus = DeliveryStatus.PENDING,
        person_id: str | None = None,
        tx_hook: Any = None,
    ) -> int:
        # Record closure for assertions but allow reuse because AsyncEngine.dispose releases the
        # pool without disabling the engine.
        if is_nora and self.fail_on_nora:
            raise RuntimeError("disk full")
        row_id = len(self.rows) + 1
        self.rows.append({
            "id": row_id,
            # `platform` is recorded because `unattributed` has to return it:
            # re-resolving a sender is keyed (platform, sender_id), and a row
            # without its platform cannot be re-resolved at all.
            "platform": message.platform,
            "conversation_id": message.conversation_id,
            "sender_id": message.sender_id,
            "sender_name": message.sender_name,
            "person_id": person_id,
            "ts": message.timestamp,
            "body": message.body,
            "is_nora": is_nora,
            "delivery_status": delivery_status,
            # The parent pointer rides the message, exactly as it does in
            # `SqlRecordStore.append` — no extra parameter on either store.
            "quoted_ts": message.quote.quoted_ts if message.quote else None,
            # Retain the raw JSON envelope because pending-sender resolution correlates multiple ID
            # forms from it.
            "raw_json": json.dumps(message.raw),
            # Match SQL custody indexing so held media is observable. No holdings means NULL, never
            # an empty list.
            "media_json": media_json(message.media_blobs),
            # Mirrors `SqlRecordStore.append`, through the same domain
            # function, so the two stores cannot write different text.
            "external_files_json": external_files_json(message.external_files),
            # Both mirror `SqlRecordStore.append`.
            "platform_message_id": message.message_id or None,
            "mentions_json": mentions_json(message.mentions),
        })
        # Pass None without a real connection and roll back staged rows on hook failure to preserve
        # atomicity.
        if tx_hook is not None:
            try:
                await tx_hook(None, row_id)
            except Exception:
                self.rows.pop()
                raise
        return row_id

    def _latest_edit(self, row_id: int, *, before_ms: int | None = None) -> dict[str, Any] | None:
        """Choose the newest arrival by ID within the optional recording cutoff in ms."""
        mine = [
            e for e in self.edits if e["message_id"] == row_id
            and (before_ms is None or e["ts"] <= before_ms)
        ]
        return max(mine, key=lambda e: e["id"]) if mine else None

    async def find_edited(
        self, *, conversation_id: str, target: EditTarget, sender_id: str,
    ) -> EditedMessage | None:
        """Mirrors `SqlRecordStore.find_edited`, earliest-id tie-break
        included; pinned for both by the contract suite."""
        if target.message_id:
            def match(r: dict[str, Any]) -> bool:
                return (r["platform_message_id"] == target.message_id
                        or target.message_id
                        in (r.get("platform_message_ids") or ()))
        elif target.sent_ts is not None and sender_id:
            def match(r: dict[str, Any]) -> bool:
                # Mirrors the SQL: the original's ts, or one of its edits'.
                return (
                    r["ts"] == target.sent_ts
                    or any(e["message_id"] == r["id"] and e["ts"] == target.sent_ts
                           for e in self.edits)
                )
        else:
            return None
        # The sender PREFERRED, then the earliest — mirrors the SQL ordering.
        found = sorted(
            (r for r in self.rows
             if r["conversation_id"] == conversation_id and match(r)),
            key=lambda r: (r["sender_id"] != sender_id, r["id"]),
        )
        if not found:
            return None
        r = found[0]
        latest = self._latest_edit(r["id"])
        return EditedMessage(
            id=r["id"], ts=r["ts"], sender_id=r["sender_id"],
            person_id=r["person_id"], is_nora=bool(r["is_nora"]),
            body=latest["body"] if latest else r["body"],
            mentions=parse_mentions_json(
                latest["mentions_json"] if latest else r["mentions_json"]
            ),
            first_body=r["body"],
            platform_message_id=r["platform_message_id"] or "",
            replies_to_nora=any(
                q["conversation_id"] == r["conversation_id"]
                and r["quoted_ts"] is not None and q["ts"] == r["quoted_ts"]
                and q["is_nora"]
                for q in self.rows
            ),
            edited_ts=latest["ts"] if latest else None,
            media_json=r["media_json"],
            hidden=r["id"] in self.hidden_ids,
            edit_timestamps=frozenset(
                e["ts"] for e in self.edits if e["message_id"] == r["id"]
            ),
        )

    async def quoted_ts_of(self, *, conversation_id: str, ts: int) -> int:
        """Mirrors `SqlRecordStore.quoted_ts_of`."""
        rows = [r for r in self.rows if r["conversation_id"] == conversation_id]
        if any(r["ts"] == ts for r in rows):
            return ts
        for r in sorted(rows, key=lambda r: r["id"]):
            if any(e["message_id"] == r["id"] and e["ts"] == ts for e in self.edits):
                return ts if r["id"] in self.hidden_ids else int(r["ts"])
        return ts

    async def append_edit(self, *, message_id: int, message: NormalizedMessage) -> None:
        self.edits.append({
            "id": len(self.edits) + 1,
            "message_id": message_id,
            "ts": message.timestamp,
            "body": message.body,
            "raw_json": json.dumps(message.raw),
            # Mirrors `record_insert.edit_mentions_json`.
            "mentions_json": (
                None if message.edit_of is not None and not message.edit_of.mentions_known
                else mentions_json(message.mentions)
            ),
        })

        if self.observations is not None:
            original = next(r for r in self.rows if r["id"] == message_id)
            self.observations._edit_arrived(
                platform=original["platform"],
                conversation_id=original["conversation_id"], sent_ts=message.timestamp)

    async def append_reaction(
        self, *, message_id: int, message: NormalizedMessage, person_id: str | None,
    ) -> int:
        """Mirrors `SqlRecordStore.append_reaction`."""
        touch = message.touch
        self.reactions.append({
            "id": len(self.reactions) + 1, "message_id": message_id,
            "sender_id": message.sender_id, "person_id": person_id,
            "emoji": touch.emoji if touch is not None else "",
            "removed": bool(touch.removed) if touch is not None else False,
            "ts": message.timestamp, "raw_json": json.dumps(message.raw),
            "created_at": next(self._clock),
        })
        if self.observations is not None:
            self.observations._reaction_arrived(message_id, self.reactions[-1]["created_at"])
        return len(self.reactions)

    async def append_delete(
        self, *, message_id: int, message: NormalizedMessage, person_id: str | None,
    ) -> int:
        """Mirrors `SqlRecordStore.append_delete`."""
        self.deletes.append({
            "id": len(self.deletes) + 1, "message_id": message_id,
            "sender_id": message.sender_id, "person_id": person_id,
            "ts": message.timestamp, "raw_json": json.dumps(message.raw),
        })
        return len(self.deletes)

    async def hide_message(self, *, message_id: int, now_ms: int) -> bool:
        """Mirrors `SqlRecordStore.hide_message`: True when this call hid a stored
        row, False when it was already hidden or no such row is held."""
        if message_id in self.hidden_ids or not any(r["id"] == message_id for r in self.rows):
            return False
        self.hidden_ids.add(message_id)
        return True

    async def recent(
        self, *, conversation_id: str, limit: int, as_of_ms: int | None = None,
        kind: TranscriptKind = "all",
    ) -> list[TranscriptRow]:
        return await self.recent_before(
            conversation_id=conversation_id, before_ts=None, limit=limit,
            as_of_ms=as_of_ms, kind=kind,
        )

    async def media_rows(
        self, *, conversation_id: str, since_ts: int, limit: int,
        as_of_ms: int | None = None,
    ) -> list[TranscriptRow]:
        if self.fail_on_recent:
            raise RuntimeError("db down")
        if limit <= 0:
            return []
        matching = [
            r for r in self.rows
            if r["conversation_id"] == conversation_id and r["ts"] >= since_ts
            and (as_of_ms is None or r["ts"] < as_of_ms + 1)
            and not r["is_nora"] and r["media_json"] is not None
            and r["id"] not in self.hidden_ids
        ]
        matching.sort(key=lambda r: (r["ts"], r["id"]), reverse=True)
        return [self._transcript_row(r, as_of_ms=as_of_ms) for r in matching[:limit]]

    async def external_file_rows(
        self, *, conversation_id: str, since_ts: int, limit: int,
        as_of_ms: int | None = None,
    ) -> list[TranscriptRow]:
        """Mirrors `SqlRecordStore.external_file_rows`, hidden rows excluded;
        raises when `fail_on_recent` is set."""
        if self.fail_on_recent:
            raise RuntimeError("db down")
        if limit <= 0:
            return []
        matching = [
            r for r in self.rows
            if r["conversation_id"] == conversation_id and r["ts"] >= since_ts
            and (as_of_ms is None or r["ts"] < as_of_ms + 1)
            and not r["is_nora"] and r.get("external_files_json") is not None
            and r["id"] not in self.hidden_ids
        ]
        matching.sort(key=lambda r: (r["ts"], r["id"]), reverse=True)
        return [self._transcript_row(r, as_of_ms=as_of_ms) for r in matching[:limit]]

    async def by_ids(
        self, *, platform: str, conversation_id: str, ids: Sequence[int],
        as_of_ms: int | None = None,
    ) -> tuple[dict[int, TranscriptRow], frozenset[int]]:
        """Read visible conversation rows and report recorded deletes separately. Bound edits,
        reactions and deletes at as_of_ms using the same fold as recent."""
        if self.fail_on_recent:
            raise RuntimeError("db down")
        wanted = {int(i) for i in ids}
        found = {
            r["id"]: self._transcript_row(r, as_of_ms=as_of_ms)
            for r in self.rows
            if r["platform"] == platform and r["conversation_id"] == conversation_id
            and r["id"] in wanted and r["id"] not in self.hidden_ids
        }
        gone = frozenset(
            d["message_id"] for d in self.deletes
            if d["message_id"] in found
            and (as_of_ms is None or d["ts"] <= as_of_ms))
        return found, gone

    async def recent_before(
        self, *, conversation_id: str, before_ts: int | None, limit: int,
        as_of_ms: int | None = None, kind: TranscriptKind = "all",
    ) -> list[TranscriptRow]:
        if self.fail_on_recent:
            raise RuntimeError("db down")
        matching = [r for r in self.rows if r["conversation_id"] == conversation_id
                    and (before_ts is None or r["ts"] < before_ts)
                    and (as_of_ms is None or r["ts"] < as_of_ms + 1)]
        return self._transcript_window(matching, limit, as_of_ms, kind)

    def _transcript_window(
        self, matching: list[dict[str, Any]], limit: int, as_of_ms: int | None,
        kind: TranscriptKind,
    ) -> list[TranscriptRow]:
        matching.sort(key=lambda r: (r["ts"], r["id"]), reverse=True)
        rows: list[TranscriptRow] = []
        for record in matching:
            if len(rows) >= limit:
                break
            if record["id"] in self.hidden_ids:
                continue
            row = self._transcript_row(record, as_of_ms=as_of_ms)
            if transcript_matches_kind(row.body, row.media_json, kind):
                rows.append(row)
        return rows[::-1]

    async def depth_to(self, *, conversation_id: str, ts: int,
                       as_of_ms: int | None = None) -> int | None:
        """The visible depth `recent(limit=...)` needs, or None if the timestamp is absent."""
        matching = [r for r in self.rows if r["conversation_id"] == conversation_id
                    and r["id"] not in self.hidden_ids
                    and (as_of_ms is None or r["ts"] < as_of_ms + 1)]
        hit = any(r["ts"] == ts for r in matching)
        return sum(1 for r in matching if r["ts"] >= ts) if hit else None

    async def since(
        self, *, conversation_id: str, after_id: int, limit: int
    ) -> list[TranscriptRow]:
        """Return ascending IDs excluding Nora, with no rows for nonpositive limits as in SQL."""
        if limit <= 0:
            return []
        rows = [
            r for r in self.rows
            if r["conversation_id"] == conversation_id
            and r["id"] > after_id
            and not r["is_nora"]
        ]
        rows.sort(key=lambda r: r["id"])
        return [self._transcript_row(r) for r in rows[:limit]]

    async def since_including_nora(
        self, *, conversation_id: str, after_id: int, limit: int
    ) -> list[TranscriptRow]:
        """Return ascending IDs including Nora, with no rows for nonpositive limits as in SQL."""
        if limit <= 0:
            return []
        rows = [
            r for r in self.rows
            if r["conversation_id"] == conversation_id
            and r["id"] > after_id
        ]
        rows.sort(key=lambda r: r["id"])
        return [self._transcript_row(r) for r in rows[:limit]]

    def _transcript_row(self, r: dict[str, Any], *, as_of_ms: int | None = None) -> TranscriptRow:
        """Project edits and reactions at the same instant as the SQL store."""
        latest = self._latest_edit(r["id"], before_ms=as_of_ms)
        typed = [
            s for s in (
                self.observations._rows if self.observations is not None
                else ())
            if s.target_message_id == r["id"]
            and s.observation.object_kind == "reaction"
            and (as_of_ms is None or (s.observation.occurred_ms if s.observation.occurred_ms
                                      is not None else s.observation.received_ms) <= as_of_ms)
        ]
        tr = fold_target_reactions(
            (ReactionRow(
                id=e["id"], message_id=e["message_id"],
                sender_id=e["sender_id"], emoji=e["emoji"],
                removed=bool(e["removed"]), ts=e["ts"],
                created_at=e.get("created_at"),
            ) for e in self.reactions if e["message_id"] == r["id"]
            and (as_of_ms is None or e["ts"] <= as_of_ms)),
            typed,
        )
        reactions = to_row_reactions(tr) if tr is not None else None
        return TranscriptRow(
            id=r["id"], sender_id=r["sender_id"], sender_name=r["sender_name"],
            ts=r["ts"], body=latest["body"] if latest else r["body"],
            is_nora=r["is_nora"],
            delivery_status=r["delivery_status"], raw_json=r["raw_json"],
            quoted_ts=r["quoted_ts"], media_json=r["media_json"],
            external_files_json=r.get("external_files_json"),
            person_id=r["person_id"],
            edit=(
                RowEdit(ts=latest["ts"], was=r["body"], raw_json=latest["raw_json"])
                if latest else None
            ),
            reactions=reactions,
        )

    async def set_delivery_outcome(
        self, *, row_id: int, status: DeliveryStatus, ts: int | None = None,
        platform_message_id: str | None = None,
        platform_message_ids: tuple[str, ...] | None = None,
    ) -> None:
        """Preserve the existing timestamp when ts is None and the existing handle when the platform
        returns no message ID."""
        for row in self.rows:
            if row["id"] == row_id:
                row["delivery_status"] = status
                if ts is not None:
                    row["ts"] = ts
                if platform_message_id:
                    row["platform_message_id"] = platform_message_id
                if platform_message_ids:
                    row["platform_message_ids"] = list(
                        dict.fromkeys(str(i) for i in platform_message_ids
                                      if i))
                return

    async def unattributed(self, *, limit: int) -> list[UnattributedRow]:
        """Return unattributed human rows oldest first, breaking ties by ID. Nonpositive limits
        return no rows."""
        if limit <= 0:
            return []
        candidates = [r for r in self.rows if r["person_id"] is None and not r["is_nora"]]
        candidates.sort(key=lambda r: (r["ts"], r["id"]))
        return [
            UnattributedRow(
                id=r["id"], platform=r["platform"], sender_id=r["sender_id"],
                ts=r["ts"], body=r["body"], conversation_id=r["conversation_id"],
                raw_json=r["raw_json"], media_json=r["media_json"],
            )
            for r in candidates[:limit]
        ]

    async def set_person_id(self, *, row_id: int, person_id: str) -> None:
        for row in self.rows:
            if row["id"] == row_id:
                row["person_id"] = person_id
                return

    async def room_activity(
        self, *, conversation_id: str, since_ts: int,
        platform: str | None = None, as_of_ms: int | None = None) -> RoomActivity:
        """Count human activity from since_ts but use the latest timestamp across all time or None.
        Share fail_on_recent because both reads depend on the same store."""
        if self.fail_on_recent:
            raise RuntimeError("db down")
        human = [
            r for r in self.rows
            if r["conversation_id"] == conversation_id and not r["is_nora"]
            and (platform is None or r["platform"] == platform)
            and (as_of_ms is None or r["ts"] <= as_of_ms)
        ]
        window = [r for r in human if r["ts"] >= since_ts]
        return RoomActivity(
            count=len(window),
            last_ts=max((r["ts"] for r in human), default=None),
            # Mirrors the SQL's coalesce(person_id, sender_id) exactly: only a
            # NULL falls through, so an empty-string person_id counts as itself
            # here as it does there.
            speakers=len({
                r["sender_id"] if r["person_id"] is None else r["person_id"]
                for r in window
            }),
        )

    async def stats(self) -> dict[str, Any]:
        return {
            "messages": len(self.rows),
            "conversations": len({r["conversation_id"] for r in self.rows}),
            "nora_messages": sum(1 for r in self.rows if r["is_nora"]),
            "schema_revision": "fake",
        }

    async def aclose(self) -> None:
        self.closed = True


class FakeRosterSource:
    """Model both an unreadable daemon and an unlisted conversation as unavailable. Neither proves
    an empty roster."""

    platform = "signal"

    def __init__(
        self,
        *,
        groups: dict[str, tuple[frozenset[str], ...]] | None = None,
        fail: bool = False, names: dict[str, tuple[str, ...]] | None = None,
    ) -> None:
        self.groups = groups or {}
        self.fail, self.names = fail, names or {}
        self.calls: list[str] = []

    async def roster(self, *, conversation_id: str) -> Roster:
        self.calls.append(conversation_id)
        if self.fail or conversation_id not in self.groups:
            return Roster(available=False)
        return Roster(True, tuple(self.groups[conversation_id]), dict(self.names))


class FakeAdapter(DegradeLatch):
    """Parse only group messages inline because testing cannot import platform. Direct callers need
    public parsing without SSE, so listen does nothing. Keep the account for parsing and resolved
    primary identity."""

    platform = "signal"

    def __init__(
        self, *, succeed: bool = True, account: str = "", react_fails: bool = False,
    ) -> None:
        self.sent: list[tuple[ConversationTarget, str]] = []
        # Parallel to `sent`, one entry per send (see `send`'s docstring).
        self.sent_mentions: list[tuple[Mention, ...]] = []
        self.sent_styles: list[tuple[TextStyle, ...]] = []
        self.sent_previews: list[LinkPreview | None] = []
        self.reactions: list[tuple[ConversationTarget, str, str, int, str, bool]] = []
        self._succeed = succeed
        self._react_fails = react_fails
        self._account = account

    async def resolve_identity(self) -> PlatformIdentity:
        return PlatformIdentity(platform=self.platform, primary=self._account or "nora")

    async def listen(self, on_event) -> None:
        return None

    async def parse(self, raw_event: dict) -> NormalizedMessage | None:
        if (raw_event or {}).get("method") != "receive":
            return None
        env = ((raw_event.get("params") or {}).get("envelope")) or {}
        data = env.get("dataMessage")
        if not isinstance(data, dict):
            return None
        group_id = (data.get("groupInfo") or {}).get("groupId")
        if not group_id:
            return None
        source = env.get("source") or ""
        if self._account and source == self._account:
            return None
        text = (data.get("message") or "").strip()
        if not text:
            return None
        return NormalizedMessage(
            platform="signal", conversation_id=group_id, conversation_type="group",
            sender_id=source, sender_name=env.get("sourceName") or None,
            timestamp=int(env.get("timestamp") or data.get("timestamp") or 0),
            body=text, raw=raw_event,
        )

    async def send(
        self,
        target: ConversationTarget,
        text: str,
        mentions: tuple[Mention, ...] = (),
        styles: tuple[TextStyle, ...] = (),
        preview: LinkPreview | None = None,
        attachments: tuple[OutboundAttachment, ...] = (),
        quote: object | None = None,
    ) -> SendResult:
        """Preserve target and text pairs for existing assertions. Record decorations at matching
        indices to verify delivery. Drop invalid style ranges because signal-cli rejects the
        entire send for one bad range."""
        self.sent.append((target, text))
        self.sent_mentions.append(tuple(mentions))
        limit = utf16_len(text)
        self.sent_styles.append(tuple(
            style for style in styles
            if style.start >= 0 and style.length > 0
            and style.start + style.length <= limit
        ))
        self.sent_previews.append(preview)
        return SendResult(ok=self._succeed)

    async def react(
        self,
        *,
        target: ConversationTarget,
        emoji: str,
        to_author: str,
        to_timestamp: int,
        to_message_id: str = "",
        remove: bool = False,
    ) -> ReactionResult:
        """Match the keyword-only reaction contract even though parsing differs. Simulate rejection
        on a working platform so the reply must still proceed."""
        self.reactions.append(
            (target, emoji, to_author, to_timestamp, to_message_id, remove)
        )
        return ReactionResult(ok=not self._react_fails)

    async def health(self) -> AdapterHealth:
        return AdapterHealth(platform=self.platform, connected=True, last_event_age_seconds=0.0)

    @property
    def texts(self) -> list[str]:
        return [text for _, text in self.sent]


class FakeMediaSource:
    """Require a real reference so incorrect requests miss. Distinguish unknown keys, missing IDs
    and oversized data. Use a separate outage switch because no ID denotes daemon failure."""

    platform = "signal"

    def __init__(
        self,
        blobs: dict[str, bytes] | None = None,
        *,
        unavailable: bool = False,
        max_bytes: int = 100 * 1024 * 1024,
    ) -> None:
        self.blobs = dict(blobs or {})
        self.unavailable = unavailable
        self.fetched: list[str] = []
        self._max_bytes = max_bytes

    async def fetch(self, *, ref: MediaRef) -> MediaBytes:
        # Key recording and lookup by sticker token or attachment ID so misrouted sticker requests
        # fail and skipped calls remain observable.
        key = ref.fetch_token or ref.platform_id
        if not key:
            return MediaBytes(available=False, reason="no_id")
        if ref.size is not None and ref.size > self._max_bytes:
            return MediaBytes(available=False, reason="too_large")
        self.fetched.append(key)
        if self.unavailable:
            return MediaBytes(available=False, reason="unreachable")
        data = self.blobs.get(key)
        if data is None:
            return MediaBytes(available=False, reason="not_found")
        if len(data) > self._max_bytes:
            return MediaBytes(available=False, reason="too_large")
        return MediaBytes(available=True, data=data)


class FakeBlobStore:
    """Hash bytes for deduplication, verification and handles. Simulate disk refusal to check
    failure accounting and handle-free audit. Timestamp every put in seconds to match file mtime.
    Run before_delete before the idle check to model competing writes."""

    def __init__(
        self, *, fail_on_put: bool = False, clock: Callable[[], float] = time.time,
        before_delete: Callable[[str], Awaitable[None]] | None = None,
    ) -> None:
        self.blobs: dict[str, bytes] = {}
        self.put_at: dict[str, float] = {}
        self.fail_on_put = fail_on_put
        self.puts = 0
        self.deletes = 0
        self._clock = clock
        self._before_delete = before_delete

    async def put(self, *, data: bytes) -> str:
        if self.fail_on_put:
            raise OSError("no space left on device")
        self.puts += 1
        key = hashlib.sha256(data).hexdigest()
        self.blobs.setdefault(key, data)
        self.put_at[key] = self._clock()
        return key

    async def get(self, *, key: str) -> bytes | None:
        if len(key) != 64 or any(c not in "0123456789abcdef" for c in key):
            raise ValueError("blob key must be a lowercase sha256 hex digest")
        return self.blobs.get(key)

    async def delete(self, *, key: str, idle_seconds: float) -> BlobDeletion:
        if len(key) != 64 or any(c not in "0123456789abcdef" for c in key):
            raise ValueError("blob key must be a lowercase sha256 hex digest")
        if self._before_delete is not None:
            await self._before_delete(key)
        if key not in self.blobs:
            return "absent"
        if self._clock() - self.put_at.get(key, float("-inf")) < idle_seconds:
            return "kept"
        self.deletes += 1
        del self.blobs[key]
        return "deleted"


class FakeMediaDescriptionStore:
    """Key both cache levels like SQL so wrong keys cannot pass deduplication checks. During outages
    both reads miss and remember absorbs failures."""

    def __init__(self, *, unavailable: bool = False) -> None:
        self.unavailable = unavailable
        self.index: dict[tuple[str, str], MediaBlob] = {}
        self.descriptions: dict[str, str] = {}
        self.resolved: list[tuple[str, str]] = []
        self.described: list[str] = []
        self.remembered: list[tuple[str, str, str]] = []
        # The `model` each `remember` carried, in call order. `media_fetch` must
        # thread the REAL configured describer name into the durable row rather
        # than hardcode one, and only a store that records it can prove that.
        self.remembered_models: list[str] = []

    async def resolve(self, *, platform: str, token: str) -> MediaBlob | None:
        self.resolved.append((platform, token))
        if self.unavailable:
            return None
        return self.index.get((platform, token))

    async def describe(self, *, sha256: str) -> str | None:
        self.described.append(sha256)
        if self.unavailable:
            return None
        description = self.descriptions.get(sha256)
        # Empty descriptions mark index placeholders before vision runs. Treat them as misses so
        # they cannot suppress description.
        return description if description else None

    async def remember(
        self, *, platform: str, token: str, blob: MediaBlob,
        description: str, model: str,
    ) -> None:
        self.remembered.append((platform, token, blob.sha256))
        self.remembered_models.append(model)
        if self.unavailable:
            return
        self.index[(platform, token)] = blob
        self.descriptions[blob.sha256] = description


class FakeVideoReadingStore:
    """Use the whole key so geometry or model mismatches miss. Outages produce read misses and
    ignored writes."""

    def __init__(self, *, unavailable: bool = False) -> None:
        self.unavailable = unavailable
        self.readings: dict[VideoReadingKey, str] = {}
        self.gets: list[VideoReadingKey] = []
        self.puts: list[tuple[VideoReadingKey, str]] = []

    async def get(self, *, key: VideoReadingKey) -> str | None:
        self.gets.append(key)
        if self.unavailable:
            return None
        return self.readings.get(key) or None

    async def put(self, *, key: VideoReadingKey, reading: str) -> None:
        self.puts.append((key, reading))
        if self.unavailable or not reading:
            return
        self.readings[key] = reading


class FakeMediaObjectStore:
    """Mirror SQL source filtering and case-insensitive matching of every word, including JSON
    provenance keys. Empty queries and prefix collisions return bounded newest hits. Record every
    save. Outages yield false saves and empty reads for tools to treat as unavailable."""

    def __init__(self, objs: Sequence[MediaObject] = (), *, fail: bool = False) -> None:
        self.objs: dict[str, MediaObject] = {}
        self.saved: list[MediaObject] = []
        self.comprehended: list[tuple[str, str, str, str, str]] = []
        self.fail = fail
        for obj in objs:
            self.objs.setdefault(obj.sha256, obj)

    def _newest_first(self, rows: Sequence[MediaObject]) -> list[MediaObject]:
        return sorted(rows, key=lambda o: o.created_at_ms, reverse=True)

    async def save(self, *, obj: MediaObject) -> bool:
        """Preserve first source except for comprehension shells with empty type and zero creation
        time. Repair custody without overwriting earlier comprehension."""
        if self.fail:
            return False
        self.saved.append(obj)
        row = self.objs.get(obj.sha256)
        if row is None:
            self.objs[obj.sha256] = obj
            return True
        if row.media_type == "" and row.created_at_ms == 0:
            merged = dict(row.provenance or {})
            merged.update(obj.provenance or {})
            self.objs[obj.sha256] = replace(
                obj, title=row.title, description=row.description,
                content=row.content, describe_model=row.describe_model,
                provenance=merged,
            )
        return True

    async def comprehend(
        self, *, sha256: str, title: str, description: str, content: str,
        model: str, provenance: dict[str, object] | None = None,
    ) -> bool:
        """Create a shell if spawned comprehension beats custody. Merge provenance so generated
        media retains its origin. Preserve source and creation time on conflict."""
        if self.fail:
            return False
        self.comprehended.append((sha256, title, description, content, model))
        row = self.objs.get(sha256)
        merged = dict((row.provenance if row else None) or {})
        merged.update(provenance or {})
        if row is None:
            self.objs[sha256] = MediaObject(
                sha256=sha256, media_type="", size=0, source="inbound",
                title=title, description=description, content=content,
                describe_model=model or None, provenance=merged, created_at_ms=0,
            )
            return True
        # Preserve stored fields on empty input because a repeated content-only voice note must not
        # erase its title.
        self.objs[sha256] = replace(
            row,
            title=title or row.title,
            description=description or row.description,
            content=content or row.content,
            # Follow the model field because custody sends content without a model and video can
            # lack description. Neither should erase model provenance.
            describe_model=(model or None) or row.describe_model,
            provenance=merged,
        )
        return True

    async def search(
        self, *, query: str, limit: int = 20, sources: tuple[str, ...] = (),
        since_ms: int = 0,
    ) -> tuple[MediaObject, ...]:
        found = await self.lookup_search(
            query=query, limit=limit, sources=sources, since_ms=since_ms,
        )
        return tuple(found.objects.values())

    async def lookup_search(
        self, *, query: str, limit: int = 20, sources: tuple[str, ...] = (),
        since_ms: int = 0,
    ) -> MediaLookup:
        """Mirrors `SqlMediaObjectStore.lookup_search`: `fail=True` is
        `available=False` with no objects, never an empty success."""
        if self.fail:
            return MediaLookup(available=False, reason="store")
        words = [w.casefold() for w in query.split() if w]
        pool = self._newest_first(list(self.objs.values()))
        if sources:
            pool = [o for o in pool if o.source in sources]
        if since_ms > 0:
            pool = [o for o in pool if o.created_at_ms >= since_ms]
        if words:
            def matches(o: MediaObject) -> bool:
                # Search title, content, description and provenance because one model pass populates
                # all three text fields and SQL matches them all.
                haystacks = (
                    o.title.casefold(), o.description.casefold(),
                    o.content.casefold(),
                    json.dumps(o.provenance or {}).casefold(),
                )
                return all(any(w in h for h in haystacks) for w in words)
            pool = [o for o in pool if matches(o)]
        return MediaLookup(available=True, objects={o.sha256: o for o in pool[:limit]})

    async def get(self, *, sha256: str) -> MediaObject | None:
        if self.fail:
            return None
        return self.objs.get(sha256)

    async def lookup(self, *, sha256s: tuple[str, ...]) -> MediaLookup:
        """Unlike get, expose failed reads as unavailable with no objects so the render join can
        distinguish outages from misses."""
        if not sha256s:
            # Check empty input first. No hashes means no query, which cannot fail even during an
            # outage.
            return MediaLookup(available=True, objects={})
        if self.fail:
            return MediaLookup(available=False, reason="store")
        return MediaLookup(
            available=True,
            objects={s: self.objs[s] for s in sha256s if s in self.objs},
        )

    async def by_prefix(self, *, handle: str, limit: int = 100) -> tuple[MediaObject, ...]:
        if self.fail:
            return ()
        hits = [o for o in self.objs.values() if o.sha256.startswith(handle)]
        return tuple(self._newest_first(hits)[:limit])

    async def lookup_prefix(self, *, handle: str, limit: int = 100) -> MediaLookup:
        """Mirrors `SqlMediaObjectStore.lookup_prefix`: `fail=True` is
        `available=False` with no objects, never an empty success."""
        if self.fail:
            return MediaLookup(available=False, reason="store")
        hits = [o for o in self.objs.values() if o.sha256.startswith(handle)]
        return MediaLookup(available=True,
                           objects={o.sha256: o for o in self._newest_first(hits)[:limit]})


class FakeReverseGeocoder:
    """Record every call to distinguish screening from one demand lookup. Keep separate miss and
    outage switches even though both return None without raising."""

    def __init__(self, address: str | None = "Yoho Mall", *, fail: bool = False) -> None:
        self.address = address
        self.fail = fail
        self.calls: list[tuple[float, float]] = []

    async def address_for(self, *, lat: float, lng: float) -> str | None:
        self.calls.append((lat, lng))
        if self.fail:
            return None
        return self.address


class FakeGeocodeCacheStore:
    """Record reads and writes so callers can verify cache behavior independently of the returned
    address."""

    def __init__(self) -> None:
        self._data: dict[tuple[float, float], str] = {}
        self._areas: dict[tuple[float, float], PlaceArea] = {}
        self.gets: list[tuple[float, float]] = []
        self.puts: list[tuple[float, float, str]] = []

    async def get(self, *, lat_rounded: float, lng_rounded: float) -> str | None:
        self.gets.append((lat_rounded, lng_rounded))
        return self._data.get((lat_rounded, lng_rounded))

    async def put(
        self, *, lat_rounded: float, lng_rounded: float, address: str,
        area: PlaceArea | None = None,
    ) -> None:
        self.puts.append((lat_rounded, lng_rounded, address))
        self._data[(lat_rounded, lng_rounded)] = address
        self._areas[(lat_rounded, lng_rounded)] = area or PlaceArea()

    def _near(self, lat: float, lng: float, radius_m: float) -> list[tuple[float, float]]:
        """Keys within `radius_m`, nearest first (ties in insertion order)."""
        found = [
            (haversine_distance_m(lat, lng, k[0], k[1]), i, k)
            for i, k in enumerate(self._data)
        ]
        return [k for d, _, k in sorted(found, key=lambda t: (t[0], t[1])) if d <= radius_m]

    async def nearest_within(self, *, lat: float, lng: float, radius_m: float) -> str | None:
        near = self._near(lat, lng, radius_m)
        return self._data[near[0]] if near else None

    async def area_within(self, *, lat: float, lng: float, radius_m: float) -> PlaceArea | None:
        for key in self._near(lat, lng, radius_m):
            if self._areas[key]:
                return self._areas[key]
        return None


class FakeMediaInterpreter:
    """Record even refused requests. Reject unsupported formats and empty bytes before availability
    checks. Blank transcripts cannot support summaries. Return all three fields together to
    expose incomplete persistence."""

    def __init__(self, text: str = "a cartoon cat", *, available: bool = True,
                 reason: str = "", title: str = "a cat",
                 content: str = "") -> None:
        self.text = text
        self.title = title
        self.content = content
        self.available = available
        self.reason = reason
        self.calls: list[tuple[str, int]] = []
        self.labels: list[str] = []
        self.contexts: list[str] = []
        self.summarized: list[str] = []
        self.model = "fake-vision"
        self.text_model = "fake-text"

    async def describe(
        self, *, data: bytes, media_type: str, label: str = "", context: str = "",
    ) -> MediaDescription:
        self.calls.append((media_type, len(data)))
        self.labels.append(label)
        self.contexts.append(context)
        top = media_type.partition("/")[0].lower()
        if top not in ("image", "video", "audio") or not data:
            return MediaDescription(available=False, reason="unsupported_format")
        if not self.available:
            return MediaDescription(available=False, reason=self.reason or "vision")
        if not (self.title or self.text or self.content):
            # A successful HTTP response with no readable fields is a failed answer. Treating it as
            # a blank image would cache empty comprehension.
            return MediaDescription(available=False, reason="empty")
        return MediaDescription(
            available=True, title=self.title, text=self.text,
            content=self.content, model=self.model,
        )

    async def summarize(self, *, text: str) -> MediaDescription:
        self.summarized.append(text)
        if not text.strip():
            return MediaDescription(available=False, reason="empty")
        if not self.available:
            return MediaDescription(available=False, reason=self.reason or "vision")
        if not (self.title or self.text):
            return MediaDescription(available=False, reason="empty")
        # Report a separate text model because voice headlines are generated from transcripts rather
        # than media bytes.
        return MediaDescription(
            available=True, title=self.title, text=self.text,
            model=self.text_model,
        )


class FakeTranscriber:
    """Record calls to verify voice-only routing. Reject known non-audio types before availability
    checks and allow unresolved empty types as SenseVoice does."""

    def __init__(self, text: str = "喂你今日得唔得閒啊", *, available: bool = True,
                 reason: str = "") -> None:
        self.text = text
        self.available = available
        self.reason = reason
        self.calls: list[tuple[bytes, str, str]] = []

    async def transcribe(self, *, data: bytes, media_type: str, language: str = "") -> SttResult:
        if media_type and not media_type.startswith("audio/"):
            return SttResult(available=False, reason="unsupported")
        self.calls.append((data, media_type, language))
        if not self.available:
            return SttResult(available=False, reason=self.reason or "error")
        return SttResult(available=True, text=self.text)


class FakeLinkPreviewSource:
    """Require a known, reachable HTTP(S) page with a title because preview titles are mandatory.
    Unknown URLs and outages give no card. Record requests to verify at most one fetch per linked
    message."""

    def __init__(
        self,
        pages: dict[str, LinkPreview] | None = None,
        *,
        unavailable: bool = False,
    ) -> None:
        self.pages = dict(pages or {})
        self.unavailable = unavailable
        self.requested: list[str] = []

    async def preview_for(self, *, url: str) -> LinkPreview | None:
        self.requested.append(url)
        if self.unavailable:
            return None
        if not _fetchable(url):
            return None
        preview = self.pages.get(url)
        if preview is None or not preview.title:
            return None
        return preview


def _fetchable(url: str) -> bool:
    """Check scheme and obviously nonglobal hosts offline. Only production resolves addresses."""
    scheme, _, rest = url.partition("://")
    if scheme not in ("http", "https"):
        return False
    host = rest.split("/")[0].split(":")[0].lower()
    private = ("localhost", "127.", "10.", "192.168.", "169.254.", "0.")
    return not (host.startswith(private) or host.endswith(".local"))


class FakeComputeBackend:
    """Default to immediate success. Script running polls to exercise both timing paths without
    timers and record each launch with its assigned ID."""

    def __init__(self) -> None:
        self._results: dict[str, JobResult] = {}
        self._polls_before_done: dict[str, int] = {}
        self.launched: list[dict[str, Any]] = []
        self.cancelled: list[str] = []
        self._next_id = 1

    async def launch(self, *, request: LaunchRequest) -> str:
        job_id = f"job_{self._next_id:06d}"
        self._next_id += 1
        self.launched.append({
            "task": request.task, "artifact_id": request.artifact_id,
            "context": request.context, "job_id": job_id, "request": request,
        })
        self._results.setdefault(
            job_id,
            JobResult(
                status=JobStatus.SUCCEEDED,
                url="https://portal.example.net/artifacts/fake",
                summary="done",
            ),
        )
        self._polls_before_done.setdefault(job_id, 0)
        return job_id

    def set_result(self, *, job_id: str, result: JobResult, polls_before_done: int = 0) -> None:
        self._results[job_id] = result
        self._polls_before_done[job_id] = polls_before_done

    async def cancel(self, *, job_id: str) -> None:
        self.cancelled.append(job_id)

    async def poll(self, *, job_id: str) -> JobResult:
        if job_id not in self._results:
            return JobResult(status=JobStatus.FAILED, error="unknown job_id")
        if self._polls_before_done[job_id] > 0:
            self._polls_before_done[job_id] -= 1
            return JobResult(status=JobStatus.RUNNING)
        return self._results[job_id]


class FakeComputeJobStore:

    def __init__(self) -> None:
        self._jobs: dict[UUID, ComputeJob] = {}

    async def create(self, job: ComputeJob) -> None:
        if job.id in self._jobs:
            raise ValueError("compute job already exists")
        self._jobs[job.id] = normalise_compute_job(job)

    async def get(self, job_id: UUID) -> ComputeJob | None:
        return self._jobs.get(job_id)

    async def pending(self, *, limit: int) -> list[ComputeJob]:
        rows = [j for j in self._jobs.values() if j.state is ComputeJobState.PENDING]
        rows.sort(key=lambda j: (j.created_at, str(j.id)))
        return rows[:limit]

    async def room_jobs(
        self, *, platform: str, conversation_id: str, kind: str, limit: int,
    ) -> list[ComputeJob]:
        rows = [
            j for j in self._jobs.values()
            if (j.platform, j.conversation_id, j.kind) == (platform, conversation_id, kind)
        ]
        rows.sort(key=lambda j: (j.created_at, str(j.id)), reverse=True)
        return rows[:limit]

    async def kind_since(self, *, kind: str, since: Any) -> list[ComputeJob]:
        floor = ensure_utc_job(since, field="since")
        rows = [j for j in self._jobs.values() if j.kind == kind and j.created_at >= floor]
        rows.sort(key=lambda j: (j.created_at, str(j.id)))
        return rows

    async def set_checkpoint(self, backend_job_id: str, checkpoint: Any, at: Any) -> bool:
        stamp = ensure_utc_job(at, field="checkpoint_at")
        for job_id, job in self._jobs.items():
            if job.backend_job_id == backend_job_id and job.state is ComputeJobState.PENDING:
                self._jobs[job_id] = replace(
                    job, checkpoint={k: list(v) if isinstance(v, (list, tuple)) else v
                                     for k, v in checkpoint.items()},
                    checkpoint_at=stamp,
                )
                return True
        return False

    async def claim(self, job_id: UUID) -> bool:
        job = self._jobs.get(job_id)
        if job is None or job.state is not ComputeJobState.PENDING:
            return False
        self._jobs[job_id] = replace(job, state=ComputeJobState.FIRING)
        return True

    async def mark(
        self, job_id: UUID, state: ComputeJobState, *,
        completed_at: Any = None, result_url: str | None = None,
        result_summary: str | None = None, error: str | None = None,
        failure_reason: str | None = None, result_report: str | None = None,
        result_document_ids: tuple[str, ...] | None = None,
        trace_id: str | None = None,
        checkpoint: Any = None, checkpoint_at: Any = None,
    ) -> bool:
        job = self._jobs.get(job_id)
        if job is None:
            return False
        validated_completed_at = (
            None if completed_at is None
            else ensure_utc_job(completed_at, field="completed_at")
        )
        self._jobs[job_id] = replace(
            job, state=state,
            completed_at=validated_completed_at if completed_at is not None else job.completed_at,
            result_url=result_url if result_url is not None else job.result_url,
            result_summary=result_summary if result_summary is not None else job.result_summary,
            error=error if error is not None else job.error,
            failure_reason=(
                failure_reason if failure_reason is not None else job.failure_reason
            ),
            result_report=result_report if result_report is not None else job.result_report,
            result_document_ids=(
                tuple(result_document_ids) if result_document_ids
                else job.result_document_ids
            ),
            trace_id=trace_id if trace_id is not None else job.trace_id,
            checkpoint=(
                {k: list(v) if isinstance(v, (list, tuple)) else v
                 for k, v in checkpoint.items()}
                if checkpoint is not None else job.checkpoint
            ),
            checkpoint_at=(
                ensure_utc_job(checkpoint_at, field="checkpoint_at")
                if checkpoint is not None and checkpoint_at is not None else job.checkpoint_at
            ),
        )
        return True

    async def sweep_firing(self, *, now: Any) -> list[ComputeJob]:
        return self._sweep(
            ComputeJobState.FIRING, now, "swept at boot: process crashed mid-delivery", "lost",
        )

    async def sweep_pending(
        self, *, now: Any, keep_kinds: frozenset[str] = frozenset(),
    ) -> list[ComputeJob]:
        return self._sweep(
            ComputeJobState.PENDING, now,
            "swept at boot: lost track of this job across a restart", "lost",
            keep_kinds=keep_kinds,
        )

    def _sweep(
        self, state: ComputeJobState, now: Any, error: str, reason: str,
        *, keep_kinds: frozenset[str] = frozenset(),
    ) -> list[ComputeJob]:
        """Return swept rows, not a count: boot recovery tells each requester it lost their job."""
        stamp = ensure_utc_job(now, field="now")
        swept: list[ComputeJob] = []
        for job_id, job in list(self._jobs.items()):
            if job.state is state and job.kind not in keep_kinds:
                updated = replace(
                    job, state=ComputeJobState.FAILED, completed_at=stamp, error=error,
                    failure_reason=reason,
                )
                self._jobs[job_id] = updated
                swept.append(updated)
        return swept

    async def aclose(self) -> None:
        pass


class FakeToolCallLogStore:

    def __init__(self) -> None:
        self._entries: list[ToolCallLogEntry] = []

    async def append(self, entry: ToolCallLogEntry) -> None:
        self._entries.append(normalise_tool_call_log_entry(entry))

    async def recent(
        self, *, conversation_id: str, since: datetime, limit: int,
    ) -> list[ToolCallLogEntry]:
        rows = [
            e for e in self._entries
            if e.conversation_id == conversation_id and e.created_at >= since
        ]
        rows.sort(key=lambda e: e.created_at, reverse=True)
        return rows[:limit]


class FakeComputerExportStore:
    """A recording failure follows an actual export and still requires a reply. An unreadable owner
    must prevent revision."""

    def __init__(self) -> None:
        self.exports: list[ComputerExport] = []
        self.fail_record = False
        self.fail_read = False

    async def record(self, export: ComputerExport) -> None:
        if self.fail_record:
            raise RuntimeError("fake computer_exports record failure")
        if any(e.id == export.id for e in self.exports):
            raise RuntimeError("duplicate id")
        self.exports.append(normalise_export(export))

    async def for_artifact(self, *, artifact_id: str) -> ComputerExport | None:
        if self.fail_read:
            raise RuntimeError("fake computer_exports read failure")
        rows = [e for e in self.exports if e.artifact_id == artifact_id]
        rows.sort(key=lambda e: (e.created_at, str(e.id)))
        return rows[0] if rows else None

    def _shared(self, rooms: frozenset[tuple[str, str]]) -> list[ComputerExport]:
        if self.fail_read:
            raise RuntimeError("fake computer_exports read failure")
        return [e for e in self.exports if e.destination in SHARED_DESTINATIONS
                and (e.platform, e.conversation_id) in rooms]

    async def list_shared(
        self, *, rooms: frozenset[tuple[str, str]], limit: int, offset: int, query: str = "",
    ) -> SharedPage:
        newest: dict[str, ComputerExport] = {}
        for e in sorted(self._shared(rooms), key=lambda e: (e.created_at, e.id.int)):
            newest[e.artifact_id or str(e.id)] = e
        needle = normalize_query(query).lower()
        rows = [e for e in newest.values() if needle in e.title.lower()]
        rows.sort(key=lambda e: (-e.created_at.timestamp(), str(e.id)))
        limit, offset = max(limit, 0), max(offset, 0)
        return SharedPage(items=tuple(rows[offset:offset + limit]), total=len(rows))

    async def shared_link(
        self, *, artifact_id: str, rooms: frozenset[tuple[str, str]],
    ) -> ComputerExport | None:
        rows = [e for e in self._shared(rooms)
                if e.destination == "link" and e.artifact_id == artifact_id]
        return max(rows, key=lambda e: (e.created_at, e.id.int)) if rows else None

    async def shared_attachment(
        self, *, export_id: UUID, rooms: frozenset[tuple[str, str]],
    ) -> ComputerExport | None:
        return next((e for e in self._shared(rooms)
                     if e.destination == "chat" and e.id == export_id), None)


class FakeComputerEventStore:
    """Keep operation and phase unique. Failed start recording blocks execution, while failed finish
    recording still requires an answer."""

    def __init__(self, *, sessions: FakeComputerSessionStore | None = None) -> None:
        self._sessions = sessions
        self.events: list[ComputerEvent] = []
        self.fail: set[str] = set()
        # Set to an unset `asyncio.Event` to make a `finished` append wait on
        # it: a slow write a second cancellation can land on.
        self.hold_finished: asyncio.Event | None = None

    async def append(self, event: ComputerEvent) -> None:
        if event.phase == "finished" and self.hold_finished is not None:
            await self.hold_finished.wait()
        if event.phase in self.fail:
            raise RuntimeError("fake computer_events append failure")
        if any((e.operation_id, e.phase) == (event.operation_id, event.phase)
               for e in self.events):
            raise RuntimeError("duplicate (operation_id, phase)")
        self.events.append(normalise_computer_event(event))

    async def orphaned_starts(self, *, older_than: datetime, limit: int) -> list[ComputerEvent]:
        done = {e.operation_id for e in self.events if e.phase == "finished"}
        rows = [e for e in self.events if e.phase == "started"
                and e.operation_id not in done and e.created_at < older_than]
        rows.sort(key=lambda e: e.created_at)
        return rows[:limit]

    def finished(self) -> list[ComputerEvent]:
        """The `finished` rows, in order: what a test asserts outcomes on."""
        return [e for e in self.events if e.phase == "finished"]

    async def for_scope(self, *, scope: str, since: datetime, limit: int) -> list[ComputerEvent]:
        scopes = {scope}
        if self._sessions is not None:
            scopes.update(s.scope for s in self._sessions.sessions.values()
                          if s.workspace_scope == scope)
        rows = [e for e in self.events if e.scope in scopes and e.created_at >= since]
        return sorted(rows, key=lambda e: e.created_at, reverse=True)[:limit]

    async def for_session(self, *, session_id: UUID, limit: int) -> list[ComputerEvent]:
        rows = [e for e in self.events if e.session_id == session_id]
        rows.sort(key=lambda e: e.created_at, reverse=True)
        return rows[:limit]

    async def recent(
        self, *, conversation_id: str, since: datetime, limit: int,
        platform: str | None = None,
    ) -> list[ComputerEvent]:
        rows = [
            e for e in self.events
            if e.conversation_id == conversation_id and e.created_at >= since
            and (platform is None or e.platform == platform)
        ]
        rows.sort(key=lambda e: e.created_at, reverse=True)
        return rows[:limit]


class FakeComputerSessionStore:
    """Allow one open session per scope. Expire by comparing last activity and preserve history. A
    simulated outage raises on every call."""

    def __init__(self) -> None:
        self.sessions: dict[UUID, ComputerSession] = {}
        self.fail = False

    def _check(self) -> None:
        if self.fail:
            raise RuntimeError("fake computer_sessions failure")

    async def continue_or_open(
        self, *, platform: str, conversation_id: str, scope: str, objective: str,
        actor: str, tag_id: str, now: datetime, open_new: bool = True,
    ) -> tuple[ComputerSession, bool] | None:
        self._check()
        now = ensure_utc_event(now, field="now")
        for sid, s in sorted(self.sessions.items(),
                             key=lambda item: (item[1].last_activity_at, item[0].int),
                             reverse=True):
            if s.workspace_scope == scope and s.status == OPEN:
                touched = replace(s, updated_at=max(s.updated_at, now),
                                  last_activity_at=max(s.last_activity_at, now))
                self.sessions[sid] = touched
                return touched, False
        if not open_new:
            return None
        opened = normalise_session(ComputerSession(
            id=uuid4(), platform=platform, conversation_id=conversation_id, scope=scope,
            objective=objective, status=OPEN, created_at=now, updated_at=now,
            last_activity_at=now, actor=actor, created_by_tag=tag_id,
        ))
        self.sessions[opened.id] = opened
        return opened, True

    async def open_sessions(self, *, limit: int) -> list[ComputerSession]:
        self._check()
        rows = sorted((s for s in self.sessions.values() if s.status == OPEN),
                      key=lambda s: s.last_activity_at)
        return rows[:limit]

    async def for_scope(self, *, scope: str, limit: int) -> list[ComputerSession]:
        self._check()
        rows = sorted(
            (s for s in self.sessions.values()
             if s.workspace_scope == scope),
            key=lambda s: s.last_activity_at, reverse=True,
        )
        return rows[:limit]

    async def note_resources(
        self, session_id: UUID, *, tmux: Sequence[str], now: datetime,
    ) -> None:
        self._check()
        s = self.sessions.get(session_id)
        if s is None or s.status != OPEN:
            return
        held = list(s.held_tmux)
        merged = held + [n for n in dict.fromkeys(tmux) if n not in held]
        if merged == held:
            return
        self.sessions[session_id] = replace(
            s, stopped_at_detail={**s.stopped_at_detail, "tmux": merged[:20]},
            updated_at=max(s.updated_at, ensure_utc_event(now, field="now")),
        )

    async def expire(
        self, session_id: UUID, *, seen_last_activity_at: datetime, reason: str,
        now: datetime,
    ) -> ComputerSession | None:
        self._check()
        s = self.sessions.get(session_id)
        seen = ensure_utc_event(seen_last_activity_at, field="seen_last_activity_at")
        if s is None or s.status != OPEN or s.last_activity_at != seen:
            return None
        now = ensure_utc_event(now, field="now")
        expired = replace(s, status=EXPIRED, expired_at=now, expired_reason=reason,
                          updated_at=max(s.updated_at, now))
        self.sessions[session_id] = expired
        return expired


class FakeSocialProvider:
    """Reserve nothing_found for served pairs. Unrouted pairs and outages are unavailable because no
    lookup could establish absence. Ordered calls expose routing and unintended failover."""

    def __init__(
        self,
        answers: dict[tuple[str, str], dict[str, Any]] | None = None,
        *,
        serves: frozenset[tuple[str, str]] | None = None,
        unavailable: bool = False,
    ) -> None:
        self.answers = dict(answers or {})
        # Defaults to whatever it has an answer for, so the common case needs
        # one argument; pass `serves` explicitly to model a backend that
        # legitimately has nothing to return for a verb it does serve.
        self.serves = serves if serves is not None else frozenset(self.answers)
        self.unavailable = unavailable
        self.calls: list[tuple[str, str, str, int]] = []

    async def read(self, *, platform: str, what: str, target: str, limit: int) -> dict[str, Any]:
        self.calls.append((platform, what, target, limit))
        if self.unavailable or (platform, what) not in self.serves:
            return {
                "status": "unavailable",
                "note": "I couldn't read that just now. Say so — don't answer "
                        "as if you'd checked.",
            }
        answer = self.answers.get((platform, what))
        if answer is None:
            return {"status": "nothing_found"}
        return dict(answer)


class FakeSocialSubjectIndex:
    """Return an empty set for unknown people and all IDs for ambiguity. Never guess a handle or
    risk reading someone else's stories. Separate reach refusals from outages, fail closed and
    record asks to verify refusal before network access."""

    def __init__(
        self,
        igids: dict[str, str | frozenset[str]] | None = None,
        *,
        out_of_reach: frozenset[str] = frozenset(),
        unavailable: bool = False,
        social_off: frozenset[str] = frozenset(),
        units: dict[str, frozenset[str]] | None = None,
    ) -> None:
        self.social_off, self.units = social_off, units or {}
        # One igid or several per person, normalised to sets.
        self.igids: dict[str, frozenset[str]] = {
            pid: frozenset({held}) if isinstance(held, str) else frozenset(held)
            for pid, held in (igids or {}).items()
        }
        self.out_of_reach = out_of_reach
        self.unavailable = unavailable
        self.asked: list[str] = []

    async def igids_for(self, *, person_id: str) -> frozenset[str] | None:
        self.asked.append(person_id)
        if self.unavailable:
            return None
        return self.igids.get(person_id, frozenset())

    async def is_tier_zero(self, *, person_id: str) -> bool:
        if self.unavailable:
            return False
        return person_id in self.igids and person_id not in self.out_of_reach

    async def listed_in_unit(self, *, person_id: str, unit: str) -> bool:
        return not self.unavailable and person_id in self.units.get(unit, frozenset())

    async def person_for_igid(self, *, igid: str) -> str | None:
        if self.unavailable:
            return None
        return next((pid for pid, held in self.igids.items() if igid in held), None)

    async def members(self) -> frozenset[str] | None:
        """Every person `is_tier_zero` answers True for, less `social_off`."""
        if self.unavailable:
            return None
        return frozenset(self.igids) - self.out_of_reach - self.social_off


class FakeInstagramAccountLookup:
    """Match exactly under ASCII case folding after ignoring one leading @. Distinguish absence from
    bridge failure and record lookups to prove refusals happen first."""

    def __init__(
        self, accounts: dict[str, str] | None = None, *, unavailable: bool = False,
    ) -> None:
        self.accounts = {name.lower(): igid for name, igid in (accounts or {}).items()}
        self.unavailable = unavailable
        self.asked: list[str] = []

    async def igid_for_username(self, *, username: str) -> UsernameLookup:
        self.asked.append(username)
        if self.unavailable:
            return UsernameLookup("unavailable")
        igid = self.accounts.get(username.strip().removeprefix("@").lower())
        return UsernameLookup("found", igid) if igid else UsernameLookup("none")


class FakeBrowserRunner:
    """`BrowserRunner` that answers a set outcome and records every call
    (scope, objective, start_url), for the `web_browse` tool's tests."""

    def __init__(self, outcome: BrowseOutcome | None = None) -> None:
        self.outcome = outcome or BrowseOutcome(status="ok", answer="done", steps=1)
        self.calls: list[tuple[str, str, str | None, UUID | None]] = []

    async def browse(self, *, scope: str, objective: str,
                     start_url: str | None = None,
                     task_id: UUID | None = None,
                     record: object = None) -> BrowseOutcome:
        self.calls.append((scope, objective, start_url, task_id))
        return self.outcome


class FakeSandboxRuntime:
    """Match computerd file rules, increasing mtimes and hidden dot paths. Commands never execute
    and default to empty success. Start tmux explicitly, with None for unknown listings. No file
    deletion or job killing."""

    def __init__(self, *, clock: Callable[[], datetime] | None = None) -> None:
        self.files_by_scope: dict[str, dict[str, bytes]] = {}
        self.mtimes: dict[str, dict[str, datetime]] = {}
        self.tmux_by_scope: dict[str, dict[str, TmuxSession]] = {}
        self.tmux_unknown = False
        # Processes a scope's user owns, as computerd reads them from /proc:
        # only what a test starts with `start_process` (the fake runs
        # nothing). `processes_unknown = True` is a /proc it cannot read.
        self.processes_by_scope: dict[str, list[ScopeProcess]] = {}
        self.processes_unknown = False
        self._clock = clock or (lambda: datetime.now(UTC))
        self._last_mtime: datetime | None = None
        self.runs: list[tuple[str, str]] = []
        # Every `run` call as it arrived, refused ones included: what a test
        # reads to see the timeout and the reserved `limits` slot.
        self.run_calls: list[dict[str, object]] = []
        self.down = False
        # Set to an unset `asyncio.Event` to make `run` wait on it: a slow
        # command a test can cancel mid-call.
        self.hold: asyncio.Event | None = None
        self._scripted: dict[str, RunResult] = {}

    def script(self, command: str, result: RunResult) -> None:
        self._scripted[command] = result

    def _refusal(self, scope: str, path: str | None = None) -> SandboxStatus | None:
        if self.down:
            return SandboxStatus.UNAVAILABLE
        if not re.fullmatch(r"[0-9a-f]{16,64}", scope):
            return SandboxStatus.DENIED
        if path is not None and _fake_path(path) is None:
            return SandboxStatus.DENIED
        return None

    async def run(
        self, *, scope: str, command: str, timeout_s: float,
        limits: Mapping[str, int] | None = None,
    ) -> RunResult:
        self.run_calls.append({"scope": scope, "command": command,
                               "timeout_s": timeout_s, "limits": limits})
        if (refusal := self._refusal(scope)) is not None:
            return RunResult(status=refusal, reason="fake refusal")
        self.runs.append((scope, command))
        if self.hold is not None:
            await self.hold.wait()
        return self._scripted.get(command, RunResult(status=SandboxStatus.OK, exit_code=0))

    async def read(
        self, *, scope: str, path: str, offset: int = 0, limit: int | None = None,
    ) -> FileResult:
        if (refusal := self._refusal(scope, path)) is not None:
            return FileResult(status=refusal, reason="fake refusal")
        if (conflict := self._conflict(scope, path, reading=True)) is not None:
            return FileResult(status=conflict, reason="fake conflict")
        data = self.files_by_scope.get(scope, {}).get(_fake_path(path) or "")
        if data is None:
            return FileResult(status=SandboxStatus.NOTHING_FOUND, reason="no such file")
        digest = hashlib.sha256(data).hexdigest()
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            return FileResult(status=SandboxStatus.OK, binary=True, size=len(data), sha256=digest)
        lines = text.splitlines(keepends=True)
        chosen = "".join(lines[max(offset, 0):])
        # computerd's rule: absent or not positive means its ceiling.
        cap = limit if limit is not None and limit > 0 else FAKE_MAX_READ_CHARS
        cap = min(cap, FAKE_MAX_READ_CHARS)
        return FileResult(
            status=SandboxStatus.OK, content=chosen[:cap], size=len(data), sha256=digest,
            truncated=len(chosen) > cap, lines_total=len(lines),
        )

    async def write_text(self, *, scope: str, path: str, content: str) -> OpResult:
        return await self.put(scope=scope, path=path, data=content.encode("utf-8"))

    async def edit(self, *, scope: str, path: str, old: str, new: str) -> OpResult:
        if (refusal := self._refusal(scope, path)) is not None:
            return OpResult(status=refusal, reason="fake refusal")
        if not old:
            return OpResult(status=SandboxStatus.DENIED, reason="old must be non-empty")
        key = _fake_path(path) or ""
        data = self.files_by_scope.get(scope, {}).get(key)
        if data is None:
            return OpResult(status=SandboxStatus.NOTHING_FOUND, reason="no such file")
        text = data.decode("utf-8")
        count = text.count(old)
        if count == 0:
            return OpResult(status=SandboxStatus.NOTHING_FOUND, reason="old text not found")
        if count > 1:
            return OpResult(
                status=SandboxStatus.DENIED, reason=f"old text matches {count} places",
            )
        return await self.put(scope=scope, path=path, data=text.replace(old, new, 1).encode())

    async def files(self, *, scope: str, pattern: str = "**/*") -> ListResult:
        if (refusal := self._refusal(scope)) is not None:
            return ListResult(status=refusal, reason="fake refusal")
        entries = tuple(
            FileEntry(path=p, size=len(d))
            for p, d in sorted(self.files_by_scope.get(scope, {}).items())
            if _fake_matches(p, pattern)
        )
        status = SandboxStatus.OK if entries else SandboxStatus.NOTHING_FOUND
        return ListResult(status=status, entries=entries)

    async def fetch(self, *, scope: str, path: str, max_bytes: int) -> BytesResult:
        if (refusal := self._refusal(scope, path)) is not None:
            return BytesResult(status=refusal, reason="fake refusal")
        data = self.files_by_scope.get(scope, {}).get(_fake_path(path) or "")
        if data is None:
            return BytesResult(status=SandboxStatus.NOTHING_FOUND, reason="no such file")
        if len(data) > max_bytes:
            return BytesResult(status=SandboxStatus.DENIED, reason="file is over the cap")
        digest = hashlib.sha256(data).hexdigest()
        return BytesResult(status=SandboxStatus.OK, data=data, sha256=digest)

    async def put(self, *, scope: str, path: str, data: bytes) -> OpResult:
        if (refusal := self._refusal(scope, path)) is not None:
            return OpResult(status=refusal, reason="fake refusal")
        if (conflict := self._conflict(scope, path, reading=False)) is not None:
            return OpResult(status=conflict, reason="fake conflict")
        stored = self.files_by_scope.setdefault(scope, {})
        key = _fake_path(path) or ""
        before = stored.get(key)
        stored[key] = data
        self.mtimes.setdefault(scope, {})[key] = self._stamp()
        digest = hashlib.sha256(data).hexdigest()
        return OpResult(
            status=SandboxStatus.OK, size=len(data), sha256=digest,
            previous_sha256=hashlib.sha256(before).hexdigest() if before is not None else None,
        )

    def start_tmux(
        self, scope: str, name: str, *, running: bool = True,
        created: datetime | None = None,
    ) -> None:
        self.tmux_by_scope.setdefault(scope, {})[name] = TmuxSession(
            name=name, created=created or self._clock(), attached=False, running=running,
        )

    def start_process(
        self, scope: str, command: str, *, pid: int | None = None,
        started: datetime | None = None,
    ) -> None:
        """A process owned by `scope`'s user, running until `stop_process`
        (a `nohup … &` job: no tmux session)."""
        procs = self.processes_by_scope.setdefault(scope, [])
        at = started or self._clock()
        procs.append(ScopeProcess(
            pid=pid if pid is not None else 1000 + len(procs), command=command[:80],
            started=at, elapsed_seconds=max(0, int((self._clock() - at).total_seconds())),
        ))

    def stop_process(self, scope: str, pid: int) -> None:
        self.processes_by_scope[scope] = [
            p for p in self.processes_by_scope.get(scope, []) if p.pid != pid
        ]

    async def state(self, *, scope: str) -> StateResult:
        if (refusal := self._refusal(scope)) is not None:
            return StateResult(status=refusal, reason="fake refusal")
        stamped = self.mtimes.get(scope, {})
        visible = [
            StateFile(path=p, size=len(d), mtime=stamped[p])
            for p, d in self.files_by_scope.get(scope, {}).items()
            if not any(part.startswith(".") for part in p.split("/"))
            and not any(part in FAKE_STATE_SKIP_DIRS for part in p.split("/")[:-1])
        ]
        visible.sort(key=lambda f: (f.mtime, f.path), reverse=True)
        tmux = None if self.tmux_unknown else tuple(
            sorted(self.tmux_by_scope.get(scope, {}).values(), key=lambda t: t.created)
        )
        procs = sorted(self.processes_by_scope.get(scope, []), key=lambda p: p.started,
                       reverse=True)
        return StateResult(
            status=SandboxStatus.OK, files=tuple(visible[:FAKE_MAX_STATE_FILES]),
            tmux=tmux, tmux_reason="tmux is not installed" if tmux is None else None,
            processes=None if self.processes_unknown else tuple(
                procs[:FAKE_MAX_STATE_PROCESSES]),
            processes_truncated=(not self.processes_unknown
                                 and len(procs) > FAKE_MAX_STATE_PROCESSES),
            processes_reason="/proc could not be read" if self.processes_unknown else None,
        )

    def _stamp(self) -> datetime:
        now = self._clock()
        if self._last_mtime is not None and now <= self._last_mtime:
            now = self._last_mtime + timedelta(microseconds=1)
        self._last_mtime = now
        return now

    def _conflict(self, scope: str, path: str, *, reading: bool) -> SandboxStatus | None:
        """Reject file ancestors and directory targets because paths cannot be both."""
        key = _fake_path(path) or ""
        stored = self.files_by_scope.get(scope, {})
        parts = key.split("/")
        if any("/".join(parts[:i]) in stored for i in range(1, len(parts))):
            return SandboxStatus.DENIED
        if any(other.startswith(key + "/") for other in stored):
            return SandboxStatus.DENIED
        return None

def _fake_matches(rel: str, pattern: str) -> bool:
    """computerd's `_matches`: no pattern, `*`, `**` or `**/*` list everything."""
    if pattern in ("", "*", "**", "**/*"):
        return True
    name = rel.rsplit("/", 1)[-1]
    if fnmatch.fnmatch(rel, pattern) or fnmatch.fnmatch(name, pattern):
        return True
    return pattern.startswith("**/") and fnmatch.fnmatch(rel, pattern[3:])

FAKE_MAX_READ_CHARS = 200_000  # computerd's MAX_READ_CHARS
FAKE_MAX_STATE_FILES = 50  # computerd's MAX_STATE_FILES
FAKE_MAX_STATE_PROCESSES = 20  # computerd's MAX_STATE_PROCESSES
FAKE_STATE_SKIP_DIRS = frozenset({"node_modules", "__pycache__"})  # STATE_SKIP_DIRS


def _fake_path(path: str) -> str | None:
    """Require relative paths confined after normalization, as computerd does."""
    if not path or path.startswith("/") or "\x00" in path:
        return None
    parts = [p for p in path.split("/") if p not in ("", ".")]
    if not parts or ".." in parts:
        return None
    return "/".join(parts)


class FakeDocumentStore:
    """Match SQL visibility, revision checks and ordering. Use a counter so writes never tie and
    newest-first ordering is deterministic."""

    def __init__(self) -> None:
        self._rooms: dict[UUID, tuple[str, str, str, datetime]] = {}
        self._revisions: dict[UUID, list[tuple[RevisionIn, datetime]]] = {}
        # Append-only, like `document_state`: the latest entry is the state, none is active.
        self._states: dict[UUID, list[tuple[DocumentState, str]]] = {}
        self._tick = 0

    def _state(self, document_id: UUID) -> DocumentState:
        changes = self._states.get(document_id)
        return changes[-1][0] if changes else "active"

    def _state_by(self, document_id: UUID) -> str:
        changes = self._states.get(document_id)
        return changes[-1][1] if changes else ""

    def _now(self) -> datetime:
        self._tick += 1
        return datetime(2026, 10, 1, tzinfo=UTC) + timedelta(microseconds=self._tick)

    def _stored(self, document_id: UUID, before_ms: int | None = None) -> StoredDocument | None:
        head = self._rooms.get(document_id)
        if head is None:
            return None
        platform, conversation_id, created_by, created_at = head
        known = [(i, r, at) for i, (r, at) in enumerate(self._revisions[document_id], 1)
                 if before_ms is None or at.timestamp() * 1000 <= before_ms]
        if not known:
            return None
        number, revision, recorded_at = known[-1]
        return StoredDocument(
            summary=DocumentSummary(
                id=document_id, platform=platform, conversation_id=conversation_id,
                created_by=created_by, title=revision.title, revision=number,
                created_at=created_at, updated_at=recorded_at,
                state=self._state(document_id),
                state_by=self._state_by(document_id),
            ),
            spec=json.loads(json.dumps(revision.spec)), text=revision.text,
            sha256=revision.sha256, media=tuple(revision.media),
            written_by=revision.written_by,
        )

    @staticmethod
    def _sees(summary: DocumentSummary, person_id: str | DocumentAuthority,
              rooms: frozenset[RoomKey]) -> bool:
        from nora.domain.documents import may_read
        return may_read(summary, person_id, rooms)

    async def create(
        self, *, document_id: UUID, platform: str, conversation_id: str, created_by: str,
        revision: RevisionIn,
    ) -> StoredDocument:
        if document_id in self._rooms:
            raise DocumentExistsError(str(document_id))
        now = self._now()
        self._rooms[document_id] = (platform, conversation_id, created_by, now)
        self._revisions[document_id] = [(revision, now)]
        stored = self._stored(document_id)
        if stored is None:
            raise RuntimeError("unreachable: the document was just written")
        return stored

    async def add_revision(
        self, *, document_id: UUID, base_revision: int, revision: RevisionIn
    ) -> RevisionOutcome:
        if document_id not in self._rooms:
            return RevisionOutcome("not_found")
        if self._state(document_id) != "active":
            return RevisionOutcome("not_active")
        if len(self._revisions[document_id]) != base_revision:
            return RevisionOutcome("conflict")
        self._revisions[document_id].append((revision, self._now()))
        return RevisionOutcome("ok", self._stored(document_id))

    async def set_state(self, *, document_id: UUID, state: DocumentState, set_by: str) -> bool:
        if document_id not in self._rooms:
            return False
        self._states.setdefault(document_id, []).append((state, set_by))
        return True

    async def get(self, *, document_id: UUID) -> StoredDocument | None:
        return self._stored(document_id)

    def set_by_of(self, document_id: UUID) -> list[str]:
        """Who made each change of state, oldest first: what a test reads to show a
        change was the forget's, not a person's (the SQL store's `document_state.set_by`)."""
        return [by for _, by in self._states.get(document_id, [])]

    async def history(self, *, document_id: UUID) -> tuple[RevisionRecord, ...]:
        return tuple(
            RevisionRecord(
                revision=i, title=r.title, sha256=r.sha256, written_by=r.written_by,
                recorded_at=at, media=tuple(r.media),
            )
            for i, (r, at) in enumerate(self._revisions.get(document_id, []), start=1)
        )

    async def revision(self, *, document_id: UUID, revision: int) -> StoredRevision | None:
        revisions = self._revisions.get(document_id, [])
        if not 1 <= revision <= len(revisions):
            return None
        r, at = revisions[revision - 1]
        return StoredRevision(
            revision=revision, title=r.title, spec=json.loads(json.dumps(r.spec)), text=r.text,
            sha256=r.sha256, media=tuple(r.media), written_by=r.written_by, recorded_at=at,
        )

    async def list_visible(
        self, *, person_id: str | DocumentAuthority, rooms: frozenset[RoomKey],
        limit: int, offset: int,
        state: ListedState = "active", query: str = "",
    ) -> VisiblePage:
        listed = "archived" if state == "archived" else "active"
        # `lower()`, not `casefold()`: Postgres ILIKE folds with lower(), and casefold maps
        # "ß" to "ss" where lower does not, so a query would match here and not there.
        needle = normalize_query(query).lower()
        seen = [
            d.summary for doc_id in self._rooms
            if (d := self._stored(doc_id)) is not None
            and self._sees(d.summary, person_id, rooms)
            and d.summary.state == listed
            and (not needle or needle in normalize_query(d.summary.title).lower()
                 or needle in normalize_query(d.text).lower())
        ]
        seen.sort(key=lambda s: (-s.updated_at.timestamp(), str(s.id)))
        # The same bounds as `SqlDocumentStore.list_visible`.
        limit = min(max(limit, 0), 1_000)
        offset = min(max(offset, 0), 2**31 - 1)
        return VisiblePage(items=tuple(seen[offset : offset + limit] if limit > 0 else ()),
                           total=len(seen))

    async def list_room(
        self, *, platform: str, conversation_ids: frozenset[str], limit: int,
        person_id: str | DocumentAuthority, rooms: frozenset[RoomKey],
        states: tuple[DocumentState, ...] = ("active",),
    ) -> tuple[DocumentSummary, ...]:
        before_ms = person_id.as_of_ms if isinstance(person_id, DocumentAuthority) else None
        seen = [
            d.summary for doc_id in self._rooms
            if (d := self._stored(doc_id, before_ms)) is not None
            and d.summary.platform == platform
            and d.summary.conversation_id in conversation_ids
            and d.summary.state in states
            and self._sees(d.summary, person_id, rooms)
        ]
        seen.sort(key=lambda s: (-s.updated_at.timestamp(), str(s.id)))
        limit = min(max(limit, 0), 1_000)
        return tuple(seen[:limit])

    async def get_visible(
        self, *, document_id: UUID, person_id: str | DocumentAuthority, rooms: frozenset[RoomKey]
    ) -> StoredDocument | None:
        stored = self._stored(document_id)
        if (
            stored is None
            or stored.summary.state == "deleted"
            or not self._sees(stored.summary, person_id, rooms)
        ):
            return None
        return stored

    async def find_by_handle(self, *, handle: str, limit: int = 10) -> tuple[StoredDocument, ...]:
        if not is_handle(handle):
            return ()
        found = sorted(
            (s for doc_id in self._rooms if doc_id.hex.startswith(handle)
             if (s := self._stored(doc_id)) is not None),
            key=lambda s: str(s.summary.id),
        )
        return tuple(found[: min(max(limit, 0), 1_000)])

    async def get_visible_by_handle(
        self, *, handle: str, person_id: str | DocumentAuthority, rooms: frozenset[RoomKey]
    ) -> StoredDocument | None:
        if not is_handle(handle):
            return None
        seen = [
            stored
            for document_id in self._rooms
            if document_id.hex.startswith(handle)
            and (stored := self._stored(document_id)) is not None
            and stored.summary.state != "deleted"
            and self._sees(stored.summary, person_id, rooms)
        ]
        return seen[0] if len(seen) == 1 else None

    async def aclose(self) -> None:
        return None


class FakeScopeEndpoints:
    """`ScopeEndpoints` over an in-memory map a test sets:
    `by_scope[scope] = ScopedEndpoint(...)`; a scope with no entry is
    unresolvable (unavailable), never routed elsewhere."""

    def __init__(self) -> None:
        self.by_scope: dict[str, ScopedEndpoint] = {}

    async def resolve(self, scope: str):
        return self.by_scope.get(scope)

    async def registered(self) -> tuple[str, ...]:
        return tuple(sorted(self.by_scope))


class FakeComputerTaskStore:
    """Claim only queued rows and finish only running rows. Cancel queued jobs but flag running
    jobs. File deferred jobs and stamp delivery atomically to mirror the shared transaction."""

    def __init__(self, *, clock: Callable[[], datetime] | None = None,
                 outbox: Any = None) -> None:
        self.rows: dict[UUID, ComputerTask] = {}
        self._clock = clock or (lambda: datetime.now(UTC))
        self._scope_locks: dict[str, asyncio.Lock] = {}
        self._outbox = outbox
        self.filed_jobs: list[Any] = []
        self._delivery_lock = asyncio.Lock()

    def _save(self, task: ComputerTask) -> ComputerTask:
        self.rows[task.id] = task
        return task

    async def enqueue(self, task: ComputerTask) -> ComputerTask:
        return self._save(task)

    async def get(self, task_id: UUID) -> ComputerTask | None:
        return self.rows.get(task_id)

    async def claim(self, task_id: UUID, *, now: datetime) -> ComputerTask | None:
        task = self.rows.get(task_id)
        if task is None or task.status != "queued":
            return None
        return self._save(replace(task, status="running", started_at=now,
                                  updated_at=now))

    async def try_claim_head(self, task_id: UUID, *, now: datetime) -> ComputerTask | None:
        task = self.rows.get(task_id)
        if task is None:
            return None
        # The same serialization the SQL store takes on the scope's
        # advisory lock: two claims of one scope never interleave their
        # check and write.
        async with self._scope_locks.setdefault(task.scope, asyncio.Lock()):
            task = self.rows.get(task_id)
            if task is None or task.status != "queued":
                return None
            blocked = any(
                t.scope == task.scope and (
                    t.status == "running"
                    or (t.status == "queued"
                        and (t.created_at, str(t.id)) < (task.created_at, str(task.id))))
                for t in self.rows.values())
            if blocked:
                return None
            return await self.claim(task_id, now=now)

    async def finish(self, task_id: UUID, *, status: str,
                     result: Mapping[str, Any], now: datetime) -> None:
        task = self.rows.get(task_id)
        if task is None or task.status != "running":
            return
        self._save(replace(task, status=status, result=dict(result),
                           finished_at=now, updated_at=now))

    async def request_cancel(self, task_id: UUID, *, now: datetime) -> ComputerTask | None:
        task = self.rows.get(task_id)
        if task is None or task.status not in ("queued", "running"):
            return task
        if task.status == "queued":
            return self._save(replace(
                task, status="cancelled", cancel_requested_at=now,
                finished_at=now, updated_at=now))
        return self._save(replace(
            task, cancel_requested_at=task.cancel_requested_at or now,
            updated_at=now))

    async def unannounced(self, *, limit: int) -> list[ComputerTask]:
        return [t for t in sorted(self.rows.values(), key=lambda t: t.created_at)
                if t.status == "queued"][:limit]

    async def interrupted(self, *, older_than: datetime, limit: int) -> list[ComputerTask]:
        return [t for t in sorted(self.rows.values(), key=lambda t: t.created_at)
                if t.status == "running"
                and t.started_at is not None and t.started_at < older_than][:limit]

    async def mark_interrupted(self, task_id: UUID, *, now: datetime,
                             reason: str) -> None:
        task = self.rows.get(task_id)
        if task is None or task.status != "running":
            return
        self._save(replace(task, status="interrupted", result={"reason": reason},
                           finished_at=now, updated_at=now))

    async def open_for_scope(self, scope: str, *, limit: int) -> list[ComputerTask]:
        return [t for t in sorted(self.rows.values(), key=lambda t: t.created_at)
                if t.scope == scope and t.status in ("queued", "running")][:limit]

    async def open_scopes(self, *, limit: int) -> list[str]:
        return sorted({t.scope for t in self.rows.values()
                       if t.status in ("queued", "running")})[:limit]

    async def mark_delivered(self, task_id: UUID, *, now: datetime) -> None:
        task = self.rows.get(task_id)
        if task is not None:
            self._save(replace(task, delivered_at=now, updated_at=now))

    async def elect_delivery(self, task_id: UUID, *, now: datetime,
                             job: Any = None) -> ComputerTask | None:
        async with self._delivery_lock:
            task = self.rows.get(task_id)
            if task is None or task.delivered_at is not None \
                    or task.status not in TERMINAL:
                return None
            if job is not None and self._outbox is not None:
                previous = self._outbox._jobs.get(job.id)
                try:
                    await self._outbox.create(job)
                except BaseException:
                    if previous is None:
                        self._outbox._jobs.pop(job.id, None)
                    else:
                        self._outbox._jobs[job.id] = previous
                    raise
            task = self._save(replace(task, delivered_at=now, updated_at=now))
            if job is not None:
                self.filed_jobs.append(job)
            return task

    async def undelivered(self, *, limit: int) -> list[ComputerTask]:
        return [t for t in sorted(
            self.rows.values(), key=lambda t: t.finished_at or t.updated_at)
            if t.status in TERMINAL and t.delivered_at is None][:limit]


class FakeBrowserTabStore:
    """In-memory `BrowserTabStore`; `expire_instance` does the same
    compare-and-set move the SQL store does."""

    def __init__(self) -> None:
        self.rows: dict[UUID, BrowserTab] = {}

    def _save(self, tab: BrowserTab) -> BrowserTab:
        self.rows[tab.id] = tab
        return tab

    async def bind(self, tab: BrowserTab) -> BrowserTab:
        return self._save(tab)

    async def get(self, tab_id: UUID) -> BrowserTab | None:
        return self.rows.get(tab_id)

    async def for_scope(self, scope: str, *, limit: int) -> list[BrowserTab]:
        rows = [t for t in self.rows.values() if t.scope == scope]
        rows.sort(key=lambda t: t.last_activity_at, reverse=True)
        return rows[:limit]

    async def open_for_scope(self, scope: str, *, instance: str) -> list[BrowserTab]:
        return [t for t in self.rows.values()
                if t.scope == scope and t.instance == instance and t.status == "open"]

    async def touch(self, tab_id: UUID, *, now: datetime,
                    url: str = "", title: str = "", segment_id: UUID | None = None) -> None:
        tab = self.rows.get(tab_id)
        if tab is None or tab.status != "open":
            return
        self._save(replace(
            tab, last_activity_at=now,
            last_url=url or tab.last_url, last_title=title or tab.last_title,
            detail={**dict(tab.detail), **({"segment_id": str(segment_id)}
                                         if segment_id is not None else {})}))

    async def set_status(self, tab_id: UUID, *, status: str, now: datetime,
                         reason: str = "") -> None:
        tab = self.rows.get(tab_id)
        if tab is not None:
            detail = {**dict(tab.detail), "close_reason": reason,
                      "closed_at": now.isoformat()}
            self._save(replace(tab, status=status, detail=detail))

    async def open_scopes(self, *, limit: int) -> list[str]:
        return sorted({t.scope for t in self.rows.values()
                       if t.status == "open"})[:limit]

    async def expire_instance(self, *, scope: str, instance: str,
                              now: datetime) -> int:
        stale = [t for t in self.rows.values()
                 if t.scope == scope and t.status == "open"
                 and t.instance != instance]
        for tab in stale:
            self._save(replace(tab, status="expired", detail={
                **dict(tab.detail), "closed_at": now.isoformat(),
                "close_reason": "the VM instance changed"}))
        return len(stale)


class FakeStreamRedis:
    """Track pending entries per consumer group until acknowledgement to preserve at-least-once
    semantics. Reads return immediately."""

    def __init__(self) -> None:
        self.streams: dict[str, list[tuple[str, dict[str, str]]]] = {}
        self.groups: dict[str, set[str]] = {}
        self.pending: dict[tuple[str, str], list[str]] = {}
        self._counter = 0
        self._delivered: set[tuple[str, str]] = set()

    async def xadd(self, stream: str, fields: Mapping[str, Any]) -> str:
        self._counter += 1
        mid = f"{self._counter}-0"
        self.streams.setdefault(stream, []).append(
            (mid, {str(k): str(v) for k, v in fields.items()}))
        return mid

    async def xgroup_create(self, stream: str, group: str, id: str = "0",
                            mkstream: bool = False) -> None:
        if group in self.groups.get(stream, set()):
            raise RuntimeError(f"BUSYGROUP Consumer Group name already exists: {group}")
        self.groups.setdefault(stream, set()).add(group)
        self.streams.setdefault(stream, [])

    async def xreadgroup(self, group: str, consumer: str,
                       streams: Mapping[str, str], count: int = 1,
                       block: int | None = None) -> list:
        out = []
        for stream, after in streams.items():
            if group not in self.groups.get(stream, set()):
                raise RuntimeError(
                    f"NOGROUP No such key '{stream}' or consumer group "
                    f"'{group}' in XREADGROUP with GROUP option")
            if after == "0":
                # Pending entries already delivered to this group, unacked —
                # real XREADGROUP "0" answers these without re-delivering.
                fields = dict(self.streams.get(stream, []))
                ids = [m for m in self.pending.get((stream, group), [])
                       if m in fields]
                if ids:
                    out.append((stream, [(m, fields[m]) for m in ids[:count]]))
                continue
            entries = [(mid, f) for mid, f in self.streams.get(stream, [])
                       if (stream, mid) not in self._delivered]
            for mid, _fields in entries[:count]:
                self._delivered.add((stream, mid))
                self.pending.setdefault((stream, group), []).append(mid)
            if entries:
                out.append((stream, [(mid, f) for mid, f in entries[:count]]))
        return out

    async def xautoclaim(self, stream: str, group: str, consumer: str,
                         min_idle_time: int, start_id: str,
                         count: int = 1) -> tuple:
        ids = self.pending.get((stream, group), [])
        fields = dict(self.streams.get(stream, []))
        claimed = [(mid, fields[mid]) for mid in ids if mid in fields][:count]
        return ("0-0", claimed, [])

    async def xack(self, stream: str, group: str, mid: str) -> int:
        ids = self.pending.get((stream, group), [])
        if mid in ids:
            ids.remove(mid)
            return 1
        return 0

    async def xtrim(self, stream: str, maxlen: int,
                    approximate: bool = True) -> int:
        """Keep at most the newest `maxlen` entries — the real `XTRIM
        MAXLEN ~` the runner calls after acking, bounding a pointer that
        the `computer_tasks` row is always the authority over."""
        entries = self.streams.get(stream, [])
        drop = max(0, len(entries) - maxlen)
        if drop:
            del entries[:drop]
        return drop

    async def scan_iter(self, match: str = "*", count: int = 100):
        import fnmatch as _fn
        for key in list(self.streams):
            if _fn.fnmatch(key, match):
                yield key
