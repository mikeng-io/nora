"""A service that has left the release: the wrapper takes a release with it or without it, never
starts it, and takes its container away.

A host's wrapper is replaced by hand, so the change to it lands before the release that needs it.
"""

from __future__ import annotations

from tests.unit.test_release_deployment import images, load, source


def test_the_wrapper_takes_a_release_with_the_old_web_app_or_without_it():
    bundle, wrapper = load('release_bundle'), load('komodo_deploy')
    _, manifest = bundle.render(source(), images(bundle), 'v8.0.1', 'b' * 40)
    manifest['services']['app'] = 'ghcr.io/mikeng-io/nora-app@sha256:' + 'c' * 64
    kept = {name: image for name, image in manifest['services'].items() if name != 'app'}
    assert wrapper.expected_images(manifest) == kept
    assert wrapper.expected_images(manifest | {'services': kept}) == kept


def test_a_release_takes_away_the_container_of_a_service_that_has_left(monkeypatch):
    wrapper = load('komodo_deploy')
    commands = []

    def run(command, *, stage, output=False):
        commands.append(command)
        return 'old-container' if stage == 'app-find-containers' else ''

    monkeypatch.setattr(wrapper, 'run', run)
    wrapper.teardown_switched_off('nora', portal=True, issuer=True, ory=True,
                                  social=dict.fromkeys(wrapper.SOCIAL_PARTS))
    assert [c for c in commands if 'rm' in c] == [['docker', 'rm', '-f', 'old-container']]
    assert [c[3:] for c in commands if 'ps' in c] == [
        ['--filter', 'label=com.docker.compose.project=nora',
         '--filter', f'label=com.docker.compose.service={gone}'] for gone in ('site', 'app')]
