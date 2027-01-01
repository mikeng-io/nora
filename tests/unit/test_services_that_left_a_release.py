"""A service that has left the release: an older release that has it still applies,
without starting it, and its container is taken away.

A host's wrapper is replaced by hand, so the change to it lands before the release that needs it.
"""

from __future__ import annotations

import pytest

from tests.unit.release_manifests import legacy_manifest
from tests.unit.test_release_deployment import load


@pytest.mark.parametrize('gone', ['site', 'app'])
def test_a_release_with_a_service_that_has_left_is_accepted_for_rollback_only(gone):
    bundle = load('release_bundle')
    wrapper = load('komodo_deploy')
    previous = legacy_manifest('v7.20.7', artifacts=False)
    previous['services'][gone] = f'ghcr.io/mikeng-io/nora-{gone}@sha256:' + 'c' * 64
    bundle.validate_manifest(previous, previous=True)
    with pytest.raises(ValueError, match='service set'):
        bundle.validate_manifest(previous)
    assert gone not in bundle.SERVICE_ARTIFACT
    assert gone not in wrapper.expected_images(previous)
    previous['services'][gone] = previous['services']['nora']
    with pytest.raises(ValueError, match=gone):
        wrapper.expected_images(previous)


def test_a_release_takes_away_the_container_of_a_service_that_has_left(monkeypatch):
    wrapper = load('komodo_deploy')
    commands = []

    def run(command, *, stage, output=False):
        commands.append(command)
        return 'old-container' if stage == 'app-find-containers' else ''

    monkeypatch.setattr(wrapper, 'run', run)
    wrapper.teardown_switched_off('nora', portal=True, issuer=True, ory=True, live_call=True,
                                  social=dict.fromkeys(wrapper.SOCIAL_PARTS))
    assert [c for c in commands if 'rm' in c] == [['docker', 'rm', '-f', 'old-container']]
    assert [c[3:] for c in commands if 'ps' in c] == [
        ['--filter', 'label=com.docker.compose.project=nora',
         '--filter', f'label=com.docker.compose.service={gone}'] for gone in ('site', 'app')]
