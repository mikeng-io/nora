"""Route high-confidence requests on the first call only. Abstain on ambiguous intent so the model
retains tool choice."""

from __future__ import annotations

import re

# Match the request for opening hours in Cantonese or English because a place name alone is
# ambiguous.
_HOURS_OPEN = re.compile(
    r"幾點.{0,4}(開|關|收)"          # 幾點開門 / 幾點關門 / 幾點收
    r"|(開門|關門|收工|營業).{0,3}時間"  # 開門時間 / 營業時間
    r"|營業緊|仲營業|仲開緊|開唔開門|仲開唔開"  # still operating / still open (a place)
    r"|opening\s+hours?"
    r"|what\s+time.{0,25}(open|clos)"
    r"|(is|are|still)\b.{0,20}\bopen\b",
    re.IGNORECASE,
)


def route_intent(question: str) -> str | None:
    """Force place_read only for explicit opening-hours questions. None leaves the choice open."""
    if not question:
        return None
    if _HOURS_OPEN.search(question):
        return "place_read"
    return None
