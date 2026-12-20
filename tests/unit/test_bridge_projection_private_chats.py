"""Who the bridge list lets into a private chat follows the `direct` permission."""

from pathlib import Path

import pytest

from tests.unit.test_bridge_projection import (
    _IDENTITY,
    _POLICY,
    ADA_PHONE,
    _publisher,
    _read,
    _sources,
)

pytestmark = pytest.mark.asyncio


async def test_the_bridge_list_carries_the_verdict_not_the_dm_list(example_config_path: Path):
    """An admin holds `direct` without being in [dm]; a suspended person in [dm] holds nothing."""
    _sources(
        example_config_path.parent,
        policy=_POLICY + '\n[admin]\npersons = ["ada"]\n',
        identity=_IDENTITY.replace('name = "Miles"', 'name = "Miles"\nsuspended = true'),
    )
    pub = _publisher(example_config_path.parent)
    await pub.tick()

    assert _read(pub)["dm_allowed_senders"] == [ADA_PHONE]
