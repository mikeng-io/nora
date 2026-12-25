"""Adapt the bridge wire API while leaving inbound delivery to stream readers."""

from __future__ import annotations

import asyncio
import hashlib
import logging
from collections.abc import Awaitable, Callable, Set
from dataclasses import dataclass
from typing import Any

import aiohttp
from opentelemetry.trace.propagation.tracecontext import (
    TraceContextTextMapPropagator,
)

from nora.domain.actions import ActionOwner
from nora.domain.identity import PlatformIdentity
from nora.domain.latch import DegradeLatch
from nora.domain.models import ConversationTarget, NormalizedMessage
from nora.domain.ports import (
    AdapterHealth,
    LinkPreview,
    Mention,
    OutboundAttachment,
    OutboundQuote,
    ReactionResult,
    Roster,
    SendResult,
    TextStyle,
)
from nora.platform.bridge.wire import attachment_key_ok
from nora.platform.signal.directory import ids_of

log = logging.getLogger("nora.platform.bridge.client")

#: What a bridge says of a session that only a person can open again.
_ENDED_SESSIONS = ("checkpointed", "logged_out")

#: The act may be done, now or later: under way, or its end could not be written down.
_IN_DOUBT = frozenset({"prepared", "started", "uncertain", "unavailable"})


class BridgeUnavailableError(RuntimeError):
    """Transport failure reaching the bridge — distinct from a platform
    rejection, and never reinterpreted as a delivered or refused send."""

    def __init__(self, message: str, *, status: int | None = None) -> None:
        super().__init__(message)
        #: The HTTP status the bridge answered, when it answered at all —
        #: `/v1/self`'s 503-until-login is what `bridge_not_ready` reads.
        self.status = status


def bridge_not_ready(exc: BaseException) -> bool:
    """Recognize only startup failures such as a pending platform login or refused connection."""
    if not isinstance(exc, BridgeUnavailableError):
        return False
    if exc.status == 503:
        return True
    cause = exc.__cause__
    return (isinstance(cause, aiohttp.ClientConnectorError)
            and isinstance(cause.os_error, ConnectionRefusedError))


#: The rejection kind a bridge answers for a platform rate limit; its message is
#: `retry_after=<seconds>` when the platform named a wait.
RATE_LIMITED = "rate_limited"


def rate_limit(error: Any) -> tuple[bool, float | None]:
    """Whether a rejection is a rate limit, and the seconds to wait when the platform named them."""
    if not isinstance(error, dict) or error.get("kind") != RATE_LIMITED:
        return False, None
    _, _, value = str(error.get("message") or "").partition("retry_after=")
    try:
        return True, max(float(value), 0.0)
    except ValueError:
        return True, None


@dataclass(frozen=True)
class BridgeEndpoint:
    base_url: str
    token: str


class BridgeAdapter(DegradeLatch):
    """One per platform account in bridge mode. Its liveness latch is
    `DegradeLatch`'s; a `bind_owner` facade shares the root's latch."""

    latch_send_paths = ("send_via_bridge", "poll", "vote")

    def __init__(self, platform: str, endpoint: BridgeEndpoint,
                 owner: ActionOwner | None = None,
                 dm_recipients: Set[str] = frozenset(),
                 dm_gate: Callable[[str], Awaitable[bool]] | None = None) -> None:
        self.platform = platform
        self._endpoint = endpoint
        self._owner = owner
        self._dm_recipients = dm_recipients
        self._dm_gate = dm_gate
        self._session: aiohttp.ClientSession | None = None
        self._transport_owner: BridgeAdapter | None = None
        self._ordinal = 0

    def bind_owner(self, owner: ActionOwner | None) -> BridgeAdapter:
        """A facade with a durable action owner — how a fenced work identity
        reaches its sends. Owns its ordinal; borrows the root's transport."""
        bound = BridgeAdapter(self.platform, self._endpoint, owner,
                              dm_recipients=self._dm_recipients,
                              dm_gate=self._dm_gate)
        bound._transport_owner = self._transport_owner or self
        # One latch for the root and every facade: a work-bound or OTP send
        # can never pass a degraded root (platform-liveness.md).
        bound.share_latch(bound._transport_owner)
        return bound

    @property
    def action_owner(self) -> ActionOwner | None:
        """Return None when unbound so delivery can mint authority from its pending audit append."""
        return self._owner

    async def _client(self) -> aiohttp.ClientSession:
        if self._transport_owner is not None:
            return await self._transport_owner._client()
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(headers={
                "Authorization": f"Bearer {self._endpoint.token}"})
        return self._session

    async def close(self) -> None:
        if self._transport_owner is not None:
            return
        if self._session is not None and not self._session.closed:
            await self._session.close()

    async def _post(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        # Propagate W3C context only in headers so linking delivery spans cannot change the request
        # hash or idempotence.
        carrier: dict[str, str] = {}
        try:
            TraceContextTextMapPropagator().inject(carrier)
        except Exception:  # noqa: BLE001 — tracing is never load-bearing
            carrier = {}
        try:
            session = await self._client()
            async with session.post(
                    f"{self._endpoint.base_url}{path}", json=body,
                    headers=carrier or None,
                    timeout=aiohttp.ClientTimeout(total=30)) as resp:
                if resp.status != 200:
                    raise BridgeUnavailableError(
                        f"{path} -> {resp.status}", status=resp.status)
                return await resp.json()
        except (TimeoutError, aiohttp.ClientError) as exc:
            raise BridgeUnavailableError(f"{path}: {type(exc).__name__}") from exc

    async def _get(self, path: str) -> dict[str, Any]:
        try:
            session = await self._client()
            async with session.get(
                    f"{self._endpoint.base_url}{path}",
                    timeout=aiohttp.ClientTimeout(total=10)) as resp:
                if resp.status != 200:
                    raise BridgeUnavailableError(
                        f"{path} -> {resp.status}", status=resp.status)
                return await resp.json()
        except (TimeoutError, aiohttp.ClientError) as exc:
            raise BridgeUnavailableError(f"{path}: {type(exc).__name__}") from exc

    async def link_again(self, attempt_id: str) -> tuple[str, list[str] | None]:
        """How an attempt to link the account again stands, which this question begins or keeps
        going, and the rows of the code to scan while there is one. It is never logged."""
        said = await self._post("/v1/links", {"id": attempt_id})
        code = said.get("code")
        rows = code if isinstance(code, list) and all(isinstance(r, str) for r in code) else None
        return str(said.get("state") or ""), rows

    async def _put_bytes(self, path: str, data: bytes) -> None:
        try:
            session = await self._client()
            async with session.put(
                    f"{self._endpoint.base_url}{path}", data=data,
                    timeout=aiohttp.ClientTimeout(total=60)) as resp:
                if resp.status not in (200, 201):
                    raise BridgeUnavailableError(
                        f"{path} -> {resp.status}", status=resp.status)
        except (TimeoutError, aiohttp.ClientError) as exc:
            raise BridgeUnavailableError(f"{path}: {type(exc).__name__}") from exc

    async def _action(self, op: str, request: dict[str, Any],
                      action_id: str) -> dict[str, Any]:
        owner = (self._owner.to_dict() if self._owner is not None
                 else {"kind": "live_invocation", "id": "app"})
        return await self._post("/v1/actions", {
            "action_id": action_id, "owner": owner, "op": op,
            "request": request})

    # ---- PlatformAdapter -------------------------------------------------

    async def resolve_identity(self) -> PlatformIdentity:
        data = await self._get("/v1/self")
        primary = data.get("primary")
        if not isinstance(primary, str) or not primary.strip():
            raise BridgeUnavailableError("/v1/self returned no usable primary identity")
        return PlatformIdentity(
            platform=self.platform, primary=primary,
            aliases=frozenset(data.get("aliases") or ()))

    async def listen(self, *, on_message: Callable[[NormalizedMessage],
                                                   Awaitable[None]]) -> None:
        # Inbound is owned by the stream reader, not the adapter; idle so
        # adapter supervision has a task to keep alive.
        await asyncio.Event().wait()

    def _next_action_id(self, op: str) -> str:
        # Work-bound owners mint deterministic ids so a fenced retry replays
        # the SAME reservation; unbound live sends get unique ids.
        self._ordinal += 1
        if self._owner is not None:
            # Action ids reach logs, spans and URLs; a one-time code's owner is its challenge.
            name = (f"otp-{hashlib.sha256(self._owner.id.encode()).hexdigest()[:32]}"
                    if self._owner.kind == "otp_challenge" else self._owner.id)
            return f"{name}:{op}:{self._ordinal - 1}"
        return f"live:{self.platform}:{id(self)}:{self._ordinal - 1}"

    async def send(self, *, target: ConversationTarget, text: str,
                   mentions: tuple[Mention, ...] = (),
                   styles: tuple[TextStyle, ...] = (),
                   preview: LinkPreview | None = None,
                   attachments: tuple[OutboundAttachment, ...] = (),
                   quote: OutboundQuote | None = None) -> SendResult:
        return await self.send_via_bridge(
            target, text, mentions=mentions, styles=styles, preview=preview,
            attachments=attachments, quote=quote)

    async def _recipient_allowed(self, target: ConversationTarget) -> bool:
        """Refuse an unadmitted 1:1 here, because the bridge has no policy file."""
        if target.conversation_type != "dm":
            return True
        if self._dm_gate is not None:
            return await self._dm_gate(target.conversation_id)
        return not self._dm_recipients or target.conversation_id in self._dm_recipients

    async def send_via_bridge(self, target: ConversationTarget, text: str,
                              *, mentions: tuple[Mention, ...] = (),
                              styles: tuple[TextStyle, ...] = (),
                              preview: LinkPreview | None = None,
                              attachments: tuple[OutboundAttachment, ...] = (),
                              quote: OutboundQuote | None = None) -> SendResult:
        """Keep target and text positional for wrappers delegating platform sends."""
        try:
            allowed = await self._recipient_allowed(target)
        except Exception as error:  # noqa: BLE001 — raising would read as a send in doubt
            log.error("recipient check failed; not sent: error=%s", type(error).__name__)
            allowed = False
        if not allowed:
            return SendResult(ok=False)
        # Upload custody keys before minting the action ID because each key consumes a send ordinal.
        # Retries must reproduce that order and reject changed bytes.
        keys = []
        for i, a in enumerate(attachments):
            key = f"out-{self._next_action_id('send')}-{i}"
            try:
                await self._put_bytes(f"/v1/attachments/{key}", a.content)
            except BridgeUnavailableError as exc:
                # The message itself was never submitted, so this is no send in doubt.
                log.warning("attachment not taken by the bridge: %s", exc)
                return SendResult(ok=False)
            keys.append({"key": key, "file_name": a.filename,
                         "media_type": a.media_type})
        request: dict[str, Any] = {
            "target": {"kind": "dm" if target.conversation_type == "dm" else "group",
                       "id": target.conversation_id, "thread": target.thread},
            "text": text,
            "mentions": [{"start": m.start, "length": m.length,
                          "recipient": m.recipient, "handle": m.handle}
                         for m in mentions],
            "styles": [{"start": s.start, "length": s.length,
                        "style": s.style.value}
                       for s in styles],
            "preview": vars(preview) if preview else None,
            "attachments": keys,
            "quote": vars(quote) if quote else None,
        }
        action_id = self._next_action_id("send")
        try:
            data = await self._action("send", request, action_id)
        except BridgeUnavailableError:
            # Read persisted state after a lost POST response because another submission could
            # repeat an effect.
            data = await self._reconcile(action_id)
        state = data["state"]
        if state == "confirmed":
            # `platform_ref` is the platform's own handle for the sent
            # message — `Deliverer` lands it on the audited row so a later
            # reaction, edit or quote naming it resolves.
            return SendResult(
                ok=True, timestamp=data.get("platform_ms"),
                platform_message_id=data.get("platform_ref") or None,
                platform_message_ids=tuple(
                    str(r) for r in (data.get("platform_refs") or ()) if r
                ) or ((
                    str(data["platform_ref"]),)
                    if data.get("platform_ref") else ()))
        if state == "rejected":
            retryable, wait = rate_limit(data.get("error"))
            return SendResult(ok=False, retryable=retryable, retry_after=wait)
        if state in _IN_DOUBT:
            # The send may have landed. The flag keeps the ambiguity REACHABLE
            # — `Deliverer` records it as such and nothing retries blindly.
            return SendResult(ok=False, uncertain=True)
        raise BridgeUnavailableError(f"send left {state}")

    async def _reconcile(self, action_id: str) -> dict[str, Any]:
        """Keep missing or mismatched records uncertain because the POST may still be in flight."""
        try:
            session = await self._client()
            async with session.get(
                    f"{self._endpoint.base_url}/v1/actions/{action_id}",
                    timeout=aiohttp.ClientTimeout(total=10)) as resp:
                if resp.status == 404:
                    return {"state": "uncertain"}
                if resp.status != 200:
                    return {"state": "uncertain"}
                row = await resp.json()
        except (TimeoutError, aiohttp.ClientError):
            return {"state": "uncertain"}
        if (self._owner is not None and self._owner.kind == "live_invocation"
                and row.get("message_id") is not None
                and str(row["message_id"]) != self._owner.id):
            return {"state": "uncertain"}
        return row

    async def poll(self, *, target: ConversationTarget, question: str,
                   options: tuple[str, ...], multiple: bool) -> SendResult:
        """Create a native poll; the bridge records its definition once the platform confirms."""
        return await self._settled("poll", target, {
            "target": self._target(target), "question": question,
            "options": list(options), "multiple": multiple})

    async def vote(self, *, target: ConversationTarget, poll: str,
                   options: tuple[str, ...]) -> SendResult:
        """Replace Nora's selection on a recorded poll, named by the bridge's own object refs."""
        return await self._settled("vote", target, {
            "target": self._target(target), "poll": poll, "options": list(options)})

    @staticmethod
    def _target(target: ConversationTarget) -> dict[str, Any]:
        return {"kind": "dm" if target.conversation_type == "dm" else "group",
                "id": target.conversation_id, "thread": target.thread}

    async def _settled(self, op: str, target: ConversationTarget,
                       request: dict[str, Any]) -> SendResult:
        """Read a lost answer back by id; an unsupported op is refused before any effect."""
        try:
            allowed = await self._recipient_allowed(target)
        except Exception as error:  # noqa: BLE001 — raising would read as an uncertain act
            log.error("recipient check failed; %s not sent: error=%s", op, type(error).__name__)
            allowed = False
        if not allowed:
            return SendResult(ok=False)
        action_id = self._next_action_id(op)
        try:
            data = await self._action(op, request, action_id)
        except BridgeUnavailableError:
            data = await self._reconcile(action_id)
        state = data.get("state")
        if state == "confirmed":
            ref = data.get("platform_ref") or None
            return SendResult(ok=True, timestamp=data.get("platform_ms"),
                              platform_message_id=ref,
                              platform_message_ids=(str(ref),) if ref else ())
        if state in _IN_DOUBT:
            return SendResult(ok=False, uncertain=True)
        if state == "rejected":
            return SendResult(ok=False, supported=data.get("outcome") != "unsupported")
        raise BridgeUnavailableError(f"{op} left {state}")

    async def react(self, *, target: ConversationTarget, emoji: str,
                    to_author: str, to_timestamp: int,
                    to_message_id: str = "", remove: bool = False
                    ) -> ReactionResult:
        request = {"target": {"kind": "dm" if target.conversation_type == "dm" else "group",
                              "id": target.conversation_id, "thread": target.thread},
                   "emoji": emoji, "to_author": to_author,
                   "to_timestamp": to_timestamp, "to_message_id": to_message_id,
                   "remove": remove}
        data = await self._action("react", request, self._next_action_id("react"))
        state = data["state"]
        if state == "confirmed":
            return ReactionResult(ok=True)
        # The shared action service answers `state: rejected` with `outcome: unsupported`.
        if state == "unsupported" or data.get("outcome") == "unsupported":
            return ReactionResult(ok=False, supported=False)
        if state in ("rejected", "uncertain"):
            return ReactionResult(ok=False)
        raise BridgeUnavailableError(f"react left {state}")

    async def health(self) -> AdapterHealth:
        try:
            data = await self._get("/v1/health")
            aside, oldest = data.get("set_aside"), data.get("set_aside_oldest_seconds")
            return AdapterHealth(
                platform=self.platform, connected=bool(data.get("ok")),
                degraded=bool(data.get("degraded", False)),
                detail=str(data.get("detail") or ""),
                signed_out=(data.get("paired") is False or data.get("token") == "refused"
                            or data.get("session") in _ENDED_SESSIONS),
                set_aside=aside if type(aside) is int else None,
                set_aside_oldest_seconds=(float(oldest) if isinstance(oldest, int | float)
                                          and not isinstance(oldest, bool) else None))
        except BridgeUnavailableError as exc:
            return AdapterHealth(platform=self.platform, connected=False,
                                 detail=str(exc))


class BridgeMediaSource:
    """The `MediaSource` whose bytes live in bridge custody — `ref.platform_id`
    is the attachment custody key the bridge stored under PUT
    /v1/attachments at capture time."""

    def __init__(self, platform: str, endpoint: BridgeEndpoint) -> None:
        self.platform = platform
        self._endpoint = endpoint

    async def fetch(self, *, ref: Any) -> Any:
        from nora.domain.media import MediaBytes
        if not attachment_key_ok(ref.platform_id):
            # No bridge holds bytes under such a key, and it could name another path of the bridge.
            return MediaBytes(available=False, reason="absent")
        try:
            async with aiohttp.ClientSession(headers={
                    "Authorization": f"Bearer {self._endpoint.token}"}) as s, s.get(
                    f"{self._endpoint.base_url}/v1/attachments/{ref.platform_id}",
                    timeout=aiohttp.ClientTimeout(total=60)) as resp:
                if resp.status == 200:
                    return MediaBytes(available=True, data=await resp.read())
                if resp.status == 404:
                    return MediaBytes(available=False, reason="absent")
                return MediaBytes(available=False,
                                  reason=f"bridge_{resp.status}")
        except (TimeoutError, aiohttp.ClientError):
            return MediaBytes(available=False, reason="bridge_unreachable")


def _member_record(m: object) -> bool:
    """A signal-cli member record whose id fields are strings or null (hidden)."""
    return isinstance(m, dict) and bool(ids_of(m)) and all(
        m[k] is None or isinstance(m[k], str) for k in ("number", "uuid", "username") if k in m)


class BridgeRoster:
    """Read platform-specific group identifiers through the bridge roster operation. Fails closed:
    an unlisted group or malformed member is unavailable."""

    def __init__(self, platform: str, endpoint: BridgeEndpoint) -> None:
        self.platform = platform
        self._endpoint = endpoint

    async def roster(self, *, conversation_id: str) -> Roster:
        try:
            async with aiohttp.ClientSession(headers={
                    "Authorization": f"Bearer {self._endpoint.token}"}) as s, s.post(
                    f"{self._endpoint.base_url}/v1/reads",
                    json={"op": "roster", "params": {"conversation_id": conversation_id}},
                    timeout=aiohttp.ClientTimeout(total=30)) as resp:
                if resp.status != 200:
                    log.warning("%s roster read returned HTTP %s", self.platform, resp.status)
                    return Roster(available=False)
                data = await resp.json()
        except (TimeoutError, aiohttp.ClientError, ValueError) as exc:
            log.warning("%s roster read failed: %s", self.platform, type(exc).__name__)
            return Roster(available=False)
        if not isinstance(data, dict):
            return Roster(available=False)
        members = data.get("members")
        name = data["name"] if isinstance(data.get("name"), str) else ""
        if data.get("available") is not True or not isinstance(members, list):
            return Roster(available=False, room_name=name)
        if self.platform == "whatsapp":
            if any(not isinstance(m, list) or not m
                   or any(not isinstance(i, str) or not i for i in m) for m in members):
                return Roster(available=False)
            return Roster(available=True, members=tuple(frozenset(m) for m in members),
                          room_name=name)
        if any(not _member_record(m) for m in members):
            return Roster(available=False)
        return Roster(available=True, members=tuple(ids_of(m) for m in members), room_name=name)
