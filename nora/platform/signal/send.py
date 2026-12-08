"""signal-cli JSON-RPC send. Returns SendResult; never raises to the caller."""

from __future__ import annotations

import base64
import logging
import os
from collections.abc import Awaitable, Callable, Mapping, Set

import aiohttp

from ...domain.models import ConversationTarget
from ...domain.ports import (
    LinkPreview,
    Mention,
    OutboundAttachment,
    OutboundQuote,
    SendResult,
    TextStyle,
)
from ...domain.utf16 import utf16_len

log = logging.getLogger("nora.signal.send")


def _mention_params(mentions: tuple[Mention, ...]) -> list[str]:
    """`Mention`s as signal-cli's `start:length:recipient` strings."""
    out = []
    for m in mentions:
        if m.start < 0 or m.length <= 0 or not m.recipient or ":" in m.recipient[:1]:
            log.error("dropping a malformed mention range (start=%s, length=%s)",
                      m.start, m.length)
            continue
        out.append(f"{m.start}:{m.length}:{m.recipient}")
    return out


def _text_style_params(styles: tuple[TextStyle, ...], text: str) -> list[str]:
    """`TextStyle`s as signal-cli's `start:length:STYLE` strings."""
    limit = utf16_len(text)
    out = []
    for style in styles:
        if style.start < 0 or style.length <= 0 or style.start + style.length > limit:
            log.error(
                "dropping a malformed text style (start=%s, length=%s, limit=%s)",
                style.start, style.length, limit,
            )
            continue
        out.append(f"{style.start}:{style.length}:{style.style.value}")
    return out


def _preview_params(preview: LinkPreview) -> dict[str, str]:
    """The four `preview*` scalars, omitting the two that are optional-and-empty."""
    params = {"previewUrl": preview.url, "previewTitle": preview.title}
    if preview.description:
        params["previewDescription"] = preview.description
    if preview.image_data_uri:
        params["previewImage"] = preview.image_data_uri
    return params


def _retry_after_seconds(value: str | None) -> float | None:
    """Parse a `Retry-After` header as seconds. Only the delta-seconds form is handled —
    signal-cli has no documented use of the HTTP-date form.
    """
    if not value:
        return None
    try:
        return float(value)
    except ValueError:
        return None


def _sent_timestamp(body: object) -> int | None:
    """The PLATFORM's own sent-timestamp out of a JSON-RPC `send` result."""
    if not isinstance(body, dict):
        return None
    result = body.get("result")
    if not isinstance(result, dict):
        return None
    value = result.get("timestamp")
    # `bool` is an `int` in Python and `True` would silently become 1.
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def __getattr__(name: str):
    # Test guard: `_PYTEST_GUARD` reads True whenever the caller is
    # currently running under pytest, so tests can assert the real send path is
    # inert. Evaluated live via PEP 562 module __getattr__ (not frozen at import
    # time): PYTEST_CURRENT_TEST is only set during a test's setup/call/teardown,
    # never during collection, so a plain module-level constant would freeze at
    # whatever value happened to hold when some test file first imports this
    # module at collection time — which is order-dependent and wrong.
    if name == "_PYTEST_GUARD":
        return "PYTEST_CURRENT_TEST" in os.environ
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


#: Every params key that carries DECORATION rather than the message. Named so
#: the undecorated retry below cannot drift from the block that sets them: a new
#: decoration key added to `send` without an entry here would be retried WITH the
#: thing that may have caused the rejection.
_DECORATION_KEYS = ("mention", "textStyle", "previewUrl", "previewTitle",
                    "previewDescription", "previewImage")


#: Seconds allowed for a send that CARRIES BYTES, as opposed to one that carries a
#: sentence. The flat 10 s below is sized for a text send, which returns in well under a
#: second; an attachment rides as a base64 `data:` URI in the JSON-RPC body, so a
#: megabyte-scale picture is two orders of magnitude more to serialize, ship and have
#: signal-cli hand to the service.
ATTACHMENT_TIMEOUT_SECONDS = 60.0


class SignalSender:
    def __init__(
        self, base_url: str, *, timeout: float = 10.0,
        dm_recipients: Set[str] | None = frozenset(),
        dm_gate: Callable[[str], Awaitable[bool]] | None = None,
    ) -> None:
        # The direct-message addresses this sender may reach: every Signal id
        # in `identity.toml` (`Persons.direct_addresses`). Empty by default, so
        # a sender nobody handed the set to refuses every direct message.
        # `None` lifts the check entirely — the bridge's case: the bridge
        # holds no policy file, so a second check here could only refuse with
        # an empty set. The app-side check in `send_via_bridge` is the real
        # guard, and it only fires when the app's set is POPULATED — an
        # empty-set deployment admits every DM the action owner gate admits,
        # which is the accepted trust shape on every other bridge platform.
        # `dm_gate` is the managed backend's live version of the set: consulted
        # FIRST when present, answered per send, and an outage fails the send —
        # never an allow.
        self._dm_recipients = dm_recipients
        self._dm_gate = dm_gate
        self._base_url = base_url.rstrip("/")
        self._timeout = aiohttp.ClientTimeout(total=timeout)
        # A SECOND budget rather than one raised for everything: a text send
        # that has not answered in ten seconds IS wedged, and waiting a minute
        # on it would hold a reply the room is actually waiting for. The two
        # sends have different shapes and deserve different patience.
        self._attachment_timeout = aiohttp.ClientTimeout(
            total=max(timeout, ATTACHMENT_TIMEOUT_SECONDS),
        )

    async def _rpc(
        self, payload: Mapping[str, object], client_timeout: aiohttp.ClientTimeout | None,
    ) -> tuple[int, str | None, object]:
        """One POST to signal-cli's JSON-RPC endpoint: the HTTP status, its `Retry-After`,
        and the body (read only on a 200).
        """
        async with (
            aiohttp.ClientSession(timeout=client_timeout) as session,
            session.post(f"{self._base_url}/api/v1/rpc", json=payload) as resp,
        ):
            if resp.status != 200:
                return resp.status, resp.headers.get("Retry-After"), None
            return resp.status, None, await resp.json()

    async def _dm_refusal(self, address: str) -> str | None:
        """The refusal log line for a denied DM, `None` when admitted."""
        if self._dm_gate is not None and not await self._dm_gate(address):
            return "refusing a direct message to an address the identity backend does not know"
        if (self._dm_gate is None and self._dm_recipients is not None
                and address not in self._dm_recipients):
            return "refusing a direct message to an address not in identity.toml"
        return None

    async def send(
        self,
        target: ConversationTarget,
        text: str,
        *,
        mentions: tuple[Mention, ...] = (),
        styles: tuple[TextStyle, ...] = (),
        preview: LinkPreview | None = None,
        attachments: tuple[OutboundAttachment, ...] = (),
        quote: OutboundQuote | None = None,
        request_id: str = "",
    ) -> SendResult:
        # A direct message goes only to somebody in `identity.toml`: any
        # other address is refused here, before a byte
        # leaves, whatever path asked. Its logs name it "dm", never the
        # number or ACI, which would be an identifier at rest in a log file.
        where = target.conversation_id
        if target.conversation_type == "dm":
            where = "dm"
            refusal = await self._dm_refusal(target.conversation_id)
            if refusal is not None:
                log.error(refusal)
                return SendResult(ok=False)
            params: dict[str, object] = {
                "recipient": [target.conversation_id], "message": text,
            }
        elif target.conversation_type == "group":
            params = {"groupId": target.conversation_id, "message": text}
        else:
            log.error("refusing to send to conversation_type=%r", target.conversation_type)
            return SendResult(ok=False)
        # Every decoration key is ABSENT when there is nothing to say, never
        # present and empty. An empty `mention: []` is harmless today, but the
        # whole point of a plain message's payload being exactly two keys is
        # that a reader can see what one looks like on the wire — and an
        # argparse4j namespace with an empty list in it is a different object
        # from one without the key, which is the kind of difference that turns
        # out to matter on the version nobody tested against.
        if ranges := _mention_params(mentions):
            params["mention"] = ranges
        if spans := _text_style_params(styles, text):
            params["textStyle"] = spans
        if preview is not None:
            params.update(_preview_params(preview))
        if quote is not None:
            # `quoteTimestamp` + `quoteAuthor`, and BOTH are required: the
            # daemon checks the author at bytecode offset 464 — a request
            # carrying a timestamp and no author fails with "Quote author
            # parameter is missing". Sending one without the other is a
            # refused send, not an unthreaded one.
            params["quoteTimestamp"] = quote.ts
            params["quoteAuthor"] = quote.author_id
        if attachments:
            params["attachments"] = [
                f"data:{a.media_type};filename={a.filename};base64,"
                f"{base64.b64encode(a.content).decode('ascii')}"
                for a in attachments
            ]
        payload = {
            "jsonrpc": "2.0",
            "method": "send",
            "params": params,
            "id": request_id or "nora",
        }
        # Chosen off the payload actually being sent, not off the caller's
        # intent: a retry that has DROPPED its decoration still carries its
        # attachments, and picking the budget here means the two can never
        # disagree about which kind of send this is.
        timeout = self._attachment_timeout if attachments else self._timeout
        try:
            status, retry_after_header, body = await self._rpc(payload, timeout)
            if status == 429:
                retry_after = _retry_after_seconds(retry_after_header)
                log.error("send rate-limited: HTTP 429 (conversation=%s, id=%s)",
                          where, request_id)
                return SendResult(ok=False, retryable=True, retry_after=retry_after)
            if status != 200:
                log.error("send failed: HTTP %s (conversation=%s, id=%s)",
                          status, where, request_id)
                return SendResult(ok=False)
        except TimeoutError:
            # ITS OWN BRANCH, and the log line says what a timeout means: «I
            # stopped waiting», never «it did not arrive» (a timed-out send
            # may have landed). `SendResult` carries no third state, so this
            # still returns `ok=False` and the model is told it failed. The
            # honest fix is a `confirmed` axis on `SendResult`, which every
            # caller on four platforms would have to learn, and which must NOT
            # be `retryable`, because retrying a send that already landed posts
            # the picture twice.
            #
            # The wider budget above keeps this branch from firing for the
            # ordinary case.
            log.error(
                "send timed out after %ss — the message may STILL have arrived; "
                "this is not evidence it did not (conversation=%s, id=%s, "
                "attachments=%d)",
                (timeout.total if timeout else None),
                where, request_id, len(attachments),
            )
            return SendResult(ok=False)
        except Exception as exc:               # noqa: BLE001 — a send failure is never fatal
            log.error("send failed: %s (conversation=%s, id=%s)",
                      type(exc).__name__, where, request_id)
            return SendResult(ok=False)
        if isinstance(body, dict) and body.get("error"):
            # RETRY ONCE, UNDECORATED, and this is the one retry in the send path.
            # Decoration is a nicety; the message is not. Four of the params
            # here — the `preview*` scalars — are not covered by the live-daemon
            # probe, because `getString` has no parse step and a read key is
            # indistinguishable from an ignored one; and `previewImage`'s `data:`
            # URI acceptance rests on a jar reading. If any of that is wrong,
            # signal-cli rejects the CALL, not the card, so `ok=False` here means
            # the group hears NOTHING — and URL-carrying replies are common
            # (DEC-89), so that would be the common case rather than a corner.
            #
            # R-5 says silence beats a wrong answer; it does not say silence beats
            # a PLAIN answer. Losing a preview card is invisible to the group;
            # losing the reply is the failure this whole codebase is built to
            # avoid. So a decorated send that is rejected is retried once with the
            # decoration dropped, and only a bare send that ALSO fails is a real
            # failure. Guarded on `params` having had decoration at all, so an
            # undecorated rejection is not retried twice — a genuine refusal
            # (blocked, not a member, bad group id) still fails on the first call.
            decorated = any(k in params for k in _DECORATION_KEYS)
            log.error(
                "send rejected by signal-cli (conversation=%s, id=%s, decorated=%s)",
                where, request_id, decorated,
            )
            if not decorated:
                return SendResult(ok=False)
            log.warning(
                "retrying the send UNDECORATED (conversation=%s, id=%s) — the "
                "reply matters, the card does not", where, request_id,
            )
            return await self.send(target, text, attachments=attachments, request_id=request_id)
        # A COUNT of mentions, never the recipients — the same rule
        # `Deliverer` follows for the reply text. An ACI in a log line is an
        # identifier at rest in a file the operator greps, which R-18 is about
        # as much as it is about the group.
        log.info("sent %d chars to %s (id=%s, mentions=%d, styles=%d, preview=%s)",
                 len(text), where, request_id,
                 len(mentions), len(styles), preview is not None)
        return SendResult(ok=True, timestamp=_sent_timestamp(body))
# Retained citation: R-5
# Retained citation: DEC-87
# Retained citation: R-5
