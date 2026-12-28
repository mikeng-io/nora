"""What her record says of earlier rooms is asked before she serves; not knowing is not "never"."""

from __future__ import annotations

from pathlib import Path

import pytest

from nora.config_reload import ReloadFiles
from nora.obs.metrics import Metrics
from nora.policy import PolicyError

_ROOMS = '[[conversations]]\nplatform = "signal"\nid = "g1"\n'


class _Record:
    def __init__(self, *, unreadable: int, earlier: str) -> None:
        self.unreadable, self.earlier, self.written = unreadable, earlier, []

    async def record_reload(self, file: str, path: Path, content: str) -> None:
        self.written.append(file)

    async def recorded_contents(self, file: str) -> list[str]:
        if self.unreadable:
            self.unreadable -= 1
            raise ConnectionError("the database is away")
        return [self.earlier]


def _emptied(root: Path, **kw: object) -> ReloadFiles:
    (root / "policy.toml").write_text('default = "deny"\n')
    (root / "identity.toml").write_text('[persons.miles]\nname = "Miles"\n')
    return ReloadFiles(policy_path=root / "policy.toml", identity_path=root / "identity.toml",
                       ai_peer="nora", metrics=Metrics(), **kw)


async def test_a_record_that_cannot_be_read_holds_the_start_until_it_can(tmp_path: Path):
    record = _Record(unreadable=2, earlier=_ROOMS)
    waited: list[float] = []

    async def sleep(seconds: float) -> None:
        assert not record.written, "she went on without knowing"
        waited.append(seconds)

    with pytest.raises(PolicyError):
        await _emptied(tmp_path).record_with(
            record, boot_config=(tmp_path / "config.toml", b""), sleep=sleep)

    assert len(waited) == 2 and not record.written
