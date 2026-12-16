"""Share the live tag doctrine store and reload behavior so signed-in viewers see the same doctrine.
Expose only name, description, version and body because authority metadata and paths are
internal."""

from __future__ import annotations

from typing import Any

from nora.doctrine.loader import DoctrineStore


def build_doctrine_payload(*, doctrine_store: DoctrineStore) -> list[dict[str, Any]]:
    doctrine = doctrine_store.get(applies_to="tag")
    return [
        {
            "name": section.name,
            "description": section.description,
            "version": section.version,
            "body": section.body.strip(),
        }
        for section in doctrine.sections
    ]
