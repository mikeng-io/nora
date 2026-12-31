"""A release image that the registry refuses is pushed once more, and no more than that."""

# ruff: noqa: F811 — importing a pytest fixture and then naming it as a test
# parameter is how a fixture is used.

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from tests.unit.test_release_deployment import publisher_source  # noqa: F401 — used by name


@pytest.mark.parametrize('refused', [1, 2])
def test_a_push_the_registry_refuses_gets_one_more_try_without_the_cache(
        publisher_source, monkeypatch, refused):
    bundle, state, git = publisher_source
    built, real_execute = [], subprocess.run

    def execute(command, **kwargs):
        if command[:3] != ['docker', 'buildx', 'build']:
            return real_execute(command, **kwargs)
        built.append(command)
        # A try that is refused may have written its digest already.
        Path(command[command.index('--metadata-file') + 1]).write_text(
            json.dumps({'containerimage.digest': f'sha256:{len(built)}' + 'a' * 63}))
        if len(built) <= refused:
            raise subprocess.CalledProcessError(1, command)
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(subprocess, 'run', execute)
    monkeypatch.setattr(sys, 'argv', ['release_bundle.py', 'build', '--channel', 'master',
                                      '--version', git('describe', '--tags'),
                                      '--source', state['current'], '--image', 'voice-sidecar'])
    receipt = Path('release-output/voice-sidecar.json')
    if refused == 2:
        with pytest.raises(subprocess.CalledProcessError):
            bundle.main()
        assert not receipt.exists()
    else:
        bundle.main()
        assert json.loads(receipt.read_text())['artifact']['image'].endswith(
            '@sha256:2' + 'a' * 63)
    first, second = built
    at = first.index('--cache-to')
    assert second == first[:at] + first[at + 2:]
