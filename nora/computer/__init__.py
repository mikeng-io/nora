"""Nora's computer, and the `documents` `exports` reads of what it made."""

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from nora.computer import wire as wire
    from nora.computer.adapters.api import (
        computer_exports_blob_route as computer_exports_blob_route,
    )
    from nora.computer.adapters.api import (
        computer_exports_route as computer_exports_route,
    )
    from nora.computer.app.export_reads import (
        is_export_blob_key as is_export_blob_key,
    )

_API_EXPORTS = frozenset({"computer_exports_blob_route", "computer_exports_route"})


def __getattr__(name: str) -> Any:
    if name == "wire":
        import importlib

        return importlib.import_module(f"{__name__}.wire")
    if name in _API_EXPORTS:
        import importlib

        api = importlib.import_module(f"{__name__}.adapters.api")
        return getattr(api, name)
    if name == "is_export_blob_key":
        import importlib

        reads = importlib.import_module(f"{__name__}.app.export_reads")
        return reads.is_export_blob_key
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
