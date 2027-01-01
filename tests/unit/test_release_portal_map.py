"""Which box of streets a release build gives the portal map."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.unit.test_release_deployment import publisher_source  # noqa: F401


@pytest.mark.parametrize('repo, named, box', [
    ('mikeng-io/nora', '', '113.80,22.12,114.52,22.60'),
    ('someone/nora', '', ''),
    ('someone/nora', '-0.20,51.45,0.00,51.55', '-0.20,51.45,0.00,51.55'),
])
def test_the_portal_map_has_streets_only_where_a_box_is_named(
        publisher_source, monkeypatch, repo, named, box):  # noqa: F811
    bundle, state, git = publisher_source
    monkeypatch.setenv('NORA_BASEMAP_BBOX', named)
    real_execute, built = subprocess.run, []

    def execute(command, **kwargs):
        if command[:3] != ['docker', 'buildx', 'build']:
            return real_execute(command, **kwargs)
        built.append(command)
        metadata = Path(command[command.index('--metadata-file') + 1])
        metadata.write_text(json.dumps({'containerimage.digest': 'sha256:' + 'a' * 64}))
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(subprocess, 'run', execute)
    directory = Path('release-output')
    directory.mkdir(exist_ok=True)
    bundle.publish_image(SimpleNamespace(
        image='portal', directory=directory, version=git('describe', '--tags'),
        channel='master', repo=repo), state['current'], {})

    [command] = built
    assert f'BASEMAP_BBOX={box}' in command
