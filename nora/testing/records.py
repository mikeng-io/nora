"""In-memory doubles for the message record and room roster ports."""

from __future__ import annotations

import itertools
import json
from collections.abc import Sequence
from typing import Any

from nora.domain.external_files import external_files_json
from nora.domain.media import (
    TranscriptKind,
    media_json,
    transcript_matches_kind,
)
from nora.domain.models import (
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
    parse_tags_everyone,
    recorded_edit_raw_json,
    recorded_raw_json,
)
from nora.domain.observations import fold_target_reactions, to_row_reactions
from nora.domain.ports import (
    RoomActivity,
    Roster,
)
from nora.testing.blobs import FakeBlobStore as FakeBlobStore
from nora.testing.documents import FakeDocumentStore as FakeDocumentStore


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
            "raw_json": recorded_raw_json(message),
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
            tags_everyone=parse_tags_everyone(
                latest["raw_json"] if latest else r["raw_json"]),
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

    async def append_edit(
        self, *, message_id: int, message: NormalizedMessage, tx_hook: Any = None,
    ) -> None:
        self.edits.append({
            "id": len(self.edits) + 1,
            "message_id": message_id,
            "ts": message.timestamp,
            "body": message.body,
            "raw_json": recorded_edit_raw_json(message),
            # Mirrors `record_insert.edit_mentions_json`.
            "mentions_json": (
                None if message.edit_of is not None and not message.edit_of.mentions_known
                else mentions_json(message.mentions)
            ),
        })
        if tx_hook is not None:
            try:
                await tx_hook(None, message_id)
            except Exception:
                self.edits.pop()
                raise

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
        self, *, platform: str, conversation_id: str, since_ts: int, limit: int,
        as_of_ms: int | None = None,
    ) -> list[TranscriptRow]:
        if self.fail_on_recent:
            raise RuntimeError("db down")
        if limit <= 0:
            return []
        matching = [
            r for r in self.rows
            if (r["platform"], r["conversation_id"]) == (platform, conversation_id)
            and r["ts"] >= since_ts
            and (as_of_ms is None or r["ts"] < as_of_ms + 1)
            and not r["is_nora"] and r["media_json"] is not None
            and r["id"] not in self.hidden_ids
        ]
        matching.sort(key=lambda r: (r["ts"], r["id"]), reverse=True)
        return [self._transcript_row(r, as_of_ms=as_of_ms) for r in matching[:limit]]

    async def external_file_rows(
        self, *, platform: str, conversation_id: str, since_ts: int, limit: int,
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
            if (r["platform"], r["conversation_id"]) == (platform, conversation_id)
            and r["ts"] >= since_ts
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
    """An unreadable daemon and an unlisted conversation are both unavailable: neither is empty."""

    platform = "signal"

    def __init__(
        self,
        *,
        groups: dict[str, tuple[frozenset[str], ...]] | None = None,
        fail: bool = False, names: dict[str, tuple[str, ...]] | None = None,
        platform: str = "signal", room_name: str = "", server_name: str = "",
        outside: frozenset[str] = frozenset(),
    ) -> None:
        self.platform, self.room_name, self.server_name = platform, room_name, server_name
        self.groups, self.outside = groups or {}, outside
        self.fail, self.names = fail, names or {}
        self.calls: list[str] = []

    async def roster(self, *, conversation_id: str) -> Roster:
        self.calls.append(conversation_id)
        if self.fail or conversation_id not in self.groups:
            return Roster(available=False)
        return Roster(True, tuple(self.groups[conversation_id]), dict(self.names), self.outside,
                      room_name=self.room_name, server_name=self.server_name)
