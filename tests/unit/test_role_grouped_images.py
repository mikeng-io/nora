"""The host's wrapper accepts the role group images beside the per service ones, and no others.

A host's wrapper is replaced by hand, so this lands before the release that names the groups; a
rollback still deploys the per service names.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from scripts import release_bundle
from tests.unit.release_manifests import as_before_the_groups, legacy_manifest
from tests.unit.test_installed_ory import DOCKER_CLI
from tests.unit.test_portal_in_release import INSTALLED, WITH_ISSUER, Host
from tests.unit.test_release_deployment import load

#: The package each group's services move to. The web app and the recogniser keep their own.
GROUPS = {
    'core': ('nora', 'presence', 'analytics'),
    'bridge': ('bridge-projection', 'discord-bridge', 'whatsapp-bridge', 'instagram-bridge'),
    'voice': ('stt', 'voice-sidecar', 'voice-wake'),
    'signal': ('signal-bridge',),
    'egress': ('http-egress',),
}
SHARED = [(role, services) for role, services in GROUPS.items() if len(services) > 1]
PACKAGES = (*GROUPS, 'nora', 'bridge-projection', 'discord-bridge', 'whatsapp-bridge',
            'instagram-bridge', 'stt', 'voice-sidecar', 'voice-wake', 'signal-bridge',
            'http-egress', 'portal', 'face-recogniser', 'site', 'app')


def pin(package: str, digit: str = 'a') -> str:
    return f'{release_bundle.REGISTRY}{package}@sha256:' + digit * 64


def grouped(services: dict[str, str]) -> dict[str, str]:
    """A release's services, each on its role group's image."""
    return {name: pin(role, str(number)) for number, (role, group) in enumerate(GROUPS.items())
            for name in group if name in services}


def legacy() -> dict[str, Any]:
    return legacy_manifest(artifacts=False)


def test_both_namings_of_a_whole_release_are_accepted() -> None:
    wrapper, manifest = load('komodo_deploy'), legacy()
    assert wrapper.expected_images(manifest) == manifest['services']
    manifest['services'] = grouped(manifest['services'])
    assert set(manifest['services']) == set(wrapper.COHORT)
    assert wrapper.expected_images(manifest) == manifest['services']
    del manifest['services']['http-egress']  # a release before the gateway
    assert wrapper.expected_images(manifest) == manifest['services']


@pytest.mark.parametrize(('role', 'group'), GROUPS.items())
def test_no_service_takes_another_services_image(role: str, group: tuple[str, ...]) -> None:
    wrapper, manifest = load('komodo_deploy'), legacy()
    base = grouped(manifest['services'])
    for service in group:
        for package in set(PACKAGES) - {role, service} - ({'nora'} if role == 'core' else set()):
            # The whole group moves, so that only the package can be what is refused.
            manifest['services'] = {**base, **dict.fromkeys(group, pin(package))}
            with pytest.raises(ValueError, match='invalid pinned image'):
                wrapper.expected_images(manifest)


@pytest.mark.parametrize('image', [
    f'{release_bundle.REGISTRY}core:latest', f'{release_bundle.REGISTRY}bridge:v8.1.0',
    'ghcr.io/someone/nora-core@sha256:' + 'a' * 64,
    'example.invalid/nora-bridge@sha256:' + 'a' * 64, pin('core')[:-1], pin('core') + 'a',
    pin('core') + '\n'])
@pytest.mark.parametrize('service', ['nora', 'discord-bridge'])
def test_a_mutable_or_foreign_image_is_refused(service: str, image: str) -> None:
    wrapper, manifest = load('komodo_deploy'), legacy()
    manifest['services'][service] = image
    with pytest.raises(ValueError, match=f'invalid pinned image for {service}'):
        wrapper.expected_images(manifest)


@pytest.mark.parametrize(('role', 'group'), SHARED)
def test_a_group_is_one_image_or_none_of_it_is_on_the_groups(
        role: str, group: tuple[str, ...]) -> None:
    wrapper, manifest = load('komodo_deploy'), legacy()
    per_service = manifest['services']
    own = {'nora': 'nora', 'presence': 'nora', 'analytics': 'nora'}
    for service in group:
        for services in (
                {**grouped(per_service), service: pin(role, 'f')},  # another build of the group
                {**grouped(per_service), service: pin(own.get(service, service))},
                {**per_service, service: pin(role)}):  # one alone has moved
            manifest['services'] = services
            with pytest.raises(ValueError, match=f'{role} image group'):
                wrapper.expected_images(manifest)


@pytest.mark.parametrize('service', GROUPS['core'])
def test_noras_three_are_one_image_in_the_older_naming_too(service: str) -> None:
    wrapper, manifest = load('komodo_deploy'), legacy()
    manifest['services'][service] = pin('nora', 'f')
    with pytest.raises(ValueError, match='core image group'):
        wrapper.expected_images(manifest)


@DOCKER_CLI
@pytest.mark.parametrize('naming', ['per-service', 'role-groups'])
def test_a_release_applies_in_either_naming(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, naming: str) -> None:
    """The web app, Ory, the issuer and both social parts on, read back by the real verifier."""
    host = Host(tmp_path, monkeypatch)
    if naming == 'per-service':  # as a release before the groups, which a rollback applies
        host.tree, host.manifest['services'] = as_before_the_groups(
            host.tree, host.manifest['services']['nora'])
    host.answers = INSTALLED
    host.configure(WITH_ISSUER + '[social.actions]\nenabled = true\n'
                   '[social.accounts]\nenabled = true\n')
    services = host.deploy()['services']
    nora = host.manifest['services']['nora']
    assert {name: services[name]['image'] for name in host.manifest['services']} == (
        host.manifest['services'])
    assert {services[name]['image'] for name in ('public-door', 'social-write',
                                                 'social-bridge')} == {nora}
    [validated] = host.stage('config-validation')
    assert nora in validated
    checks = [command for stage, command in host.calls
              if stage.endswith('-validation') and stage != 'config-validation']
    assert checks and all(nora in command for command in checks)
    assert json.loads((host.control / 'release-deploy.json').read_text()) == host.manifest
