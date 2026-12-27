"""Which priced model a name means. Providers and gateways spell one model differently: with its
maker before it, and with a date or a region behind."""

from __future__ import annotations

import re
from collections.abc import Collection

_BEHIND = re.compile(
    r"(?:[-@:](?:\d{8}|\d{4}-\d{2}-\d{2}|(?:us|eu|europe|asia|global)(?:-[a-z]+-?\d)?))+$")


def _bare(name: str) -> str:
    return name.rsplit("/", 1)[-1].lower()


def _undated(name: str) -> str:
    return _BEHIND.sub("", _bare(name))


def same_model(name: str, priced: Collection[str]) -> str | None:
    """The one of `priced` that `name` means: the same name, else the same without its maker,
    else without a date or region as well. None where none is, or more than one could be. One
    that is priced with its maker is meant by its whole name alone."""
    if name in priced:
        return name
    whole = [one for one in priced if "/" not in one]
    for form in (_bare, _undated):
        wanted = form(name)
        found = [one for one in whole if form(one) == wanted]
        # Of several dates of one model, the price without a date is the model's.
        found = [one for one in found if _bare(one) == wanted] or found
        if found:
            return found[0] if len(found) == 1 else None
    return None
