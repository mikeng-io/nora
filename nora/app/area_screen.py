"""Shared safety screen for geocoded place areas."""

from nora.agent.security import looks_like_coordinate, scan_identifiers
from nora.domain.ports import PlaceArea


def screened_area(area: PlaceArea | None, *, content_checks: bool = True) -> PlaceArea | None:
    """Remove area names that carry identifiers or coordinates."""
    if area is None:
        return None

    def clean(name: str | None) -> str | None:
        if (
            not name
            or scan_identifiers(name, content_checks=content_checks) is not None
            or (content_checks and looks_like_coordinate(name))
        ):
            return None
        return name

    return PlaceArea(district=clean(area.district), city=clean(area.city)) or None
