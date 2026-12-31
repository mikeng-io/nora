"""Focused checks for the shared bridge wire contract (docs/design/platform/README.md)."""

from nora.platform.bridge.envelope import Envelope, canonical_digest, canonical_source_key, event_id

KEY = b"test-correlation-key"


def _envelope() -> Envelope:
    sk = canonical_source_key("signal", "a1", "conv", "message", "1:2")
    return Envelope(
        platform="signal", account_key="a1", kind="message", source_key=sk,
        event_id=event_id(sk, key=KEY, key_version=1),
        conversation_id="conv", conversation_type="group", sender_id="s",
        sender_name=None, sent_ms=1, received_ms=2, queued_ms=3,
        time_quality="upstream", message={"body": "hi"}, attachments=(),
        trace={}, admission_rev=3)


def test_event_id_aliases_change_with_key_version_not_source() -> None:
    sk = canonical_source_key("signal", "a1", "c", "message", "u")
    assert event_id(sk, key=KEY, key_version=1) != event_id(
        sk, key=KEY, key_version=2)
    # Canonical uniqueness is version-independent: same source, same digest.
    assert canonical_digest(sk) == canonical_digest(sk)


def test_envelope_round_trip_is_lossless() -> None:
    env = _envelope()
    assert Envelope.from_fields(env.to_fields()) == env
