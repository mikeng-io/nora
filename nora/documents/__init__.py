"""Publish portal documents from the closed web component catalogue. Regenerate the schema, prompt
and acceptance corpus with npm run documents:emit so Zod, ajv and Python agree. The checker owns
Nora's verdict."""

from importlib import resources
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from nora.documents import wire as wire
    from nora.documents.adapters.api import (
        DocumentBlobRef as DocumentBlobRef,
    )
    from nora.documents.adapters.api import (
        documents_blob_route as documents_blob_route,
    )
    from nora.documents.adapters.api import (
        documents_operations_route as documents_operations_route,
    )
    from nora.documents.adapters.api import (
        documents_route as documents_route,
    )
    from nora.documents.app.audience import (
        DocumentChangeAudience as DocumentChangeAudience,
    )
    from nora.documents.app.changes import (
        RestoreResult as RestoreResult,
    )
    from nora.documents.app.changes import (
        StateChangeResult as StateChangeResult,
    )
    from nora.documents.app.changes import (
        change_document_state as change_document_state,
    )
    from nora.documents.app.changes import (
        restore_revision as restore_revision,
    )
    from nora.documents.app.media import (
        RASTER_MEDIA_TYPES as RASTER_MEDIA_TYPES,
    )
    from nora.documents.app.media import (
        encode_blob_key as encode_blob_key,
    )
    from nora.documents.app.media import (
        is_full_sha as is_full_sha,
    )
    from nora.documents.app.media import (
        load_document_picture as load_document_picture,
    )
    from nora.documents.app.media import (
        sniff_raster as sniff_raster,
    )

_API_EXPORTS = frozenset({
    "DocumentBlobRef", "documents_route", "documents_operations_route", "documents_blob_route",
})
_CHANGES_EXPORTS = frozenset({
    "RestoreResult",
    "StateChangeResult",
    "change_document_state",
    "restore_revision",
})
_MEDIA_EXPORTS = frozenset({
    "RASTER_MEDIA_TYPES",
    "encode_blob_key",
    "is_full_sha",
    "load_document_picture",
    "sniff_raster",
})


def __getattr__(name: str) -> Any:
    # `wire` and API adapters resolve lazily: the checker below stays importable without the
    # adapter tree (the "document checker imports nothing of ours" contract).
    if name == "wire":
        import importlib

        return importlib.import_module(f"{__name__}.wire")
    if name in _API_EXPORTS:
        import importlib

        api = importlib.import_module(f"{__name__}.adapters.api")
        return getattr(api, name)
    if name == "DocumentChangeAudience":
        import importlib

        return importlib.import_module(f"{__name__}.app.audience").DocumentChangeAudience
    if name in _CHANGES_EXPORTS:
        import importlib

        changes = importlib.import_module(f"{__name__}.app.changes")
        return getattr(changes, name)
    if name in _MEDIA_EXPORTS:
        import importlib

        media = importlib.import_module(f"{__name__}.app.media")
        return getattr(media, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def catalog_prompt() -> str:
    """The generated catalog prompt: what a model is told to write a document against."""
    return resources.files(__name__).joinpath("catalog-prompt.md").read_text("utf-8")


def card_prompt() -> str:
    """What Nora is told to write a card against, generated from the portal's blocks."""
    return resources.files(__name__).joinpath("card-prompt.md").read_text("utf-8")
