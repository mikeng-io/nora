"""The publisher's side of the role group images: seven are built where thirteen were, the release
before them is still followed, and a change rebuilds only the images that hold what it touched."""

# ruff: noqa: F811 — importing a pytest fixture and then naming it as a test
# parameter is how a fixture is used.

from __future__ import annotations

import copy
import re
from pathlib import Path

import pytest

from tests.unit.release_manifests import LEGACY_ARTIFACTS, LEGACY_SERVICES, legacy_manifest
from tests.unit.test_release_deployment import (
    ROOT,
    images,
    load,
    publication,  # noqa: F401 — used by name
    publisher_source,  # noqa: F401 — used by name
    source,
    write_image_receipts,
)

BUILT_APART = ('bridge', 'signal', 'egress', 'voice', 'face-recogniser')


def test_seven_images_cover_every_service_and_the_wrapper_runs_the_same_ones():
    bundle, wrapper = load('release_bundle'), load('komodo_deploy')
    assert set(bundle.BUILDS) == {*BUILT_APART, 'core', 'portal'}
    assert set(bundle.SERVICE_ARTIFACT.values()) == set(bundle.BUILDS)
    assert {service: packages[0] for service, packages in wrapper.COHORT.items()} == bundle.COHORT
    assert set(bundle.REUSE_RECIPES) == set(BUILT_APART)


def test_the_first_release_of_seven_is_promoted_over_the_last_of_thirteen(publication):
    bundle, state, directory = publication
    previous = legacy_manifest()
    assert (len(previous['services']), len(previous['artifacts'])) == (12, 13)
    previous['version'] = 'v7.10.0'  # the fixture's own release is v7.11.0
    for artifact in previous['artifacts'].values():
        artifact['version'] = 'v7.10.0'
    state.update(previous=previous, comparison='ahead')
    bundle.promote('mikeng-io/nora', directory)
    assert state['writes'] == ['tree', 'commit', 'ref']
    assert state['candidate']['services'].keys() == previous['services'].keys()
    assert {image.partition('@')[0].rpartition('nora-')[2]
            for image in state['candidate']['services'].values()} == {
                'core', 'bridge', 'signal', 'egress', 'voice'}


def test_over_the_last_of_thirteen_every_image_is_built_and_over_seven_it_is_reused(
        publisher_source, monkeypatch):
    bundle, state, git = publisher_source
    thirteen, commit = legacy_manifest(), state['current']
    directory, version = Path('release-output'), git('describe', '--tags')
    write_image_receipts(bundle, directory, version, commit, 'master')
    _, seven = bundle.bundle(directory, version, commit, 'master', thirteen)
    bundle.validate_manifest(seven, previous=True)
    monkeypatch.setattr(bundle, 'run', lambda *command: 'the image is there')
    for name in BUILT_APART:
        artifact = seven['artifacts'][name]
        assert artifact['inputs']['reusable'], f'{name}: its recipe is not reviewed'
        assert bundle.reusable_artifact(name, artifact['inputs'], thirteen) is None
        assert bundle.reusable_artifact(name, artifact['inputs'], seven) == artifact


@pytest.mark.parametrize('fault', ['one-of-each', 'missing', 'extra', 'artifact', 'telegram',
                                  'two-builds'])
def test_a_previous_release_is_one_naming_or_the_other_and_whole(fault):
    bundle = load('release_bundle')
    previous = legacy_manifest()
    grouped = bundle.render(source(), images(bundle), 'v8.1.0', 'c' * 40)[1]
    bundle.validate_manifest(previous, previous=True)
    bundle.validate_manifest(grouped, previous=True)
    with pytest.raises(ValueError):
        bundle.validate_manifest(previous)  # it is never a new release
    if fault == 'one-of-each':
        previous['services']['stt'] = grouped['services']['stt']
    elif fault == 'missing':
        del previous['services']['whatsapp-bridge']
    elif fault == 'extra':
        previous['services']['unknown'] = previous['services']['nora']
    elif fault == 'artifact':
        del previous['artifacts']['bridge-projection']
    elif fault == 'telegram':
        previous = copy.deepcopy(grouped)
        previous['services']['telegram-bridge'] = grouped['services']['discord-bridge']
    else:
        previous = copy.deepcopy(grouped)
        previous['services']['discord-bridge'] = f'{bundle.REGISTRY}bridge@sha256:' + 'f' * 64
    with pytest.raises(ValueError):
        bundle.validate_manifest(previous, previous=True)


def test_the_made_up_release_has_the_parts_that_the_last_of_thirteen_had():
    bundle = load('release_bundle')
    assert set(LEGACY_ARTIFACTS) == bundle.LEGACY_BUILDS
    assert set(LEGACY_SERVICES) == set(bundle.COHORT)


@pytest.mark.parametrize('fault', ['unmapped', 'left-out', 'no-build', 'other-recipe'])
def test_a_service_outside_the_seven_images_is_refused(fault):
    bundle, compose = load('release_bundle'), source()
    services = compose['services']
    if fault == 'unmapped':  # on a recipe that is known, under a name that is not
        services['another-bridge'] = copy.deepcopy(services['whatsapp-bridge'])
    elif fault == 'left-out':  # the image is still built by the other two
        del services['voice-wake']
    elif fault == 'no-build':  # and so is what it would run
        del services['voice-wake']['build']
    else:
        services['whatsapp-bridge']['build'] = copy.deepcopy(services['stt']['build'])
    with pytest.raises(ValueError, match='build'):
        bundle.render(compose, images(bundle), 'v8.1.0', 'b' * 40)


@pytest.fixture
def rebuilt(publisher_source):
    """Which images another line in one file makes again."""
    bundle, state, git = publisher_source
    last = {name: bundle.build_inputs(name, state['current']) for name in bundle.BUILDS}

    def after(path: str) -> set[str]:
        nonlocal last
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open('a') as file:
            file.write('\n# generated\n')
        git('add', '-f', path)
        git('commit', '-qm', 'fix: generated change')
        head = git('rev-parse', 'HEAD')
        before, last = last, {name: bundle.build_inputs(name, head) for name in bundle.BUILDS}
        return {name for name in last if last[name] != before[name]}

    return after


def test_a_change_to_nora_alone_leaves_every_image_apart_from_hers(rebuilt):
    """design/platform-bridges §05: a release of hers restarts no bridge."""
    for path in ('nora/app/composition.py', 'nora/doctrine/public/voice.md', 'Dockerfile'):
        assert rebuilt(path) == {'core', 'portal'}, path


def test_a_change_rebuilds_the_images_that_hold_it_and_no_others(rebuilt):
    always = {'core', 'portal'}  # their context is the whole repository
    assert rebuilt('plugins/hk/nora_hk/settings.py') == always | {'bridge'}
    assert rebuilt('plugins/hk/tests/test_settings.py') == always
    assert rebuilt('deploy/public/README.md') == always
    for folder in ('whatsapp-bridge/bridge.js', 'instagram-bridge/go.mod',
                   'telegram-bridge/entry.py'):
        assert rebuilt(f'deploy/{folder}') == always | {'bridge'}, folder
    for folder in ('stt/server.py', 'voice-sidecar/src/service.mjs', 'voice-wake/wakegate/gate.py',
                   'voice/Dockerfile.dockerignore'):
        assert rebuilt(f'deploy/{folder}') == always | {'voice'}, folder
    assert rebuilt('deploy/signal-bridge/wrapper.py') == always | {'signal'}
    assert rebuilt('deploy/http-egress/main.go') == always | {'egress'}


@pytest.mark.parametrize('name', ['bridge', 'signal', 'voice'])
def test_what_a_recipe_copies_is_in_its_fingerprint(name):
    """A tree copied and not named would let a changed image be taken for the old one."""
    bundle = load('release_bundle')
    context, recipe = bundle.BUILDS[name]
    entries = bundle.PYTHON_ENTRIES.get(name, ())
    # The closure of the entry points is what they execute of `nora/`.
    known = (*bundle.INPUT_TREES.get(name, ()), *entries, *(
        ('nora', 'pyproject.toml', 'uv.lock') if entries else ()), *(
        ('deploy/signal-cli',) if name == 'signal' else ()))  # hashed as `external`
    copied = [(Path(context) / one).as_posix()
              for line in re.findall(r'^COPY (?!--from)(.+)$', (ROOT / recipe).read_text(), re.M)
              for one in line.split()[:-1] if not one.startswith('--')]
    assert copied
    assert [one for one in copied if not any(
        one == tree or one.startswith(f'{tree}/') for tree in known)] == []
