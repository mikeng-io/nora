"""Publish portal documents from the closed web component catalogue. Regenerate the schema, prompt
and acceptance corpus with npm run documents:emit so Zod, ajv and Python agree. The checker owns
Nora's verdict."""

from importlib import resources
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from nora.documents import wire as wire
    from nora.documents.adapters.api import (
        documents_blob_route as documents_blob_route,
    )
    from nora.documents.adapters.api import (
        documents_route as documents_route,
    )
    from nora.documents.app.media import (
        decode_blob_key as decode_blob_key,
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

_API_EXPORTS = frozenset({"documents_route", "documents_blob_route"})
_MEDIA_EXPORTS = frozenset({
    "decode_blob_key",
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
    if name in _MEDIA_EXPORTS:
        import importlib

        media = importlib.import_module(f"{__name__}.app.media")
        return getattr(media, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def catalog_prompt() -> str:
    """The generated catalog prompt: what a model is told to write a document against."""
    return resources.files(__name__).joinpath("catalog-prompt.md").read_text("utf-8")
