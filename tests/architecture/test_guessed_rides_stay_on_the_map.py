"""A guessed ride is worked out for the map read's answer and reaches nothing else: no tool, no
memory, no statistic and no store imports it."""

from __future__ import annotations

from pathlib import Path

_ROOT = Path(__file__).parents[2]
_MAY = {
    "nora/location/__init__.py",  # the two types a plugin gives its lines in
    "nora/location/wire.py",
    "nora/location/app/days.py",
    "nora/location/domain/days.py",
    "nora/location/domain/ride_check.py",  # counts how often a guess is right, by hand
    "nora/location/adapters/days_api.py",
}


def test_only_the_map_read_imports_the_guess() -> None:
    found = {str(path.relative_to(_ROOT)) for path in (_ROOT / "nora").rglob("*.py")
             if "location.domain.rides" in path.read_text(encoding="utf-8")}
    assert found == _MAY
