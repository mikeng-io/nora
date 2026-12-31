from collections.abc import Callable
from dataclasses import dataclass
from hashlib import blake2b
from typing import Any

from nora.agent.egress import LeakGuard, scan_reply
from nora.app.startup import StartupError
from nora.documents.adapters.tools import build as _build
from nora.documents.adapters.tools import room_document_read as room_document_read
from nora.documents.app.asked_about import AskedAboutDocuments
from nora.documents.app.readers import ClearedReaders as ClearedReaders
from nora.domain.documents import DocumentReaders, DocumentStore
from nora.infra.sql.documents import SqlDocumentStore

"""Compose this area's tool adapters from shared dependencies."""

#: How many texts' verdicts a screen keeps; the oldest goes first.
SCREENED_TEXTS = 4096


def tool_specs(deps):
    return _build(deps)


def asked_about(
    store: DocumentStore, *, readers: DocumentReaders, screen: Callable[[str], str | None],
) -> AskedAboutDocuments:
    return AskedAboutDocuments(store=store, readers=readers, screen=screen)


@dataclass(frozen=True)
class StoresWiring:
    documents_store: Any


def stores(engine) -> StoresWiring:
    documents_store: DocumentStore = SqlDocumentStore(engine)
    return StoresWiring(documents_store=documents_store)


@dataclass(frozen=True)
class GroundWiring:
    cognition_context_screen: Any


def context_screen(
    *, content_checks: Any, doctrine_store: Callable[[], Any], canary: Any,
) -> Callable[[str], str | None]:
    """The autonomous read's screen: the reply scan plus the doctrine canary.
    `doctrine_store` is a getter, because it is built after the screen is bound."""
    kept: dict[str, tuple[LeakGuard, dict[bytes, str | None]]] = {}

    def screen(text: str) -> str | None:
        doctrine = doctrine_store().get(applies_to="cognition")
        if doctrine.sha256 not in kept:
            kept.clear()
            kept[doctrine.sha256] = (LeakGuard(doctrine, canary), {})
        guard, verdicts = kept[doctrine.sha256]
        # By its digest, so that nobody's words are held here.
        key = blake2b(text.encode("utf-8", "surrogatepass"), digest_size=16).digest()
        if key not in verdicts:
            if len(verdicts) >= SCREENED_TEXTS:
                del verdicts[next(iter(verdicts))]
            verdicts[key] = (scan_reply(text, content_checks=content_checks)
                             or guard.check(text))
        return verdicts[key]
    return screen


def ground(cfg, content_checks, doctrine_store) -> GroundWiring:
    _require_a_sendable_public_url(cfg.documents.public_url, content_checks=content_checks)
    cognition_context_screen = context_screen(
        content_checks=content_checks,
        doctrine_store=doctrine_store,
        canary=cfg.doctrine.canary,
    )
    return GroundWiring(
        cognition_context_screen=cognition_context_screen,
    )


def _require_a_sendable_public_url(public_url: str, *, content_checks: bool = True) -> None:
    """Refuse to start when egress would block the link she is told to send."""
    if not public_url:
        return
    link = f"{public_url}/documents/{'0' * 12}"
    kind = scan_reply(link, content_checks=content_checks)
    if kind is not None:
        raise StartupError(
            f"[documents] public_url = {public_url!r}: egress would block the link she "
            f"sends ({kind}) — refusing to start rather than silently dropping every reply "
            f"that carries a document link"
        )
