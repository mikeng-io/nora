"""The recognition notice's words, when it is refused outright, and how an attempt is settled."""

from __future__ import annotations

import re
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import ValidationError

from nora.agent.egress import scan_reply
from nora.agent.markdown import render_markdown
from nora.app.recognition_notice import build_recognition_notifier, notice_text
from nora.config import RecognitionConfig
from nora.domain.models import DeliveryStatus
from nora.domain.recognition import NoticeEvidence, notice_outcome

PORTAL = "https://portal.example"


@pytest.mark.parametrize(("language", "chinese"), [
    ("yue-Hant-HK", True), ("zh-Hant-TW", True), ("en-GB", False), ("fr", False), ("", False),
])
def test_the_words_follow_the_deployments_language_and_name_the_page(
    language: str, chinese: bool,
) -> None:
    text = notice_text(language=language, portal_url=PORTAL)

    assert bool(re.search(r"[\u4e00-\u9fff]", text)) is chinese
    assert text.endswith(f"{PORTAL}/you")
    sentences = [s for s in re.split(r"[.。]\s*", text.removesuffix(f"{PORTAL}/you")) if s]
    assert len(sentences) == 5
    # The guards every message passes leave the words as they are.
    assert render_markdown(text).text == text and scan_reply(text) is None


def _build(**over: Any) -> Any:
    recognition = RecognitionConfig(**{"enabled": True, "notice_enabled": True} | over.pop(
        "recognition", {}))
    cfg = SimpleNamespace(
        media=SimpleNamespace(recognition=recognition),
        documents=SimpleNamespace(public_url=over.pop("public_url", PORTAL)),
        doctrine=SimpleNamespace(canary="CANARY-1", language_hint="en"),
        content_checks=SimpleNamespace(enabled=False),
    )
    room = SimpleNamespace(access=None, policy=None, rosters={}, adapters={}, records=None)
    return build_recognition_notifier(
        cfg, None, room, is_live=lambda _: True,  # type: ignore[arg-type]
        doctrine_store=None, metrics=None, clock=None)  # type: ignore[arg-type]


def test_nothing_is_sent_unless_both_switches_are_on_and_both_are_off_by_default() -> None:
    assert _build() is not None
    assert _build(recognition={"notice_enabled": False}) is None
    assert _build(recognition={"enabled": False}) is None
    assert not RecognitionConfig().enabled and not RecognitionConfig().notice_enabled


def test_without_a_portal_address_the_notice_is_refused(caplog: pytest.LogCaptureFixture) -> None:
    assert _build(public_url="") is None
    assert "public_url is not set" in caplog.text


@pytest.mark.parametrize(("url", "local"), [
    ("http://face-recogniser:8000", True), ("http://127.0.0.1:8000", True),
    ("http://localhost:8000", True), ("https://faces.example.com", False),
    ("http://192.0.2.10:8000", False), ("face-recogniser:8000", False), ("", False),
])
def test_recognition_cannot_be_enabled_with_a_matcher_not_known_to_be_on_this_machine(
    url: str, local: bool,
) -> None:
    assert RecognitionConfig(url=url).enabled is False
    if local:
        assert RecognitionConfig(enabled=True, url=url).url == url
    else:
        with pytest.raises(ValidationError, match="must be on this machine"):
            RecognitionConfig(enabled=True, url=url)


@pytest.mark.parametrize(("delivery", "ledger", "ledgered", "outcome"), [
    ("sent", None, False, "told"),
    ("uncertain", "confirmed", False, "told"),
    (None, "confirmed", False, "told"),
    ("failed", None, False, "not_sent"),
    ("failed", "rejected", False, "not_sent"),
    ("failed", "started", True, "open"),
    ("uncertain", "uncertain", True, "open"),
    (None, None, False, "open"),
    ("uncertain", None, False, "open"),
    ("uncertain", None, True, "not_sent"),
])
def test_an_attempt_is_settled_only_by_proof(
    delivery: str | None, ledger: str | None, ledgered: bool, outcome: str,
) -> None:
    answer = DeliveryStatus(delivery) if delivery else None

    assert notice_outcome(
        NoticeEvidence(7, ledger), delivery=answer, ledgered=ledgered) == outcome


def test_an_attempt_with_no_outbound_line_never_left() -> None:
    assert notice_outcome(NoticeEvidence(None), delivery=None, ledgered=False) == "not_sent"
