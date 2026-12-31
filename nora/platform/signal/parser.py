"""signal-cli SSE envelope → NormalizedMessage.

Group messages only; DMs and syncMessages are dropped. Attachments become a
placeholder plus a `MediaRef` recording what the attachment IS; this module
downloads nothing. The bytes are fetched one stage later
(`nora.ingest.stages.media`), from the ref this produces.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any

from ...domain.identity import Identifier
from ...domain.link_commands import link_command
from ...domain.media import MediaRef, label_for, render_placeholder, resolve_media_type
from ...domain.models import (
    MENTION_PLACEHOLDER,
    EditTarget,
    NormalizedMessage,
    Quote,
    Touch,
)
from ...domain.observations import (
    ArtifactPayload,
    Coverage,
    MessageMetadataPayload,
    Observation,
    PinPayload,
    PollPayload,
    RoomPayload,
    SourceScope,
    TimeQuality,
)

log = logging.getLogger("nora.signal.parser")

# Signal uses an object replacement character for mentions. Identity lives in the separate mention
# list.
PLACEHOLDER = MENTION_PLACEHOLDER


# signal-cli 0.14.7 omits the voice-note flag from JSON-RPC, so fall back to recorder filenames.
# Require audio/* so a forged filename cannot route arbitrary files to speech-to-text.
_SIGNAL_APP_VOICE_NOTE_FILENAME = re.compile(
    r"^signal-\d{4}-\d{2}-\d{2}-\d{2}-\d{2}-\d{2}-\d{3}\.\w+$"
)


def _is_voice_note(att: dict, *, filename: str | None, media_type: str) -> bool:
    if att.get("voiceNote"):
        return True
    if not filename or not _SIGNAL_APP_VOICE_NOTE_FILENAME.match(filename):
        return False
    resolved = resolve_media_type(declared=media_type, filename=filename)
    return resolved.startswith("audio/")


def _media_ref(att: dict) -> MediaRef:
    """Keep the daemon's attachment ID for custody alongside labeling fields."""
    filename = str(att["filename"]) if att.get("filename") else None
    media_type = str(att.get("contentType") or "")
    return MediaRef(
        platform_id=str(att.get("id") or ""),
        media_type=media_type,
        filename=filename,
        size=(int(att["size"]) if isinstance(att.get("size"), int) else None),
        voice_note=_is_voice_note(att, filename=filename, media_type=media_type),
    )


def _attachments(data: dict) -> tuple[MediaRef, ...]:
    return tuple(
        _media_ref(a) for a in (data.get("attachments") or []) if isinstance(a, dict)
    )


def _mentioned_ids(data: dict) -> frozenset[str]:
    """Read all structured IDs because the message text contains only a placeholder."""
    out: set[str] = set()
    for m in data.get("mentions") or []:
        if not isinstance(m, dict):
            continue
        for key in ("uuid", "number", "name"):
            value = m.get(key)
            if isinstance(value, str) and value:
                out.add(value)
    return frozenset(out)


@dataclass(frozen=True)
class MentionSpan:
    """Rebase spans after stripping leading whitespace. Prefer UUID then number and exclude name
    because the daemon may put a phone number there and rendered text reaches the prompt."""

    start: int
    length: int
    ids: tuple[str, ...]


def _data_message(env: dict) -> dict | None:
    """Read nested dataMessage too because signal-cli wraps edits inside editMessage."""
    data = env.get("dataMessage")
    if isinstance(data, dict):
        return data
    edit = env.get("editMessage")
    data = edit.get("dataMessage") if isinstance(edit, dict) else None
    return data if isinstance(data, dict) else None


def _edit_target(env: dict) -> EditTarget | None:
    """Return the original sent time targeted by an edit or None for other envelopes."""
    if isinstance(env.get("dataMessage"), dict):
        return None
    edit = env.get("editMessage")
    if not isinstance(edit, dict):
        return None
    ts = edit.get("targetSentTimestamp")
    if not isinstance(ts, int) or isinstance(ts, bool) or ts <= 0:
        return None
    return EditTarget(sent_ts=ts)


def mention_spans(event: dict) -> tuple[MentionSpan, ...]:
    """Resolve stored mention positions from the same raw envelope shape available to both
    consumers. Total: any other shape, a malformed entry or a body without text yields ()."""
    try:
        env = extract_envelope(event or {})
        data = _data_message(env) if isinstance(env, dict) else None
        if data is None:
            return ()
        raw_text = data.get("message") or ""
        if not raw_text.strip():
            # Skip offsets when only attachment placeholders survive because no mention text
            # remains.
            return ()
        lead = len(raw_text) - len(raw_text.lstrip())
        spans = []
        for m in data.get("mentions") or []:
            if not isinstance(m, dict):
                continue
            try:
                start = int(m["start"]) - lead
                length = int(m["length"])
            except (KeyError, TypeError, ValueError):
                continue
            ids = tuple(
                value for key in ("uuid", "number")
                if isinstance(value := m.get(key), str) and value
            )
            spans.append(MentionSpan(start=start, length=length, ids=ids))
        return tuple(spans)
    except Exception:
        log.exception("unreadable mentions array, rendering none")
        return ()


def _quoted(data: dict) -> Quote | None:
    """Use the separate quote pointer because the body omits reply context."""
    q = data.get("quote")
    if not isinstance(q, dict):
        return None
    # A quote without the parent's id points at nothing threading could resolve, so it is dropped.
    try:
        quoted_ts = int(q["id"])
    except (KeyError, TypeError, ValueError):
        return None
    # The ID is what identity is decided on — same split as the sender itself,
    # because a display name is spoofable.
    author_id = q.get("author") or q.get("authorUuid") or q.get("authorNumber") or ""
    text = (q.get("text") or "").strip()
    return Quote(author_id=str(author_id), text=text, quoted_ts=quoted_ts)


def _sticker_ref(data: dict) -> MediaRef | None:
    """Require both fields because getSticker cannot address a partial reference."""
    sticker = data.get("sticker")
    if not isinstance(sticker, dict):
        return None
    pack_id, sticker_id = sticker.get("packId"), sticker.get("stickerId")
    if not isinstance(pack_id, str) or not pack_id:
        return None
    if not isinstance(sticker_id, int):
        return None
    return MediaRef(
        platform_id="", fetch_token=f"sticker:{pack_id}:{sticker_id}", sticker=True
    )


def _body_parts(data: dict, refs: tuple[MediaRef, ...]) -> list[str]:
    """Keep placeholders last in reference order so custody assigns the correct handles."""
    parts = []
    text = (data.get("message") or "").strip()
    if text:
        parts.append(text)
    parts += [render_placeholder(label_for(ref)) for ref in refs]
    return parts


#: What Signal says of a message that is only text. A preview shows the page of a link in the text.
_OF_TEXT = frozenset({
    "timestamp", "message", "expiresInSeconds", "groupInfo", "groupV2", "mentions", "quote",
    "textStyles", "previews",
})


def _typed(data: dict) -> bool:
    """Whether a message, which has something in it, holds nothing but a text."""
    return _OF_TEXT.issuperset(key for key, value in data.items() if value)


def _touch(data: dict) -> Touch | None:
    """Use the sender as deletion target author because Signal permits only self-deletion."""
    reaction = data.get("reaction")
    if isinstance(reaction, dict):
        ts = reaction.get("targetSentTimestamp")
        emoji = reaction.get("emoji")
        if not isinstance(ts, int) or isinstance(ts, bool) or ts <= 0:
            return None
        if not isinstance(emoji, str) or not emoji:
            return None
        author = (
            reaction.get("targetAuthor") or reaction.get("targetAuthorNumber")
            or reaction.get("targetAuthorUuid") or ""
        )
        return Touch(
            kind="reaction", target=EditTarget(sent_ts=ts),
            target_author=str(author), emoji=emoji,
            removed=bool(reaction.get("isRemove")),
        )
    deleted = data.get("remoteDelete")
    if isinstance(deleted, dict):
        ts = deleted.get("timestamp")
        if not isinstance(ts, int) or isinstance(ts, bool) or ts <= 0:
            return None
        return Touch(kind="delete", target=EditTarget(sent_ts=ts))
    return None


def extract_envelope(event: dict) -> dict | None:
    """Accept both socket JSON-RPC and HTTP SSE framing. SSE carries the method outside the body, so
    requiring it there would discard every HTTP message. Use the same unwrapping for stored rows."""
    if "method" in event:
        if event.get("method") != "receive":
            return None                       # typing/receipt notification
        params = event.get("params") or {}
        # subscribeReceive (--receive-mode=manual) nests one level deeper.
        result = params.get("result")
        if isinstance(result, dict):
            return result.get("envelope") or {}
        return params.get("envelope") or {}
    env = event.get("envelope")
    return env if isinstance(env, dict) else None


def parse_event(event: dict, own_account: str) -> NormalizedMessage | None:
    try:
        env = extract_envelope(event or {})
        if env is None:
            return None
        # An EDITED message is not a `dataMessage` — `_data_message` is what
        # unwraps both framings, and `mention_spans` shares it so a rehydrated
        # mention is looked up in the same place the body came from.
        data = _data_message(env)
        if data is None:
            return None                       # syncMessage / typing / receipt / malformed

        group_id = (data.get("groupInfo") or {}).get("groupId")
        if not group_id:
            return None                       # DM — out of scope in v2

        # Keep sourceUuid because it can be the only identity when a phone number is hidden.
        source = env.get("source") or env.get("sourceNumber") or env.get("sourceUuid") or ""
        if own_account and source == own_account:
            return None  # Exclude self echoes.

        if "reaction" in data or "remoteDelete" in data:
            # Recorded beside the message it touches, never as a message.
            touch = _touch(data)
            if touch is None:
                return None
            return NormalizedMessage(
                platform="signal",
                conversation_id=group_id,
                conversation_type="group",
                sender_id=source,
                sender_name=env.get("sourceName") or None,
                timestamp=int(env.get("timestamp") or data.get("timestamp") or 0),
                body="",
                raw=event,
                touch=touch,
            )

        refs = _attachments(data)
        sticker = _sticker_ref(data)
        if sticker is not None:
            refs = (*refs, sticker)
        parts = _body_parts(data, refs)
        if not parts:
            return None                       # empty — no usable body

        return NormalizedMessage(
            platform="signal",
            conversation_id=group_id,
            conversation_type="group",
            sender_id=source,
            sender_name=env.get("sourceName") or None,
            timestamp=int(env.get("timestamp") or data.get("timestamp") or 0),
            body=" ".join(parts),
            raw=event,
            mentions=_mentioned_ids(data),
            quote=_quoted(data),
            # What the platform SAID. `media_blobs` — what Nora holds — is
            # filled in one stage later; this parser still downloads nothing.
            media=refs,
            typed_words=_typed(data),
            edit_of=_edit_target(env),
        )
    except Exception:
        log.exception("unparseable envelope, skipping")
        return None


def sender_identifiers(env: dict) -> frozenset[Identifier]:
    """Every form in which the daemon proved the sender of one envelope."""
    return frozenset(
        Identifier("signal", kind, value)
        for field, kind in (("sourceNumber", "phone"), ("sourceUuid", "uuid"))
        if isinstance(value := env.get(field), str) and value.strip())


def parse_link_command(event: dict, own_account: str) -> NormalizedMessage | None:
    """A private message that is one of the two commands of a first account; no other private
    message is read here. The daemon's envelope, kept whole, names every form of its sender."""
    try:
        env = extract_envelope(event or {})
        data = env.get("dataMessage") if env is not None else None
        if env is None or not isinstance(data, dict) or not isinstance(data.get("message"), str):
            return None
        source = env.get("source") or env.get("sourceNumber") or env.get("sourceUuid") or ""
        if (not source or source == own_account or data.get("sticker")
                or any(key in data for key in ("groupInfo", "groupV2", "reaction",
                                               "remoteDelete"))):
            return None
        message = NormalizedMessage(
            platform="signal", conversation_id=source, conversation_type="dm", sender_id=source,
            sender_name=env.get("sourceName") or None,
            timestamp=int(env.get("timestamp") or data.get("timestamp") or 0),
            body=data["message"].strip(), raw=event, quote=_quoted(data),
            media=_attachments(data))
        return message if link_command(message) is not None else None
    except Exception:
        log.exception("unparseable envelope, skipping")
        return None


@dataclass(frozen=True)
class ParsedObservations:
    """Keep non-utterance facts from a single envelope together with its real room, actor and
    sent time; no NormalizedMessage is fabricated for them."""

    conversation_id: str
    sender_id: str
    sender_name: str | None
    timestamp: int
    observations: tuple[Observation, ...]


def _source_ts(env: dict, data: dict) -> int:
    return int(env.get("timestamp") or data.get("timestamp") or 0)


def _target_author(fields: dict, *keys: str) -> str:
    """Prefer sealed-sender-safe author forms over the legacy plain ID."""
    for key in keys:
        value = fields.get(key)
        if isinstance(value, str) and value:
            return value
    return ""


@dataclass(frozen=True)
class _ObsContext:
    scope: SourceScope
    source: str
    sent_ts: int
    occurred: int | None
    time_quality: TimeQuality

    def make(self, **kwargs: Any) -> Observation:
        # A sealed-sender event with all three source forms empty has no
        # actor — `known` would demand an id there is not; the missing
        # actor is explicit, never an empty-string identity.
        return Observation(
            scope=self.scope,
            actor_id=self.source,
            actor_status="known" if self.source else "not_supplied",
            occurred_ms=self.occurred,
            time_quality=self.time_quality,
            **kwargs,
        )

    def poll_ref(self, author: str, target_ts: int) -> str:
        if author:
            return f"poll:{author}:{target_ts}"
        return f"poll:unresolved:{self.source}:{self.sent_ts}:{target_ts}"


def _positive_ts(value: Any) -> int | None:
    """Require a positive integer timestamp for Signal target addressing."""
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    return None


def _poll_observations(data: dict, ctx: _ObsContext) -> list[Observation]:
    """Parse pollCreate, pollVote, and pollTerminate blocks from one Signal dataMessage."""
    out: list[Observation] = []
    poll = data.get("pollCreate")
    if isinstance(poll, dict):
        options = tuple(
            (str(i), str(label) or "")
            for i, label in enumerate(poll.get("options") or ())
        )
        if options and ctx.sent_ts:
            out.append(ctx.make(
                object_kind="poll", object_ref=ctx.poll_ref(ctx.source, ctx.sent_ts),
                operation="create",
                payload=PollPayload(
                    question=str(poll.get("question") or ""),
                    options=options,
                    multi_select=bool(poll.get("allowMultiple")),
                    anonymous=False, state="open",
                    parent_ref=f"msg:{ctx.source}:{ctx.sent_ts}"),
                target=EditTarget(sent_ts=ctx.sent_ts),
                target_author_id=ctx.source))

    vote = data.get("pollVote")
    if isinstance(vote, dict):
        target_ts = _positive_ts(vote.get("targetSentTimestamp"))
        indexes = vote.get("optionIndexes")
        # `voter_ref` is the envelope source — a vote with no voter
        # identity is not a vote, whatever its target names.
        if target_ts is not None and isinstance(indexes, list) and ctx.source:
            author = _target_author(vote, "authorNumber", "authorUuid", "author")
            out.append(ctx.make(
                object_kind="poll", object_ref=ctx.poll_ref(author, target_ts),
                operation="revise",
                payload=PollPayload(
                    voter_ref=ctx.source,
                    selected=tuple(str(i) for i in indexes)),
                target=EditTarget(sent_ts=target_ts),
                target_author_id=author,
                coverage=Coverage(
                    complete=bool(author),
                    gaps=() if author else ("target_author",),
                    reason="" if author else "poll author not supplied")))

    term = data.get("pollTerminate")
    if isinstance(term, dict):
        target_ts = _positive_ts(term.get("targetSentTimestamp"))
        if target_ts is not None:
            out.append(ctx.make(
                object_kind="poll", object_ref=ctx.poll_ref(ctx.source, target_ts),
                operation="revise",
                payload=PollPayload(state="closed", close_ms=ctx.occurred),
                target=EditTarget(sent_ts=target_ts),
                target_author_id=ctx.source))
    return out


def _pin_observations(data: dict, ctx: _ObsContext) -> list[Observation]:
    """Parse pinMessage and unpinMessage blocks from one Signal dataMessage."""
    out: list[Observation] = []
    for key, op in (("pinMessage", "add"), ("unpinMessage", "remove")):
        pin = data.get(key)
        if not isinstance(pin, dict):
            continue
        target_ts = _positive_ts(pin.get("targetSentTimestamp"))
        if target_ts is None:
            continue
        duration = pin.get("pinDurationSeconds")
        out.append(ctx.make(
            object_kind="pin", object_ref="pin_set", operation=op,
            payload=PinPayload(message=EditTarget(sent_ts=target_ts)),
            target=EditTarget(sent_ts=target_ts),
            target_author_id=_target_author(
                pin, "targetAuthorNumber", "targetAuthorUuid", "targetAuthor"),
            coverage=Coverage(
                complete=duration is None,
                gaps=("pin_duration_seconds",) if duration is not None else (),
                reason=("pinDurationSeconds is delivered but the pin"
                        " payload has no expiry slot")
                if duration is not None else "")))
    return out


def _group_observations(data: dict, ctx: _ObsContext) -> list[Observation]:
    """Parse adminDelete moderation and groupInfo UPDATE renames."""
    out: list[Observation] = []
    admin_delete = data.get("adminDelete")
    if isinstance(admin_delete, dict):
        target_ts = _positive_ts(admin_delete.get("targetSentTimestamp"))
        if target_ts is not None:
            author = _target_author(
                admin_delete, "targetAuthorNumber", "targetAuthorUuid", "targetAuthor")
            out.append(ctx.make(
                object_kind="room", object_ref="group",
                operation="revise",
                payload=RoomPayload(fields={
                    "moderation.admin_delete": {
                        "target_sent_ts": target_ts,
                        "target_author": author}}),
                target=EditTarget(sent_ts=target_ts),
                target_author_id=author))

    group = data.get("groupInfo")
    if isinstance(group, dict) and group.get("type") == "UPDATE":
        name = group.get("groupName")
        revision = group.get("revision")
        if isinstance(name, str) and name:
            positioned = isinstance(revision, int) and not isinstance(revision, bool)
            out.append(ctx.make(
                object_kind="room", object_ref="group",
                operation="revise",
                payload=RoomPayload(fields={"name": name}),
                source_revision=str(revision) if positioned else None,
                source_position=revision if positioned else None,
                revision_scope="signal.group_revision" if positioned else ""))
    return out


def _contact_observations(data: dict, ctx: _ObsContext) -> list[Observation]:
    """Parse shared contact cards without copying internal platform IDs."""
    out: list[Observation] = []
    for i, contact in enumerate(data.get("contacts") or ()):
        if not isinstance(contact, dict):
            continue
        # signal-cli 0.14.7 supplies contact name components without a preassembled display
        # field.
        raw_name = contact.get("name")
        contact_name = raw_name if isinstance(raw_name, dict) else {}
        display = " ".join(
            str(contact_name[k]) for k in
            ("prefix", "given", "middle", "family", "suffix")
            if isinstance(contact_name.get(k), str) and contact_name[k])
        if not display:
            nickname = contact_name.get("nickname")
            display = nickname if isinstance(nickname, str) else ""
        metadata: dict[str, Any] = {
            k: v for k, v in (
                ("display_name", display or None),
                ("organization", contact.get("organization")))
            if isinstance(v, str) and v}
        # Keep shared phone and email fields on the card and exclude internal platform IDs.
        phones = [str(p.get("value")) for p in contact.get("phone") or ()
                  if isinstance(p, dict) and p.get("value")][:8]
        if phones:
            metadata["phones"] = phones
        emails = [str(e.get("value")) for e in contact.get("email") or ()
                  if isinstance(e, dict) and e.get("value")][:8]
        if emails:
            metadata["emails"] = emails
        out.append(ctx.make(
            object_kind="artifact",
            object_ref=f"contact:{ctx.source}:{ctx.sent_ts}:{i}", operation="create",
            payload=ArtifactPayload(
                artifact_kind="contact", metadata=metadata, custody="declared"),
            target=EditTarget(sent_ts=ctx.sent_ts),
            target_author_id=ctx.source))
    return out


def _preview_observations(data: dict, ctx: _ObsContext) -> list[Observation]:
    """Parse declared link previews attached to a Signal message."""
    out: list[Observation] = []
    for i, preview in enumerate(data.get("previews") or ()):
        if not isinstance(preview, dict):
            continue
        metadata = {
            k: v for k, v in (("url", preview.get("url")),
                              ("title", preview.get("title")))
            if isinstance(v, str) and v}
        out.append(ctx.make(
            object_kind="artifact",
            object_ref=f"preview:{ctx.source}:{ctx.sent_ts}:{i}", operation="create",
            payload=ArtifactPayload(
                artifact_kind="link_preview", metadata=metadata,
                custody="declared", preview=True),
            target=EditTarget(sent_ts=ctx.sent_ts),
            target_author_id=ctx.source))
    return out


def _message_metadata_observation(data: dict, ctx: _ObsContext) -> Observation | None:
    """Parse disappearing-message timers and view-once flags."""
    expires = data.get("expiresInSeconds")
    expires_ms = (
        expires * 1000
        if isinstance(expires, int) and not isinstance(expires, bool) and expires > 0
        else None
    )
    view_once = data.get("viewOnce") is True
    if expires_ms is None and not view_once:
        return None
    return ctx.make(
        object_kind="message_metadata",
        object_ref=f"msg:{ctx.source}:{ctx.sent_ts}", operation="create",
        payload=MessageMetadataPayload(
            expires_in_ms=expires_ms,
            view_once=True if view_once else None))


def parse_observations(
    event: dict, *, own_account: str, account_key: str,
) -> ParsedObservations | None:
    """Treat signal-cli 0.14.7 votes as complete selections, with empty meaning withdrawal. Separate
    voter from poll author. Admin deletion is moderation, never an author withdrawal. A group rename
    and revision imply no membership or avatar change."""
    try:
        env = extract_envelope(event or {})
        if env is None:
            return None
        data = _data_message(env)
        if data is None:
            return None
        group_id = (data.get("groupInfo") or {}).get("groupId")
        if not group_id:
            return None                       # DM — parse_event's boundary
        source = (env.get("source") or env.get("sourceNumber")
                  or env.get("sourceUuid") or "")
        if own_account and source == own_account:
            return None
        sent_ts = _source_ts(env, data)
        occurred = sent_ts or None
        time_quality: TimeQuality = "upstream" if occurred is not None else "unknown"
        ctx = _ObsContext(
            scope=SourceScope(
                platform="signal", account_key=account_key,
                conversation_id=str(group_id)),
            source=source,
            sent_ts=sent_ts,
            occurred=occurred,
            time_quality=time_quality,
        )
        out: list[Observation] = [
            *_poll_observations(data, ctx),
            *_pin_observations(data, ctx),
            *_group_observations(data, ctx),
            *_contact_observations(data, ctx),
            *_preview_observations(data, ctx),
        ]
        meta = _message_metadata_observation(data, ctx)
        if meta is not None:
            out.append(meta)
        if not out:
            return None
        return ParsedObservations(
            conversation_id=str(group_id), sender_id=source,
            sender_name=env.get("sourceName") or None, timestamp=sent_ts,
            observations=tuple(out))
    except Exception:
        log.exception("unparseable envelope observations, skipping")
        return None
