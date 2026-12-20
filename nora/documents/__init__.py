"""Publish portal documents from the closed web component catalogue. Regenerate the schema, prompt
and acceptance corpus with npm run documents:emit so Zod, ajv and Python agree. The checker owns
Nora's verdict."""

from importlib import resources
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from nora.documents import wire as wire
    from nora.documents.adapters.api import (
        DocumentCreator as DocumentCreator,
    )
    from nora.documents.adapters.api import (
        DocumentDetail as DocumentDetail,
    )
    from nora.documents.adapters.api import (
        DocumentItem as DocumentItem,
    )
    from nora.documents.adapters.api import (
        DocumentListParams as DocumentListParams,
    )
    from nora.documents.adapters.api import (
        DocumentQueryParams as DocumentQueryParams,
    )
    from nora.documents.adapters.api import (
        DocumentRevisionDetail as DocumentRevisionDetail,
    )
    from nora.documents.adapters.api import (
        DocumentRevisionItem as DocumentRevisionItem,
    )
    from nora.documents.adapters.api import (
        documents_route as documents_route,
    )

_API_EXPORTS = frozenset(
    {
        "DocumentCreator",
        "DocumentDetail",
        "DocumentItem",
        "DocumentListParams",
        "DocumentQueryParams",
        "DocumentRevisionDetail",
        "DocumentRevisionItem",
        "documents_route",
    }
)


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
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def catalog_prompt() -> str:
    """The generated catalog prompt: what a model is told to write a document against."""
    return resources.files(__name__).joinpath("catalog-prompt.md").read_text("utf-8")
