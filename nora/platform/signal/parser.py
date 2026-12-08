"""signal-cli SSE envelope → NormalizedMessage.
Group messages only; DMs and syncMessages are dropped."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any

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

# OBJECT REPLACEMENT CHARACTER — what Signal puts in the body where an @-mention's name appears.
# It is the ONLY thing the body carries about a mention; the identity lives in the parallel
# `mentions` array.
PLACEHOLDER = MENTION_PLACEHOLDER


# signal-cli 0.14.7's JSON-RPC `JsonAttachment` does NOT carry a voice-note flag at all: the
# internal `MessageEnvelope.Data.Attachment` has `isVoiceNote` (it IS what produces "Flags:
# voice note" in signal-cli's own text log for a real voice note), but the record actually
# serialized to Nora over JSON-RPC is only
# `contentType;filename;id;size;width;height;caption;uploadTimestamp` — the flag is detected
# internally and then dropped before it ever reaches us.
# A shared audio FILE keeps its original filename, so this is a strong, not proof-certain,
# signal.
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
    """One `JsonAttachment` reduced to what custody and labelling need.
    `voiceNote` is read for forward compatibility but is not yet emitted by the deployed signal-cli
    version — see `_is_voice_note`'s comment above for the root cause, the filename fallback it uses
    instead, and why that fallback also requires an audio media type (R-58)."""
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
    """Every id form Signal gives for each @-mention in this message.
    Both the number and the uuid are kept, because which one is present depends on the same
    sealed-sender rules that govern `sourceUuid`."""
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
    """One @-mention, positioned in the body Nora actually stored.
    `ids` is ordered `(uuid, number)` and **deliberately excludes `name`**, which `_mentioned_ids`
    does keep."""

    start: int
    length: int
    ids: tuple[str, ...]


def _data_message(env: dict) -> dict | None:
    """The `dataMessage` of an envelope, in either of the two framings it has.
    Reading only the top-level key would make every edit silently invisible: not ingested, not
    audited, indistinguishable from a typing notification."""
    data = env.get("dataMessage")
    if isinstance(data, dict):
        return data
    edit = env.get("editMessage")
    data = edit.get("dataMessage") if isinstance(edit, dict) else None
    return data if isinstance(data, dict) else None


def _edit_target(env: dict) -> EditTarget | None:
    """The message an `editMessage` envelope edits, or None when this envelope is not an edit.
    signal-cli
    names it by `targetSentTimestamp` — the ORIGINAL's sent-timestamp, which with the author is how
    Signal addresses any message (a quote, a reaction, an edit).
    A malformed or missing timestamp is None: an edit that names nothing cannot be folded, and
    ingesting it as an ordinary message is the honest fallback."""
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
    """Where each @-mention sits in the stored body, and who it names.
    PUBLIC and taking a whole raw event, because that is the shape both callers hold:
    `NormalizedMessage.raw` on the tag path and `TranscriptRow.raw_json` (parsed) for a historical
    row."""
    try:
        env = extract_envelope(event or {})
        data = _data_message(env) if isinstance(env, dict) else None
        if data is None:
            return ()
        raw_text = data.get("message") or ""
        if not raw_text.strip():
            # No text part, so the stored body starts with an attachment placeholder and these
            # offsets index nothing that survives.
            # A mention always puts its placeholder in the text, so this is the malformed case
            # rather than a real one.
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
    """The message this one replies to, if any — as a pointer.
    `quote.id` is the parent's platform sent-timestamp and is REQUIRED by signal-cli's own
    `quote.schema.json`."""
    q = data.get("quote")
    if not isinstance(q, dict):
        return None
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
    """One `MediaRef` for `dataMessage.sticker`, or None if it is unusable.
    Both fields are required because `getSticker` needs both — a half-formed sticker object cannot
    be fetched, and a ref for it would manufacture a custody failure to count on every one."""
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
    """The renderable pieces of one dataMessage, in reading order.
    The attachment placeholders come LAST and in `refs` order, and that is load-bearing:
    `nora.domain.media.body_with_handles` rewrites exactly that trailing run once custody has the
    bytes, and it checks the tail it expects before touching anything."""
    parts = []
    text = (data.get("message") or "").strip()
    if text:
        parts.append(text)
    parts += [render_placeholder(label_for(ref)) for ref in refs]
    return parts


def _touch(data: dict) -> Touch | None:
    """A reaction (`dataMessage.reaction`) or a remote delete (`dataMessage.remoteDelete`) as a
    `Touch`, or
    None when the message is neither. signal-cli's `JsonReaction` names its target by
    `targetSentTimestamp` and its author (`targetAuthor`, or the number/ACI forms); `isRemove` marks
    a reaction being taken back.
    `JsonRemoteDelete` carries only the deleted message's sent-timestamp, and Signal lets only its
    author delete it, so the envelope's sender IS the target's author."""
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
    """Return the envelope from either of signal-cli's two framings, or None. signal-cli frames the
    *same*
    envelope two different ways, and its `signal-cli-jsonrpc(5)` man page documents only the first:
    socket / TCP / stdin {"method": "receive", "params": {"envelope": …}} HTTP GET /api/v1/events
    {"envelope": …, "account": …} The SSE stream carries `receive` in the SSE ``event:`` field —
    which the listener strips along with the framing — and puts the envelope at the top level with
    **no** ``method`` key at all.
    Nora runs on the HTTP transport, so a ``method != "receive"`` guard would drop every real
    message before it was looked at: signal-cli received, Nora ingested nothing, and under R-5 that
    is indistinguishable from a quiet group."""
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
        # An EDITED message is not a `dataMessage` — `_data_message` is what unwraps both
        # framings, and `mention_spans` shares it so a rehydrated mention is looked up in the
        # same place the body came from.
        data = _data_message(env)
        if data is None:
            return None                       # syncMessage / typing / receipt / malformed

        group_id = (data.get("groupInfo") or {}).get("groupId")
        if not group_id:
            return None                       # DM — out of scope in v2

        # `sourceUuid` matters: a hidden Signal phone number means `source` and `sourceNumber`
        # are both empty, and the ACI (`sourceUuid`) is the only id Nora ever sees for that
        # sender — without the fallback such a sender could never resolve to a person at all.
        source = env.get("source") or env.get("sourceNumber") or env.get("sourceUuid") or ""
        if own_account and source == own_account:
            return None                       # R-12: Nora never ingests her own sends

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
            edit_of=_edit_target(env),
        )
    except Exception:
        log.exception("unparseable envelope, skipping")
        return None


@dataclass(frozen=True)
class ParsedObservations:
    """The non-utterance facts one signal-cli envelope reported — poll definitions and votes, pin
    transitions, room state, shared artifacts and message metadata — as typed `Observation`s
    (docs/design/platform/observations.md).
    `conversation_id`/`sender_id`/`sender_name`/`timestamp` are the envelope's own
    room/actor/sent-time so an observation-only event still carries real admission fields; a
    `NormalizedMessage` is never fabricated for these."""

    conversation_id: str
    sender_id: str
    sender_name: str | None
    timestamp: int
    observations: tuple[Observation, ...]


def _source_ts(env: dict, data: dict) -> int:
    return int(env.get("timestamp") or data.get("timestamp") or 0)


def _target_author(fields: dict, *keys: str) -> str:
    """The sealed-sender-safe author forms first, the deprecated plain id
    last — the order `JsonPollVote`/`JsonPinMessage` consumers need."""
    for key in keys:
        value = fields.get(key)
        if isinstance(value, str) and value:
            return value
    return ""


def parse_observations(
    event: dict, *, own_account: str, account_key: str,
) -> ParsedObservations | None:
    """signal-cli 0.14.7 `JsonDataMessage` → typed observations.
    What is captured here is bridge-mode only: `PlatformAdapter` keeps the message API unchanged."""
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
        scope = SourceScope(
            platform="signal", account_key=account_key,
            conversation_id=str(group_id))
        out: list[Observation] = []

        def _ts(value: Any) -> int | None:
            """A usable `targetSentTimestamp` — Signal's (author, ts)
            addressing makes a non-positive or non-int one unresolvable."""
            if isinstance(value, int) and not isinstance(value, bool) and value > 0:
                return value
            return None

        def _obs(**kwargs: Any) -> None:
            # A sealed-sender event with all three source forms empty has no actor — `known`
            # would demand an id there is not; the missing actor is explicit, never an
            # empty-string identity.
            out.append(Observation(
                scope=scope, actor_id=source,
                actor_status="known" if source else "not_supplied",
                occurred_ms=occurred, time_quality=time_quality, **kwargs))

        def _poll_ref(author: str, target_ts: int) -> str:
            if author:
                return f"poll:{author}:{target_ts}"
            return f"poll:unresolved:{source}:{sent_ts}:{target_ts}"

        poll = data.get("pollCreate")
        if isinstance(poll, dict):
            options = tuple((str(i), str(label) or "")
                            for i, label in enumerate(
                                poll.get("options") or ()))
            if options and sent_ts:
                _obs(object_kind="poll", object_ref=_poll_ref(source, sent_ts),
                     operation="create",
                     payload=PollPayload(
                         question=str(poll.get("question") or ""),
                         options=options,
                         multi_select=bool(poll.get("allowMultiple")),
                         anonymous=False, state="open",
                         parent_ref=f"msg:{source}:{sent_ts}"),
                     target=EditTarget(sent_ts=sent_ts),
                     target_author_id=source)

        vote = data.get("pollVote")
        if isinstance(vote, dict):
            target_ts = _ts(vote.get("targetSentTimestamp"))
            indexes = vote.get("optionIndexes")
            # `voter_ref` is the envelope source — a vote with no voter
            # identity is not a vote, whatever its target names.
            if (target_ts is not None and isinstance(indexes, list)
                    and source):
                author = _target_author(
                    vote, "authorNumber", "authorUuid", "author")
                _obs(object_kind="poll", object_ref=_poll_ref(author, target_ts),
                     operation="revise",
                     payload=PollPayload(
                         voter_ref=source,
                         selected=tuple(str(i) for i in indexes)),
                     target=EditTarget(sent_ts=target_ts),
                     target_author_id=author,
                     coverage=Coverage(
                         complete=bool(author),
                         gaps=() if author else ("target_author",),
                         reason="" if author else "poll author not supplied"))

        term = data.get("pollTerminate")
        if isinstance(term, dict):
            target_ts = _ts(term.get("targetSentTimestamp"))
            if target_ts is not None:
                _obs(object_kind="poll", object_ref=_poll_ref(source, target_ts),
                     operation="revise",
                     payload=PollPayload(state="closed", close_ms=occurred),
                     target=EditTarget(sent_ts=target_ts),
                     target_author_id=source)

        for key, op in (("pinMessage", "add"), ("unpinMessage", "remove")):
            pin = data.get(key)
            if not isinstance(pin, dict):
                continue
            target_ts = _ts(pin.get("targetSentTimestamp"))
            if target_ts is None:
                continue
            duration = pin.get("pinDurationSeconds")
            _obs(object_kind="pin", object_ref="pin_set", operation=op,
                 payload=PinPayload(message=EditTarget(sent_ts=target_ts)),
                 target=EditTarget(sent_ts=target_ts),
                 target_author_id=_target_author(
                     pin, "targetAuthorNumber", "targetAuthorUuid",
                     "targetAuthor"),
                 coverage=Coverage(
                     complete=duration is None,
                     gaps=(("pin_duration_seconds",)
                           if duration is not None else ()),
                     reason=("pinDurationSeconds is delivered but the pin"
                             " payload has no expiry slot")
                     if duration is not None else ""))

        admin_delete = data.get("adminDelete")
        if isinstance(admin_delete, dict):
            target_ts = _ts(admin_delete.get("targetSentTimestamp"))
            if target_ts is not None:
                author = _target_author(
                    admin_delete, "targetAuthorNumber", "targetAuthorUuid",
                    "targetAuthor")
                _obs(object_kind="room", object_ref="group",
                     operation="revise",
                     payload=RoomPayload(fields={
                         "moderation.admin_delete": {
                             "target_sent_ts": target_ts,
                             "target_author": author}}),
                     target=EditTarget(sent_ts=target_ts),
                     target_author_id=author)

        group = data.get("groupInfo")
        if isinstance(group, dict) and group.get("type") == "UPDATE":
            name = group.get("groupName")
            revision = group.get("revision")
            if isinstance(name, str) and name:
                positioned = isinstance(revision, int) and not isinstance(
                    revision, bool)
                _obs(object_kind="room", object_ref="group",
                     operation="revise",
                     payload=RoomPayload(fields={"name": name}),
                     source_revision=(str(revision) if positioned else None),
                     source_position=(revision if positioned else None),
                     revision_scope=("signal.group_revision"
                                     if positioned else ""))

        for i, contact in enumerate(data.get("contacts") or ()):
            if not isinstance(contact, dict):
                continue
            # signal-cli's JsonContactName (v0.14.7) carries name COMPONENTS —
            # nickname/given/middle/family/prefix/suffix — never a preassembled `display` field.
            # The readable name is the joined components, or the nickname when no components are
            # set.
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
            # Shared-contact user data — phones/emails a person chose to share on the card —
            # kept as structured content fields, the same facts a reader would want back.
            # Internal platform ids never ride these fields.
            phones = [str(p.get("value")) for p in
                      contact.get("phone") or ()
                      if isinstance(p, dict) and p.get("value")][:8]
            if phones:
                metadata["phones"] = phones
            emails = [str(e.get("value")) for e in
                      contact.get("email") or ()
                      if isinstance(e, dict) and e.get("value")][:8]
            if emails:
                metadata["emails"] = emails
            _obs(object_kind="artifact",
                 object_ref=f"contact:{source}:{sent_ts}:{i}", operation="create",
                 payload=ArtifactPayload(
                     artifact_kind="contact", metadata=metadata,
                     custody="declared"),
                 target=EditTarget(sent_ts=sent_ts),
                 target_author_id=source)

        for i, preview in enumerate(data.get("previews") or ()):
            if not isinstance(preview, dict):
                continue
            metadata = {
                k: v for k, v in (("url", preview.get("url")),
                                  ("title", preview.get("title")))
                if isinstance(v, str) and v}
            _obs(object_kind="artifact",
                 object_ref=f"preview:{source}:{sent_ts}:{i}", operation="create",
                 payload=ArtifactPayload(
                     artifact_kind="link_preview", metadata=metadata,
                     custody="declared", preview=True),
                 target=EditTarget(sent_ts=sent_ts),
                 target_author_id=source)

        expires = data.get("expiresInSeconds")
        view_once = data.get("isViewOnce") is True
        if (isinstance(expires, int) and not isinstance(expires, bool)
                and expires > 0) or view_once:
            _obs(object_kind="message_metadata",
                 object_ref=f"msg:{source}:{sent_ts}", operation="create",
                 payload=MessageMetadataPayload(
                     expires_in_ms=(expires * 1000 if isinstance(
                         expires, int) and not isinstance(expires, bool)
                         and expires > 0 else None),
                     view_once=True if view_once else None))

        if not out:
            return None
        return ParsedObservations(
            conversation_id=str(group_id), sender_id=source,
            sender_name=env.get("sourceName") or None, timestamp=sent_ts,
            observations=tuple(out))
    except Exception:
        log.exception("unparseable envelope observations, skipping")
        return None
