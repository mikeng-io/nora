"""A bridge restart that fails its first read of a boot file is not a deny.

The strict boot read is the agent's alone (`ReloadFiles(strict_boot=True)`):
a bridge projection keeps its lenient read, so one transient failure never
replaces a good published scope with `enabled: false`.
"""

from __future__ import annotations

from pathlib import Path

from tests.unit.test_bridge_projection import _enable_account, _publisher, _read, _sources


async def test_a_transient_first_read_on_restart_keeps_the_good_artifact(
    example_config_path: Path, monkeypatch,
):
    """A bridge restart whose first read of policy.toml fails once is not a deny:
    the published scope is not rewritten to `enabled: false`, and the next tick
    still serves it (the strict boot read is the agent's alone)."""
    import pathlib

    _sources(example_config_path.parent)
    _enable_account(example_config_path)
    await _publisher(example_config_path.parent).tick()
    good_bytes = (example_config_path.parent / "bridge-projection" / "p" / "signal.json"
                  ).read_bytes()
    target, reads, real = (example_config_path.parent / "policy.toml").resolve(), [], (
        pathlib.Path.read_bytes)

    def flaky(self):  # the filesystem boundary: the first read after restart fails
        if self.resolve() == target:
            reads.append(self)
            if len(reads) == 1:
                raise PermissionError(13, "Permission denied")
        return real(self)

    monkeypatch.setattr(pathlib.Path, "read_bytes", flaky)
    restarted = _publisher(example_config_path.parent)
    await restarted.tick()
    assert reads  # the failing read happened
    assert restarted.target.read_bytes() == good_bytes  # never rewritten to deny
    await restarted.tick()
    assert _read(restarted)["enabled"] is True
    assert restarted.target.read_bytes() == good_bytes
