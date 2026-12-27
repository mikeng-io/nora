"""Live calls: one person talking with Nora aloud. The page's line, the public door's part in it and
the call host that joins it to a speech model (docs/design/voice/live-call.md). Her part, the live
pass, is `nora.engagement.live`."""

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from nora.calls import wire as wire
    from nora.calls.adapters.door import DoorCalls as DoorCalls
    from nora.calls.adapters.offers import CallOfferItem as CallOfferItem
    from nora.calls.adapters.offers import call_offers_route as call_offers_route

_EXPORTS = {"DoorCalls": "adapters.door", "CallOfferItem": "adapters.offers",
            "call_offers_route": "adapters.offers"}


def __getattr__(name: str) -> Any:
    """Load a part when it is asked for: the public door never loads the host's."""
    import importlib

    if name == "wire":
        return importlib.import_module(f"{__name__}.wire")
    if name in _EXPORTS:
        return getattr(importlib.import_module(f"{__name__}.{_EXPORTS[name]}"), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
